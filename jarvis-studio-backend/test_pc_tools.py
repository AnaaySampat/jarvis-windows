"""pc_tools.py: the PC's read-only tools, lent to the paired phone (contract pc-tools-v1).
The contract's golden fixtures are fed to the handlers; listings are signed with a
throwaway host key through the real registry, and checked the way the phone checks them."""

import asyncio
import base64
import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import jsonschema
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

import contract_schema as cs
import pc_tools
from autonomy import device_identity

BUNDLE = cs.bundle(cs.PC_TOOLS)
DIR = cs.contract_dir(cs.PC_TOOLS)
GOLDEN = json.loads((DIR / "golden.json").read_text(encoding="utf-8"))
HOST = json.loads((DIR / "host.json").read_text(encoding="utf-8"))
of = lambda schema: [f for f in GOLDEN if f["schema"] == schema]  # noqa: E731


def schema_ok(name, value):
    return jsonschema.Draft7Validator(BUNDLE["schemas"][name]).is_valid(value)


def b64u_decode(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class _Env(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {"JARVIS_CONFIG_DIR": self.tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.registry = device_identity.DeviceIdentityRegistry(Path(self.tmp.name) / "id")
        self.addCleanup(self.registry.close)
        pc_tools.configure(self.registry.host_id, pc_tools.registry_signer(self.registry))
        self.addCleanup(pc_tools.configure, "", None)
        pc_tools.reset_for_tests()
        self.addCleanup(pc_tools.reset_for_tests)
        self.runs = []
        self.providers = [self.fake_tools]
        patch = mock.patch.object(pc_tools, "PROVIDERS", self.providers)
        patch.start()
        self.addCleanup(patch.stop)
        self.sent = []

    def fake_tools(self):
        good = copy.deepcopy(of("tools_listing")[0]["value"]["listing"]["tools"])

        async def search(args):
            self.runs.append(args)
            return "1. From: Rohan · 12 Dec · Invoice"
        return [pc_tools.Tool(good[0], search),
                pc_tools.Tool(good[1], search)]

    async def reply(self, event, data):
        self.sent.append((event, data))
        return 1

    def verify(self, listing):
        """What the phone does: the signature over the host-envelope material, by the
        pinned key, for the pinned host id."""
        pub = self.registry._private_key.public_key()
        dig = pc_tools.digest(listing)
        mat = pc_tools.material(listing["host_id"], listing["listing_id"],
                                listing["revision"], dig)
        pub.verify(b64u_decode(listing["signature"]["value"]), mat, ec.ECDSA(hashes.SHA256()))

    async def listing(self):
        self.sent.clear()
        await pc_tools.handle_list(of("tools_list")[0]["value"], self.reply)
        self.assertEqual(len(self.sent), 1)
        return self.sent[0][1]["listing"]

    def call(self, listing, **over):
        data = copy.deepcopy(of("tool_call")[0]["value"])
        version = next((t["version"] for t in listing["tools"]
                        if t["name"] == over.get("tool", data["tool"])), 1)
        data.update({"listing_id": listing["listing_id"], "revision": listing["revision"],
                     "tool_version": version, **over})
        return data


class SigningTests(_Env):
    def test_the_known_answer_digest(self):
        listing = copy.deepcopy(of("tools_listing")[0]["value"]["listing"])
        self.assertEqual(listing["listing_id"], HOST["known_answer"]["listing_id"])
        self.assertEqual(pc_tools.digest(listing), HOST["known_answer"]["digest"])
        # The same digest the host envelope's own canonical JSON gives (what the
        # registry signs and the phone checks natively).
        unsigned = {k: v for k, v in listing.items() if k != "signature"}
        self.assertEqual(device_identity.payload_digest(unsigned), HOST["known_answer"]["digest"])
        self.assertEqual(pc_tools.material(listing["host_id"], listing["listing_id"],
                                           listing["revision"], pc_tools.digest(listing)),
                         HOST["known_answer"]["material"].encode())

    def test_the_golden_listing_verifies_with_its_pinned_key(self):
        listing = of("tools_listing")[0]["value"]["listing"]
        key = serialization.load_der_public_key(b64u_decode(HOST["host_public_key"]))
        mat = pc_tools.material(listing["host_id"], listing["listing_id"], listing["revision"],
                                pc_tools.digest(listing))
        key.verify(b64u_decode(listing["signature"]["value"]), mat, ec.ECDSA(hashes.SHA256()))
        tampered = of("tools_listing")[1]["value"]["listing"]
        mat = pc_tools.material(tampered["host_id"], tampered["listing_id"], tampered["revision"],
                                pc_tools.digest(tampered))
        with self.assertRaises(Exception):
            key.verify(b64u_decode(tampered["signature"]["value"]), mat,
                       ec.ECDSA(hashes.SHA256()))

    def test_floats_are_refused_rather_than_digested_differently(self):
        with self.assertRaises(ValueError):
            pc_tools.canonical({"revision": 2.0})
        self.assertEqual(pc_tools.canonical({"b": "ü", "a": 1}), '{"a":1,"b":"ü"}'.encode())


class ListingTests(_Env):
    async def test_a_fresh_signed_listing_for_every_request(self):
        first = await self.listing()
        self.assertEqual(self.sent[0][0], "tools.listing")
        self.assertEqual(self.sent[0][1]["request_id"], "toolslist-golden-1")
        self.assertTrue(schema_ok("tools_listing", self.sent[0][1]))
        self.assertEqual(first["host_id"], self.registry.host_id)
        self.assertEqual(first["revision"], 1)
        self.verify(first)
        with mock.patch.object(pc_tools, "_now_ms", lambda: 1_797_400_999_000):
            second = await self.listing()
        self.verify(second)
        self.assertEqual(second["issued_at_ms"], 1_797_400_999_000)
        self.assertEqual((second["listing_id"], second["revision"]),
                         (first["listing_id"], first["revision"]))

    async def test_the_revision_goes_up_when_the_tools_change_and_survives_a_restart(self):
        first = await self.listing()
        self.providers.append(lambda: [pc_tools.Tool(pc_tools._entry(
            "notes.find", "Notes", "Pages whose title has the words.",
            {"words": pc_tools._string("Words.", 1, 50)}, ["words"]), None)])
        second = await self.listing()
        self.assertEqual(second["revision"], first["revision"] + 1)
        self.assertNotEqual(second["listing_id"], first["listing_id"])
        pc_tools._state = None                                    # a restart
        third = await self.listing()
        self.assertEqual((third["listing_id"], third["revision"]),
                         (second["listing_id"], second["revision"]))

    async def test_a_malformed_list_request_gets_no_answer(self):
        await pc_tools.handle_list(of("tools_list")[1]["value"], self.reply)
        self.assertEqual(self.sent, [])

    async def test_no_identity_no_listing(self):
        pc_tools.configure("", None)
        await pc_tools.handle_list(of("tools_list")[0]["value"], self.reply)
        self.assertEqual(self.sent, [])

    async def test_write_tools_and_subset_breakers_never_reach_the_listing(self):
        disguised = of("tools_listing")[2]["value"]["listing"]["tools"][1]       # gmail.send
        flagged = of("tools_listing")[3]["value"]["listing"]["tools"][1]         # read_only false
        subset = of("tools_listing")[5]["value"]["listing"]["tools"][1]          # pattern
        self.providers.append(lambda: [pc_tools.Tool(t, None)
                                       for t in (disguised, flagged, subset)])
        names = [t["name"] for t in (await self.listing())["tools"]]
        self.assertEqual(names, ["gmail.search", "calendar.list_events"])

    async def test_at_most_32_tools(self):
        self.providers[:] = [lambda: [pc_tools.Tool(pc_tools._entry(
            f"notes.find_{i}", "Notes", "Pages.", {}), None) for i in range(40)]]
        self.assertEqual(len((await self.listing())["tools"]), 32)


class EffectWordTests(unittest.TestCase):
    """The port of the phone's VERBS / ALWAYS / CONNECTIVES (pc_tools.rs) agrees with
    the phone's own test cases."""

    def test_reads_pass(self):
        for name, desc in [
            ("gmail.search", "Search the PC's signed-in Gmail — sender, subject, date and a snippet."),
            ("gmail.get_draft", "Read one draft by its id."),
            ("calendar.list_events", "List events between two dates (YYYY-MM-DD)."),
            ("github.list_open_issues", "List open issues assigned to the user, with their comments count."),
            ("github.get_run", "Get one CI run's status."),
            ("todoist.list_tasks", "List tasks due today; completed ones are left out."),
            ("ha.get_state", "Get a device's state, e.g. whether a light is turned on."),
            ("notion.search", "Find pages whose title contains the words. Results are sorted newest first."),
        ]:
            self.assertIsNone(pc_tools.effect_word(name, desc), name)

    def test_effects_are_caught(self):
        for name, desc, word in [
            ("gmail.send", "Send an email.", "send"),
            ("todoist.add_task", "A task.", "add"),
            ("github.issue_create", "Issues.", "create"),
            ("ha.call_service", "Home Assistant.", "call"),
            ("ha.turn_on", "Lights.", "turn"),
            ("gmail.search", "Searches mail. Sends a copy of the results to the owner.", "send"),
            ("gmail.search", "Search mail; replies to the newest one.", "reply"),
            ("drive.find", "Find files and can delete duplicates.", "delete"),
            ("bank.search", "Search payments, then pays the oldest.", "pay"),
            ("notes.search", "Search notes and writes a summary note.", "write"),
            ("social.find", "Find posts to post again.", "post"),
            ("blog.find", "Publishing tool.", "publish"),
        ]:
            self.assertEqual(pc_tools.effect_word(name, desc), word, f"{name}: {desc}")


class CallTests(_Env):
    async def test_the_golden_call_runs_and_the_result_fits_the_contract(self):
        listing = await self.listing()
        self.sent.clear()
        await pc_tools.handle_call("phone-1", self.call(listing), self.reply)
        event, result = self.sent[0]
        self.assertEqual(event, "tools.result")
        self.assertTrue(schema_ok("tool_result", result), result)
        self.assertEqual((result["status"], result["trust"]), ("ok", "untrusted"))
        self.assertEqual(result["source"], {"connector": "gmail", "connector_label": "Gmail"})
        self.assertEqual((result["call_id"], result["idempotency_key"], result["tool"]),
                         ("call-golden-1", "idem-golden-1", "gmail.search"))
        self.assertNotIn("task_id", result)
        self.assertEqual(self.runs, [{"query": "from:rohan invoice", "max_results": 5}])

    async def failed(self, data):
        self.sent.clear()
        await pc_tools.handle_call("phone-1", data, self.reply)
        result = self.sent[0][1]
        self.assertTrue(schema_ok("tool_result", result), result)
        self.assertEqual(result["status"], "failed")
        return result["error"]["code"]

    async def test_a_stale_listing_an_unknown_tool_and_bad_arguments_are_refused(self):
        listing = await self.listing()
        self.assertEqual(await self.failed(of("tool_call")[0]["value"]), "stale_listing")
        self.assertEqual(await self.failed(self.call(listing, idempotency_key="idem-rev",
                                                     revision=listing["revision"] + 1)),
                         "stale_listing")
        self.assertEqual(await self.failed(self.call(listing, idempotency_key="idem-ver",
                                                     tool_version=9)), "stale_listing")
        self.assertEqual(await self.failed(self.call(listing, idempotency_key="idem-del",
                                                     tool="gmail.delete")), "refused")
        for args in ({"query": "x", "max_results": 50}, {"max_results": 5},
                     {"query": "x", "to": "a@b.c"}, {"query": ""}):
            key = "idem-" + "-".join(sorted(args))
            self.assertEqual(await self.failed(self.call(listing, idempotency_key=key,
                                                         arguments=args)), "bad_arguments", args)
        bad = of("tool_call")[1]["value"]                    # timeout_ms 600000
        self.assertEqual(await self.failed(bad), "bad_arguments")
        self.assertEqual(self.runs, [])

    async def test_a_repeat_is_answered_with_the_first_result_without_running_twice(self):
        listing = await self.listing()
        self.sent.clear()
        data = self.call(listing)
        again = dict(data, call_id="call-golden-2")
        await asyncio.gather(pc_tools.handle_call("phone-1", data, self.reply),
                             pc_tools.handle_call("phone-1", again, self.reply))
        await pc_tools.handle_call("phone-1", data, self.reply)
        self.assertEqual(len(self.runs), 1)
        self.assertEqual(len(self.sent), 3)
        self.assertEqual({r["call_id"] for _e, r in self.sent}, {"call-golden-1", "call-golden-2"})
        self.assertEqual(len({json.dumps(r["content"]) for _e, r in self.sent}), 1)
        # Another device's identical key is its own call.
        await pc_tools.handle_call("phone-2", data, self.reply)
        self.assertEqual(len(self.runs), 2)

    async def test_a_slow_tool_answers_timeout_not_late(self):
        async def slow(_args):
            await asyncio.sleep(5)
            return "late"
        tool = self.fake_tools()[0]
        self.providers[:] = [lambda: [pc_tools.Tool(tool.entry, slow)]]
        listing = await self.listing()
        self.sent.clear()
        started = asyncio.get_running_loop().time()
        await pc_tools.handle_call("phone-1", self.call(listing, timeout_ms=1000), self.reply)
        self.assertLess(asyncio.get_running_loop().time() - started, 3)
        self.assertEqual(self.sent[0][1]["error"]["code"], "timeout")
        self.assertTrue(schema_ok("tool_result", self.sent[0][1]))

    async def test_connector_failures_keep_their_code_and_a_short_message(self):
        async def down(_args):
            raise pc_tools.ToolFailure("connector_unavailable", "Signed out. " * 100)
        tool = self.fake_tools()[0]
        self.providers[:] = [lambda: [pc_tools.Tool(tool.entry, down)]]
        listing = await self.listing()
        self.assertEqual(await self.failed(self.call(listing)), "connector_unavailable")
        self.assertLessEqual(len(self.sent[0][1]["error"]["message"]), 300)

    async def test_long_text_is_cut_by_whole_items_and_marked(self):
        line = "3. From: Newsletter <news@example.test> · 1 Dec · Weekly digest 😀"

        async def long(_args):
            return "\n".join([line] * 100)
        tool = self.fake_tools()[0]
        self.providers[:] = [lambda: [pc_tools.Tool(tool.entry, long)]]
        listing = await self.listing()
        self.sent.clear()
        await pc_tools.handle_call("phone-1", self.call(listing), self.reply)
        content = self.sent[0][1]["content"]
        self.assertTrue(content["truncated"])
        self.assertLessEqual(pc_tools.utf16_len(content["text"]), pc_tools.TEXT_CAP)
        self.assertTrue(all(x == line for x in content["text"].split("\n")))
        self.assertEqual(pc_tools.cap_text("short"), ("short", False))

    async def test_a_call_that_isnt_a_call_gets_no_answer(self):
        await pc_tools.handle_call("phone-1", {"call_id": "C:\\x"}, self.reply)
        await pc_tools.handle_call("phone-1", "nope", self.reply)
        self.assertEqual(self.sent, [])


class EmailToolTests(_Env):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.providers[:] = [pc_tools._email_tools]

    def mailbox(self, configured=True, host="imap.gmail.com"):
        from actions import email_box
        rows = [{"id": "41", "from": "Rohan <rohan@example.test>", "subject": "Invoice",
                 "date": "Fri 12 Dec, 10:00", "unread": True}]
        stack = [mock.patch.object(email_box, "configured", lambda: configured),
                 mock.patch.object(email_box, "settings", lambda: {"host": host}),
                 mock.patch.object(email_box, "search", mock.Mock(return_value={
                     "ok": True, "emails": rows})),
                 mock.patch.object(email_box, "read", mock.Mock(return_value={
                     "ok": True, "feed_to_model": {"content": "Email 41\nHi, the invoice."}}))]
        for p in stack:
            p.start()
            self.addCleanup(p.stop)
        return email_box

    async def test_gmail_tools_only_while_a_mailbox_is_connected(self):
        self.mailbox(configured=False)
        self.assertEqual((await self.listing())["tools"], [])

    async def test_gmail_search_and_read(self):
        box = self.mailbox()
        listing = await self.listing()
        self.assertEqual([t["name"] for t in listing["tools"]], ["gmail.search", "gmail.read"])
        for t in listing["tools"]:
            self.assertIsNone(pc_tools.effect_word(t["name"], t["description"]))
        self.sent.clear()
        await pc_tools.handle_call("phone-1", self.call(listing), self.reply)
        result = self.sent[0][1]
        self.assertEqual(result["status"], "ok", result)
        self.assertIn("[id 41]", result["content"]["text"])
        box.search.assert_called_once_with("from:rohan invoice", False, 5)
        self.sent.clear()
        await pc_tools.handle_call("phone-1", self.call(
            listing, idempotency_key="idem-read", tool="gmail.read",
            arguments={"id": "41"}), self.reply)
        self.assertEqual(self.sent[0][1]["content"]["text"], "Email 41\nHi, the invoice.")
        box.read.assert_called_once_with("41")

    async def test_another_provider_is_plain_email(self):
        self.mailbox(host="imap.mail.yahoo.com")
        names = [t["name"] for t in (await self.listing())["tools"]]
        self.assertEqual(names, ["email.search", "email.read"])


class McpToolTests(_Env):
    def test_schemas_are_mapped_into_the_subset_or_left_out(self):
        mapped = pc_tools.mcp_schema({
            "type": "object", "title": "x",
            "properties": {"pageSize": {"type": "integer", "minimum": 1, "maximum": 50},
                           "query": {"type": "string", "description": "Words",
                                     "maxLength": 9000},
                           "state": {"type": "string", "enum": ["open", "closed"]},
                           "labels": {"type": "array", "items": {"type": "string"}},
                           "since": {"anyOf": [{"type": "string", "format": "date"},
                                               {"type": "null"}]},
                           "archived": {"type": "boolean", "default": False}},
            "required": ["query"]})
        schema, names = mapped
        self.assertEqual(names["page_size"], "pageSize")
        self.assertEqual(schema["required"], ["query"])
        self.assertEqual(schema["properties"]["query"]["maxLength"], 2000)
        self.assertEqual(schema["properties"]["labels"]["maxItems"], 20)
        tool = pc_tools._entry("x.find", "X", "Pages.", {})
        tool["input_schema"] = schema
        self.assertTrue(cs.valid(cs.PC_TOOLS, "tools_listing", tool, "#/definitions/tool"))
        for bad in ({"type": "object", "properties": {"q": {"type": "string", "pattern": "^a"}}},
                    {"type": "object", "properties": {"q": {"type": "number"}}},
                    {"type": "object", "properties": {"q": {"type": "object", "properties": {}}}},
                    {"type": "object", "properties": {f"p{i}": {"type": "string"} for i in range(13)}},
                    {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["z"]},
                    {"type": "object", "properties": {"a_b": {"type": "string"},
                                                      "aB": {"type": "string"}}}):
            self.assertIsNone(pc_tools.mcp_schema(bad), bad)

    async def test_only_tools_that_say_they_only_read(self):
        import mcp_client

        class Srv:
            def __init__(self, name, tools):
                self.name, self.tools, self.status, self.session = name, tools, "ready", object()
                self.cfg = {"trusted": True}
        t = lambda name, ro=True, de=False, desc="Issues assigned to the user.": {  # noqa: E731
            "name": name, "description": desc, "read_only": ro, "destructive": de,
            "input_schema": {"type": "object", "properties": {"repoName": {"type": "string"}}}}
        servers = {"github": Srv("github", [t("list_issues"), t("create_issue", ro=False),
                                            t("wipe", de=True), t("searchCode"),
                                            t("find", desc="Finds and deletes duplicates.")])}
        calls = []

        async def call(server, tool, args):
            calls.append((server, tool, args))
            return True, "issue #1"
        with mock.patch.object(mcp_client, "_servers", servers), \
                mock.patch.object(mcp_client, "call_read_only", call):
            self.providers[:] = [pc_tools._mcp_tools]
            listing = await self.listing()
            self.assertEqual([x["name"] for x in listing["tools"]],
                             ["github.list_issues", "github.search_code"])
            self.assertEqual(listing["tools"][0]["connector_label"], "GitHub")
            self.sent.clear()
            await pc_tools.handle_call("phone-1", self.call(
                listing, tool="github.search_code",
                arguments={"repo_name": "jarvis"}), self.reply)
        self.assertEqual(self.sent[0][1]["status"], "ok")
        self.assertEqual(calls, [("github", "searchCode", {"repoName": "jarvis"})])


class FilesToolTests(_Env):
    async def test_files_recent_only_with_a_readable_folder(self):
        import device_link
        self.providers[:] = [pc_tools._files_tools]
        with mock.patch.object(device_link, "readable_folders", lambda: []):
            self.assertEqual((await self.listing())["tools"], [])
        with mock.patch.object(device_link, "readable_folders", lambda: [("Downloads", Path("."))]):
            tools = (await self.listing())["tools"]
        self.assertEqual([x["name"] for x in tools], ["files.recent"])
        self.assertIsNone(pc_tools.effect_word(tools[0]["name"], tools[0]["description"]))


if __name__ == "__main__":
    unittest.main()
