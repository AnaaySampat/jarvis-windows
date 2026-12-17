"""device_link.py / device_artifacts.py / contract_schema.py: the PC side of devices-v1
(presence, hand-offs, files both ways) and the send_to_phone / continue_on_phone tools.
A fake phone answers over the same handlers main.py registers; nothing touches a network."""

import asyncio
import base64
import copy
import hashlib
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import jsonschema

import actions
import contract_schema as cs
import device_artifacts
import device_link

DIR = cs.contract_dir(cs.DEVICES)
BUNDLE = cs.bundle(cs.DEVICES)
GOLDEN = json.loads((DIR / "golden.json").read_text(encoding="utf-8"))
of = lambda schema: [f for f in GOLDEN if f["schema"] == schema]  # noqa: E731
PHONE = "phone-1"


def schema_ok(name, value):
    return jsonschema.Draft7Validator(BUNDLE["schemas"][name]).is_valid(value)


class SchemaTests(unittest.TestCase):
    def test_the_runtime_validator_agrees_with_jsonschema_on_every_golden_fixture(self):
        for name in (cs.DEVICES, cs.PC_TOOLS, "ecosystem-v1"):
            bundle = cs.bundle(name)
            golden = json.loads((cs.contract_dir(name) / "golden.json").read_text("utf-8"))
            for f in golden:
                schema = bundle["schemas"][f["schema"]]
                ref = jsonschema.Draft7Validator(schema).is_valid(f["value"])
                self.assertEqual(ref, f["valid"], (name, f["schema"], f.get("note")))
                self.assertEqual(cs.valid(name, f["schema"], f["value"]), f["valid"],
                                 (name, f["schema"], f.get("note")))

    def test_the_vendored_bundles_match_their_pins(self):
        for name in (cs.DEVICES, cs.PC_TOOLS):
            manifest = json.loads((cs.contract_dir(name) / "manifest.json").read_text("utf-8"))
            files = manifest.get("files") or manifest.get("sha256") or {}
            self.assertTrue(files, name)
            self.assertIsInstance(cs.bundle(name), dict)

    def test_an_unknown_keyword_fails_closed(self):
        self.assertFalse(cs.check_value({"type": "string", "format2": "x"}, "a"))
        self.assertTrue(cs.check_value({"type": "string"}, "a"))


class _Env(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.downloads, self.desktop = root / "Downloads", root / "Desktop"
        self.downloads.mkdir()
        self.desktop.mkdir()
        self.allowed = [str(self.downloads)]
        patches = [
            mock.patch.dict(os.environ, {"JARVIS_CONFIG_DIR": str(root / "cfg"),
                                         "COMPUTERNAME": "STUDY-PC"}),
            mock.patch.object(device_link, "known_folders", lambda: {
                "Downloads": self.downloads, "Desktop": self.desktop}),
            mock.patch("actions.fs_access.get_allowed", lambda: list(self.allowed)),
            mock.patch("actions.fs_access.is_allowed", self.is_allowed),
            mock.patch.object(device_link, "read_idle", lambda: 5),
            mock.patch.object(device_link, "read_locked", lambda: False),
            mock.patch.object(device_link, "open_url", self.fake_open),
            mock.patch.object(device_link, "set_clipboard", self.fake_clip),
            mock.patch.object(device_link, "hud_line", self.fake_hud),
            mock.patch.object(device_link, "CHUNK_WAIT_S", 0.5),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        device_link.reset_for_tests()
        device_artifacts.clear()
        self.addCleanup(device_link.reset_for_tests)
        self.addCleanup(device_artifacts.clear)
        self.sent, self.opened, self.clips, self.hud = [], [], [], []
        self.open_ok, self.live = True, {PHONE}
        self.phone = None        # async (event, data) -> None: the fake phone's reaction
        device_link.configure(asyncio.get_running_loop(), self.send, lambda: set(self.live),
                              "host-test-0001")
        self.addCleanup(device_link.configure, None, None, None, "")

    def is_allowed(self, p):
        p = Path(p).resolve()
        for a in self.allowed:
            try:
                p.relative_to(Path(a).resolve())
                return True
            except ValueError:
                continue
        return False

    def fake_open(self, url):
        self.opened.append(url)
        return self.open_ok

    def fake_clip(self, text):
        self.clips.append(text)
        return True

    async def fake_hud(self, text):
        self.hud.append(text)

    async def send(self, device, event, data):
        if device not in self.live:
            return 0
        self.sent.append((device, event, data))
        if self.phone is not None:
            asyncio.get_running_loop().call_soon(
                lambda: asyncio.ensure_future(self.phone(event, data)))
        return 1

    def events(self, name):
        return [d for _dev, e, d in self.sent if e == name]


class NodeTests(_Env):
    async def test_hello_gets_this_pcs_status(self):
        await device_link.on_hello(PHONE, of("node_hello")[0]["value"])
        (status,) = self.events("node.status")
        self.assertTrue(schema_ok("node_status", status), status)
        self.assertEqual(status["request_id"], "hello-1")
        node = status["node"]
        self.assertEqual((node["node_id"], node["kind"], node["name"]),
                         ("host-test-0001", "pc", "STUDY-PC"))
        for cap in ("tools.read", "handoff.url", "handoff.text", "files.receive",
                    "files.send", "files.recent"):
            self.assertIn(cap, node["capabilities"])

    async def test_a_malformed_hello_gets_nothing(self):
        bad = copy.deepcopy(of("node_hello")[0]["value"])
        bad["node"]["kind"] = "toaster"
        await device_link.on_hello(PHONE, bad)
        self.assertEqual(self.sent, [])

    def test_presence_states(self):
        self.assertEqual(device_link.classify(5, False), "active")
        self.assertEqual(device_link.classify(300, False), "idle")
        self.assertEqual(device_link.classify(1000, False), "away")
        self.assertEqual(device_link.classify(None, True), "locked")
        self.assertEqual(device_link.classify(None, None), "unknown")

    async def test_a_presence_change_is_pushed_once_to_phones_that_said_hello(self):
        await device_link.on_hello(PHONE, of("node_hello")[0]["value"])
        self.sent.clear()
        with mock.patch.object(device_link, "presence_supported", lambda: True):
            self.assertEqual(await device_link.push_status_if_changed(), 1)
            self.assertEqual(await device_link.push_status_if_changed(), 0)   # nothing new
            with mock.patch.object(device_link, "read_locked", lambda: True):
                self.assertEqual(await device_link.push_status_if_changed(), 1)
        pushed = self.events("node.status")
        self.assertEqual([p["node"]["presence"]["state"] for p in pushed], ["active", "locked"])
        self.assertTrue(all(p["request_id"] == "" and schema_ok("node_status", p)
                            for p in pushed))
        self.assertIsNone(pushed[1]["node"]["presence"]["idle_s"])

    async def test_a_settings_change_is_pushed_and_changes_the_capabilities(self):
        await device_link.on_hello(PHONE, of("node_hello")[0]["value"])
        await device_link.push_status_if_changed()
        self.sent.clear()
        device_link.save_settings({"open_handoffs": False, "accept_files": False})
        self.assertEqual(await device_link.push_status_if_changed(), 1)
        caps = self.events("node.status")[0]["node"]["capabilities"]
        for cap in ("handoff.url", "handoff.text", "files.receive"):
            self.assertNotIn(cap, caps)

    async def test_no_hello_no_push(self):
        self.assertEqual(await device_link.push_status_if_changed(force=True), 0)

    def test_the_two_switches_default_on_and_persist(self):
        self.assertEqual(device_link.settings(), {"open_handoffs": True, "accept_files": True})
        device_link.save_settings({"accept_files": False, "other": True})
        self.assertEqual(device_link.settings(), {"open_handoffs": True, "accept_files": False})


class HandoffFromPhoneTests(_Env):
    async def test_a_link_opens_in_the_browser(self):
        await device_link.on_handoff_offer(PHONE, of("handoff_offer")[0]["value"])
        (result,) = self.events("handoff.result")
        self.assertTrue(schema_ok("handoff_result", result), result)
        self.assertEqual((result["handoff_id"], result["status"]), ("hand-1", "opened"))
        self.assertEqual(self.opened, ["https://school.example/circular.pdf"])
        self.assertIn("Physics circular", self.hud[0])

    async def test_text_goes_to_the_hud_and_the_clipboard(self):
        await device_link.on_handoff_offer(PHONE, dict(of("handoff_offer")[1]["value"],
                                                       **{"from": "phone"}))
        self.assertEqual(self.events("handoff.result")[0]["status"], "shown")
        self.assertEqual(self.clips, ["Chapter 4: rotational motion"])
        self.assertIn("Chapter 4: rotational motion", self.hud[0])

    async def test_bad_links_are_refused_and_nothing_opens(self):
        for f in of("handoff_offer")[2:]:
            self.sent.clear()
            await device_link.on_handoff_offer(PHONE, f["value"])
            (result,) = self.events("handoff.result")
            self.assertEqual((result["status"], result["error"]["code"]),
                             ("refused", "bad_request"), f.get("note"))
        self.assertEqual(self.opened, [])

    async def test_the_switch_off_refuses(self):
        device_link.save_settings({"open_handoffs": False})
        await device_link.on_handoff_offer(PHONE, of("handoff_offer")[0]["value"])
        result = self.events("handoff.result")[0]
        self.assertEqual(result["error"]["code"], "not_accepted")
        self.assertEqual(self.opened, [])

    async def test_a_browser_that_wont_open_is_a_failure_not_a_success(self):
        self.open_ok = False
        await device_link.on_handoff_offer(PHONE, of("handoff_offer")[0]["value"])
        self.assertEqual(self.events("handoff.result")[0]["status"], "failed")
        self.assertEqual(self.hud, [])

    async def test_an_offer_from_the_pc_side_is_refused(self):
        bad = dict(of("handoff_offer")[0]["value"], **{"from": "pc"})
        await device_link.on_handoff_offer(PHONE, bad)
        self.assertEqual(self.events("handoff.result")[0]["status"], "refused")

    def test_clean_url(self):
        self.assertEqual(device_link.clean_url("example.com/a"), "https://example.com/a")
        self.assertEqual(device_link.clean_url("http://x.test"), "http://x.test")
        for bad in ("javascript:alert(1)", "file:///C:/x", "https://a b", "", "ftp://x.test",
                    "https://" + "a" * 2050 + ".test", "https:///nohost"):
            self.assertIsNone(device_link.clean_url(bad), bad)


class FilesRecentTests(_Env):
    def write(self, folder, name, data=b"x", age_s=0):
        p = folder / name
        p.write_bytes(data)
        t = time.time() - age_s
        os.utime(p, (t, t))
        return p

    def test_lines_have_ids_never_paths_and_skip_what_cant_go(self):
        self.write(self.downloads, "circular.pdf", b"%PDF", age_s=60)
        self.write(self.downloads, "setup.exe")
        self.write(self.downloads, "big.zip.crdownload")
        self.write(self.downloads, ".hidden.txt")
        self.write(self.downloads, "old.pdf", age_s=3 * 86400)
        self.write(self.desktop, "desk.pdf")            # Desktop isn't allowed
        (self.downloads / "school").mkdir()
        self.write(self.downloads / "school", "notes.docx")
        text = device_link.recent_files_text()
        lines = text.split("\n")
        self.assertEqual([ln.split(" · ")[0] for ln in lines], ["notes.docx", "circular.pdf"])
        self.assertNotIn(str(self.downloads), text)
        aid = lines[1].rsplit("[file:", 1)[1].rstrip("]")
        self.assertEqual(device_artifacts.get(aid).path.name, "circular.pdf")
        self.assertEqual(device_link.recent_files_text("circ").count("\n"), 0)
        self.assertEqual(device_link.recent_files_text("nothing-like-it"), "")

    def test_an_allowed_folder_inside_a_known_one_counts(self):
        self.allowed = [str(self.desktop / "school")]
        (self.desktop / "school").mkdir()
        self.write(self.desktop / "school", "a.pdf")
        self.write(self.desktop, "b.pdf")
        self.assertEqual(device_link.readable_folders(), [("Desktop", (self.desktop / "school").resolve())])
        self.assertEqual([r["name"] for r in device_link.recent_files()], ["a.pdf"])

    def test_no_allowed_folder_no_files_recent(self):
        self.allowed = []
        self.assertEqual(device_link.readable_folders(), [])
        self.assertNotIn("files.recent", device_link.capabilities())


class PullTests(_Env):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.data = os.urandom(600_000)
        self.path = self.downloads / "circular.pdf"
        self.path.write_bytes(self.data)
        self.entry = device_artifacts.register(self.path)

    async def pull(self, aid=None, device=PHONE):
        await device_link.on_artifact_pull(device, {"contract_version": "1.0.0",
                                                    "request_id": "pull-1",
                                                    "artifact_id": aid or self.entry.artifact_id})

    async def fetch(self, offset, length, aid=None, device=PHONE):
        self.sent.clear()
        await device_link.on_artifact_fetch(device, {"contract_version": "1.0.0",
                                                     "artifact_id": aid or self.entry.artifact_id,
                                                     "offset": offset, "length": length})
        return self.events("artifact.chunk")

    async def test_pull_offer_fetch_reassembles_the_file(self):
        await self.pull()
        (offer,) = self.events("artifact.offer")
        self.assertTrue(schema_ok("artifact_offer", offer), offer)
        self.assertEqual((offer["purpose"], offer["request_id"]), ("pull", "pull-1"))
        m = offer["manifest"]
        self.assertEqual((m["filename"], m["size"], m["owning_device"]),
                         ("circular.pdf", len(self.data), "windows"))
        self.assertEqual(m["sha256"], hashlib.sha256(self.data).hexdigest())
        self.assertLessEqual(offer["expires_at_ms"] - time.time() * 1000, 30 * 60 * 1000 + 1000)
        got, offset = b"", 0
        while True:
            (chunk,) = await self.fetch(offset, 262144)
            self.assertTrue(schema_ok("artifact_chunk", chunk))
            raw = base64.b64decode(chunk["data"])
            self.assertLessEqual(len(raw), 262144)
            got, offset = got + raw, offset + len(raw)
            if chunk["eof"]:
                break
        self.assertEqual(got, self.data)

    async def test_fetch_is_only_for_the_device_it_was_offered_to(self):
        await self.pull()
        self.live.add("phone-2")
        (chunk,) = await self.fetch(0, 10, device="phone-2")
        self.assertEqual(chunk["error"]["code"], "unknown_artifact")

    async def test_bad_fetches(self):
        await self.pull()
        (chunk,) = await self.fetch(0, 1_048_576)
        self.assertEqual(chunk["error"]["code"], "bad_request")
        self.assertEqual(await self.fetch(0, 10, aid="C:\\Users\\x\\secret.txt"), [])
        (chunk,) = await self.fetch(0, 10, aid="art_unknown")
        self.assertEqual(chunk["error"]["code"], "unknown_artifact")

    async def test_a_file_that_changed_since_the_offer_is_expired(self):
        await self.pull()
        self.path.write_bytes(b"different")
        (chunk,) = await self.fetch(0, 10)
        self.assertEqual(chunk["error"]["code"], "expired")
        self.assertTrue(schema_ok("artifact_chunk", chunk))

    async def test_unknown_and_unsendable_pulls_answer_done(self):
        await self.pull(aid="art_nope")
        (done,) = self.events("artifact.done")
        self.assertEqual((done["status"], done["error"]["code"]), ("refused", "unknown_artifact"))
        self.assertTrue(schema_ok("artifact_done", done))
        self.sent.clear()
        apk = self.downloads / "app.apk"
        apk.write_bytes(b"PK")
        await self.pull(aid=device_artifacts.register(apk).artifact_id)
        self.assertEqual(self.events("artifact.done")[0]["error"]["code"], "blocked_type")
        self.sent.clear()
        gone = device_artifacts.register(self.downloads / "gone.pdf")
        await self.pull(aid=gone.artifact_id)
        self.assertEqual(self.events("artifact.done")[0]["error"]["code"], "expired")
        self.sent.clear()
        await device_link.on_artifact_pull(PHONE, of("artifact_pull")[1]["value"])   # a path
        self.assertEqual(self.sent, [])

    def test_ids_expire_after_30_minutes(self):
        now = [1000.0]
        with mock.patch.object(device_artifacts, "_clock", lambda: now[0]):
            e = device_artifacts.register(self.path, ttl_s=99999)
            now[0] += 30 * 60 - 1
            self.assertIsNotNone(device_artifacts.get(e.artifact_id))
            now[0] += 2
            self.assertIsNone(device_artifacts.get(e.artifact_id))


class ReceiveTests(_Env):
    """artifact.offer from the phone → the PC fetches → artifact.done."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.payload = os.urandom(300_000)
        self.corrupt = False
        self.silent = False

        async def phone(event, data):
            if event != "artifact.fetch" or self.silent:
                return
            part = self.payload[data["offset"]:data["offset"] + data["length"]]
            if self.corrupt:
                part = bytes(len(part))
            await device_link.on_artifact_chunk(PHONE, {
                "contract_version": "1.0.0", "artifact_id": data["artifact_id"],
                "offset": data["offset"], "data": base64.b64encode(part).decode(),
                "eof": data["offset"] + len(part) >= len(self.payload)})
        self.phone = phone

    def offer(self, **manifest):
        value = copy.deepcopy(of("artifact_offer")[1]["value"])       # photo.jpg from the phone
        value["manifest"].update({"size": len(self.payload),
                                  "sha256": hashlib.sha256(self.payload).hexdigest(), **manifest})
        value["expires_at_ms"] = int(time.time() * 1000) + 60_000
        return value

    def saved(self):
        folder = self.downloads / "JARVIS"
        return sorted(p.name for p in folder.iterdir()) if folder.exists() else []

    async def done(self, offer):
        self.sent.clear()
        await device_link.on_artifact_offer(PHONE, offer)
        (done,) = self.events("artifact.done")
        self.assertTrue(schema_ok("artifact_done", done), done)
        return done

    async def test_a_file_is_saved_in_downloads_jarvis_without_overwriting(self):
        done = await self.done(self.offer())
        self.assertEqual((done["status"], done["saved_as"]), ("saved", "photo.jpg"))
        self.assertEqual((self.downloads / "JARVIS" / "photo.jpg").read_bytes(), self.payload)
        fetches = self.events("artifact.fetch")
        self.assertTrue(all(f["length"] <= 262144 for f in fetches))
        done = await self.done(self.offer())
        self.assertEqual(done["saved_as"], "photo (2).jpg")
        self.assertEqual(self.saved(), ["photo (2).jpg", "photo.jpg"])
        self.assertTrue(any("photo.jpg" in h for h in self.hud))

    async def test_a_damaged_file_leaves_nothing_behind(self):
        self.corrupt = True
        done = await self.done(self.offer())
        self.assertEqual((done["status"], done["error"]["code"]), ("failed", "checksum_mismatch"))
        self.assertEqual(self.saved(), [])

    async def test_a_phone_that_stops_sending_times_out(self):
        self.silent = True
        done = await self.done(self.offer())
        self.assertEqual(done["error"]["code"], "timeout")
        self.assertEqual(self.saved(), [])

    async def test_refusals_before_any_byte_moves(self):
        cases = [
            (self.offer(filename="jarvis.apk",
                        media_type="application/vnd.android.package-archive"), "blocked_type"),
            (self.offer(filename="run.exe", media_type="application/octet-stream"), "blocked_type"),
            (self.offer(size=52428801), "too_large"),
            (dict(self.offer(), expires_at_ms=1000), "expired"),
            (self.offer(filename="CON.txt"), "bad_request"),
            (self.offer(owning_device="windows"), "bad_request"),
        ]
        bad_name = self.offer()
        bad_name["manifest"]["filename"] = "../../evil.pdf"
        cases.append((bad_name, "bad_request"))
        for offer, code in cases:
            done = await self.done(offer)
            self.assertEqual((done["status"], done["error"]["code"]), ("refused", code),
                             offer["manifest"]["filename"])
        self.assertEqual(self.events("artifact.fetch"), [])
        self.assertEqual(self.saved(), [])

    async def test_the_switch_off_refuses(self):
        device_link.save_settings({"accept_files": False})
        done = await self.done(self.offer())
        self.assertEqual(done["error"]["code"], "not_accepted")

    def test_safe_filename_and_unique_place(self):
        sf = device_link.safe_filename
        self.assertEqual(sf("photo.jpg"), "photo.jpg")
        self.assertEqual(sf('a<b>"c.txt'), "a_b__c.txt")
        for bad in ("../x", "a/b", "C:x", "a\\b", "nul", "COM1.txt", ".env", "", "...", 5):
            self.assertIsNone(sf(bad), bad)
        self.assertEqual(sf("a.exe. "), "a.exe")
        folder = Path(self.tmp.name) / "out"
        folder.mkdir()
        (folder / "a.txt").write_text("old")
        tmp = folder / ".incoming.part"
        tmp.write_text("new")
        self.assertEqual(device_link.unique_place(tmp, folder, "a.txt").name, "a (2).txt")
        self.assertEqual((folder / "a.txt").read_text(), "old")
        self.assertFalse(tmp.exists())


class SendToPhoneTests(_Env):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.file = self.downloads / "circular.pdf"
        self.file.write_bytes(os.urandom(70_000))
        self.answer = "saved"

        async def phone(event, data):
            if event != "artifact.offer" or self.answer is None:
                return
            aid, got, offset = data["manifest"]["artifact_id"], b"", 0
            while True:
                self.sent.clear()
                await device_link.on_artifact_fetch(PHONE, {
                    "contract_version": "1.0.0", "artifact_id": aid, "offset": offset,
                    "length": 262144})
                chunk = self.events("artifact.chunk")[0]
                raw = base64.b64decode(chunk["data"])
                got, offset = got + raw, offset + len(raw)
                if chunk["eof"]:
                    break
            self.received = got
            done = {"contract_version": "1.0.0", "artifact_id": aid, "status": self.answer}
            if self.answer == "saved":
                done["saved_as"] = data["manifest"]["filename"]
            else:
                done["error"] = {"code": "not_accepted", "message": "Off."}
            await device_link.on_artifact_done(PHONE, done)
        self.phone = phone

    async def test_ok_only_when_the_phone_says_saved(self):
        result = await device_link.send_file(str(self.file))
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.received, self.file.read_bytes())
        self.assertIn("saved circular.pdf", result["message"])

    async def test_latest_download(self):
        old = self.downloads / "old.txt"
        old.write_text("x")
        os.utime(old, (1, 1))
        self.assertTrue((await device_link.send_file("latest download"))["ok"])
        self.assertIn("circular.pdf", device_link.describe({"file": "latest download"}))

    async def test_a_refusal_is_reported_as_one(self):
        self.answer = "refused"
        result = await device_link.send_file(str(self.file))
        self.assertFalse(result["ok"])
        self.assertIn("refused", result["message"])
        self.assertIn("did NOT happen", result["feed_to_model"]["content"])

    async def test_silence_is_reported_as_no_answer(self):
        self.answer = None
        with mock.patch.object(device_link, "ANSWER_S", 0.2):
            result = await device_link.send_file(str(self.file))
        self.assertFalse(result["ok"])
        self.assertIn("didn't answer", result["message"])

    async def test_files_outside_the_allowed_folders_and_no_phone(self):
        other = self.desktop / "secret.pdf"
        other.write_text("x")
        result = await device_link.send_file(str(other))
        self.assertFalse(result["ok"])
        self.assertEqual(self.sent, [])
        self.assertFalse((await device_link.send_file(""))["ok"])
        self.live = set()
        result = await device_link.send_file(str(self.file))
        self.assertEqual(result["message"], device_link.NOT_CONNECTED)

    async def test_run_bridges_from_a_worker_thread(self):
        out = {}
        t = threading.Thread(target=lambda: out.update(device_link.run(
            {"type": "send_to_phone", "file": str(self.file)})))
        t.start()
        while t.is_alive():
            await asyncio.sleep(0.01)
        self.assertTrue(out["ok"], out)


class ContinueOnPhoneTests(_Env):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.status = "shown"

        async def phone(event, data):
            if event == "handoff.offer" and self.status:
                self.offered = data
                self.assertTrue(schema_ok("handoff_offer", data), data)
                await device_link.on_handoff_result(PHONE, {
                    "contract_version": "1.0.0", "handoff_id": data["handoff_id"],
                    "status": self.status, "completed_at_ms": 1})
        self.phone = phone

    async def test_a_link_shown_on_the_phone(self):
        result = await device_link.handoff(url="example.com/notes", title="Notes")
        self.assertTrue(result["ok"], result)
        self.assertEqual((self.offered["kind"], self.offered["url"], self.offered["from"]),
                         ("url", "https://example.com/notes", "pc"))

    async def test_the_browsers_page_when_no_link_is_given(self):
        with mock.patch.object(device_link, "current_page",
                               lambda: ("https://news.example/a", "A story")):
            result = await device_link.handoff()
        self.assertTrue(result["ok"])
        self.assertEqual(self.offered["title"], "A story")
        with mock.patch.object(device_link, "current_page", lambda: None):
            self.assertFalse((await device_link.handoff())["ok"])

    async def test_text(self):
        self.assertTrue((await device_link.handoff(text="Chapter 4"))["ok"])
        self.assertEqual(self.offered["kind"], "text")

    async def test_silence_and_refusal_and_bad_links_are_not_success(self):
        self.status = None
        with mock.patch.object(device_link, "ANSWER_S", 0.2):
            result = await device_link.handoff(url="https://a.example")
        self.assertFalse(result["ok"])
        self.assertIn("didn't answer", result["message"])
        self.status = "refused"
        self.assertFalse((await device_link.handoff(url="https://a.example"))["ok"])
        self.sent.clear()
        self.assertFalse((await device_link.handoff(url="javascript:alert(1)"))["ok"])
        self.assertEqual(self.sent, [])

    async def test_an_answer_from_another_device_doesnt_count(self):
        self.status = None

        async def other(event, data):
            if event == "handoff.offer":
                await device_link.on_handoff_result("phone-2", {
                    "contract_version": "1.0.0", "handoff_id": data["handoff_id"],
                    "status": "shown", "completed_at_ms": 1})
        self.phone = other
        with mock.patch.object(device_link, "ANSWER_S", 0.2):
            self.assertFalse((await device_link.handoff(url="https://a.example"))["ok"])


class GateTests(unittest.TestCase):
    def test_send_to_phone_is_asked_every_time_continue_only_from_whatsapp(self):
        with mock.patch.object(device_link, "newest_download", lambda: Path("x/report.pdf")):
            gated, kind, desc = actions.needs_permission(
                {"type": "send_to_phone", "file": "latest download"})
        self.assertEqual((gated, kind), (True, "send_to_phone"))
        self.assertIn("report.pdf", desc)
        spec = {"type": "continue_on_phone", "url": "https://a.example"}
        self.assertFalse(actions.needs_permission(spec)[0])
        actions.remote_turn(True)
        try:
            self.assertTrue(actions.needs_permission(spec)[0])
        finally:
            actions.remote_turn(False)
        self.assertNotIn("send_to_phone", actions._REMOTE_FREE)
        self.assertNotIn("continue_on_phone", actions._REMOTE_FREE)

    def test_the_tools_exist_only_with_a_paired_phone(self):
        from llm import live_tools
        with mock.patch.object(live_tools, "_phone_paired", lambda: False):
            self.assertEqual(live_tools._phone_tools(), [])
            self.assertNotIn("phone", live_tools.groups())
        with mock.patch.object(live_tools, "_phone_paired", lambda: True):
            names = [d["name"] for d in live_tools._phone_tools()]
            self.assertEqual(names, ["phone_command", "send_to_phone", "continue_on_phone"])
            self.assertIn("send_to_phone", live_tools.groups()["phone"][1])
        for text in ("send this pdf to my phone", "continue this on my phone"):
            self.assertIn("phone", live_tools.groups_for(text))
        self.assertEqual(live_tools.to_spec("send_to_phone", {"file": "latest download"}),
                         {"type": "send_to_phone", "file": "latest download"})
        self.assertEqual(live_tools.to_spec("continue_on_phone", {"url": "https://a.example"})
                         ["type"], "continue_on_phone")

    def test_main_lets_the_phone_send_the_new_types(self):
        src = (Path(__file__).parent / "main.py").read_text(encoding="utf-8")
        start = src.index("set_remote_allowed(")
        allow = src[start:src.index("}", start)]
        for t in ("tools.list", "tools.call", "node.hello", "handoff.offer", "handoff.result",
                  "artifact.offer", "artifact.fetch", "artifact.chunk", "artifact.done",
                  "artifact.pull"):
            self.assertIn(f'"{t}"', allow, t)


if __name__ == "__main__":
    unittest.main()
