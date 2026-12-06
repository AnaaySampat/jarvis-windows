"""Artifacts (artifacts.py): the phone's cases for the writer prompt, cleaning, receipts
and edits (core/src/content/artifacts.rs), the store with its versions, the rule that a
tool result carries a receipt and never the content, and STOP cutting off the writer."""

import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import artifacts as art
from llm import live_tools as lt


class PureTests(unittest.TestCase):
    def test_an_edit_changes_exactly_one_place(self):
        self.assertEqual(art.apply_edit("a cat. a dog.", "a dog", "a fox"), ("a cat. a fox.", ""))
        self.assertEqual(art.apply_edit("keep this. cut this.", " cut this.", ""),
                         ("keep this.", ""))
        self.assertIn("2 times", art.apply_edit("a cat. a cat.", "a cat", "x")[1])
        self.assertIn("isn't in it", art.apply_edit("a cat.", "a dog", "x")[1])
        self.assertEqual(art.apply_edit("# Notes\n", "", "More."), ("# Notes\n\nMore.", ""))
        self.assertEqual(art.apply_edit("", "", "First."), ("First.", ""))
        self.assertIsNone(art.apply_edit("x", "", "  ")[0])

    def test_the_writer_is_told_what_to_write(self):
        system, user = art.writer_messages("code", "Sorter", "sort a list")
        self.assertTrue(system.startswith("You write source code for JARVIS's user."))
        self.assertEqual(user, 'Build source code: "Sorter".\n\nsort a list')
        system, user = art.writer_messages("page", "T", "r", "", "<html>")
        self.assertIn("WHOLE new version", system)
        self.assertTrue(user.endswith("<<<CURRENT\n<html>\nCURRENT>>>"))
        self.assertTrue(user.startswith("Build a web page:"))

    def test_replies_are_unwrapped(self):
        self.assertEqual(art.clean_output("doc", "```markdown\n# Hi\n\n```rs\nx\n```\n```"),
                         "# Hi\n\n```rs\nx\n```")
        self.assertEqual(art.clean_output("doc", "  # Hi  "), "# Hi")
        self.assertEqual(art.clean_output("code", "Sure:\n```py\nprint(1)\n```\nDone"), "print(1)")
        self.assertEqual(art.clean_output("code", "print(1)"), "print(1)")
        self.assertEqual(art.clean_output("page", "Here:\n<!DOCTYPE html><p>x"), "<!DOCTYPE html><p>x")
        self.assertEqual(art.clean_output("page", "<html></html>"), "<html></html>")

    def test_receipts_name_the_id_and_the_voice_leaves_it_out(self):
        a = {"id": "abc12", "title": "My tool", "kind": "code", "language": "rust"}
        self.assertTrue(art.receipt(a, False).startswith('Made the rust code "My tool" (artifact abc12).'))
        self.assertTrue(art.receipt({**a, "language": ""}, True).startswith('Updated the code "My tool"'))
        from tts.speech_text import speakable
        self.assertEqual(speakable(art.receipt(a, False)),
                         'Made the rust code "My tool". It\'s in the chat as a card: click it to open it.')


class StoreTests(unittest.TestCase):
    def setUp(self):
        root = Path(tempfile.mkdtemp(prefix="jarvis-artifacts-"))
        p = mock.patch.object(art.storage, "get_root", lambda: root)
        p.start()
        self.addCleanup(p.stop)
        art.on_screen = ""

    def make(self, write, **spec):
        return art.make({"kind": "doc", "title": "Notes", "request": "notes on cells", **spec},
                        write=write, now=spec.pop("now", None) or time.time())

    def test_makes_one_and_the_result_is_a_receipt_never_the_content(self):
        asked = []

        def write(system, user):
            asked.append((system, user))
            return "```markdown\n# Cells\n\nThe unit of life.\n```"
        r = self.make(write)
        self.assertTrue(r["ok"])
        a = art.get(r["artifact"]["id"])
        self.assertEqual(a["content"], "# Cells\n\nThe unit of life.")
        self.assertNotIn("unit of life", repr(r), "the content stays out of the tool result")
        self.assertNotIn("feed_to_model", r)
        self.assertEqual([x["title"] for x in art.listing()], ["Notes"])

    def test_a_rewrite_keeps_the_old_version_and_restoring_loses_nothing(self):
        first = self.make(lambda s, u: "# v1")
        aid = first["artifact"]["id"]
        seen = []

        def rewrite(system, user):
            seen.append(user)
            return "# v2"
        r = self.make(rewrite, edit_id=aid, request="make it v2")
        self.assertIn("Updated the document", r["message"])
        self.assertIn("<<<CURRENT\n# v1\nCURRENT>>>", seen[0])
        a = art.get(aid)
        self.assertEqual((a["content"], [v["content"] for v in a["versions"]]), ("# v2", ["# v1"]))
        art.restore(aid, 0)
        a = art.get(aid)
        self.assertEqual((a["content"], [v["content"] for v in a["versions"]]),
                         ("# v1", ["# v1", "# v2"]))

    def test_says_what_went_wrong_and_saves_nothing(self):
        self.assertIn("no artifact zzzz9", self.make(lambda s, u: "x", edit_id="zzzz9")["message"])
        self.assertIn("came back empty", self.make(lambda s, u: "  ")["message"])
        self.assertIn("came back empty",
                      art.make({"kind": "page", "title": "P", "request": "r"},
                               write=lambda s, u: "just words")["message"])
        self.assertIn("couldn't write it",
                      self.make(lambda s, u: (_ for _ in ()).throw(RuntimeError("all routes failed")))["message"])
        self.assertEqual(art.listing(), [])

    def test_the_editor_reads_then_changes_one_exact_part(self):
        aid = self.make(lambda s, u: "# Cells\n\nThe unit of life.")["artifact"]["id"]
        art.on_screen = aid
        read = art.edit({"do": "read"})
        self.assertEqual(read["feed_to_model"]["content"], "# Cells\n\nThe unit of life.")
        self.assertIn("characters 0-26 of 26", read["message"])
        self.assertIn("times: include more", art.edit({"do": "change", "id": aid, "find": "e",
                                                       "text": "x"})["message"])
        r = art.edit({"do": "change", "id": aid, "find": "unit of life", "text": "basic unit"})
        self.assertTrue(r["ok"])
        self.assertEqual(art.get(aid)["content"], "# Cells\n\nThe basic unit.")
        self.assertIn("nothing changed",
                      art.edit({"do": "change", "id": aid, "find": "basic", "text": "basic"})["message"])
        self.assertEqual(art.save_draft(aid, "# Mine")["ok"], True)
        self.assertEqual([v["content"] for v in art.get(aid)["versions"]],
                         ["# Cells\n\nThe unit of life.", "# Cells\n\nThe basic unit."])

    def test_only_ids_it_made_name_a_file(self):
        for bad in ("../secrets", "a/b", "", "X" * 30, "..\\x"):
            self.assertIsNone(art.get(bad), bad)


class ToolTests(unittest.TestCase):
    def setUp(self):
        lt._recent.clear()
        lt._used.clear()

    def test_the_tools_lower_to_their_actions(self):
        self.assertEqual(lt.to_spec("make_artifact", {"kind": "page", "title": "T", "request": "r"}),
                         {"type": "artifact", "kind": "page", "title": "T", "request": "r",
                          "language": "", "edit_id": ""})
        self.assertEqual(lt.to_spec("edit_artifact", {"action": "change", "find": "a", "text": "b"}),
                         {"type": "edit_artifact", "do": "change", "id": "", "find": "a",
                          "text": "b", "from": 0})

    def test_asking_for_one_loads_the_maker_but_never_the_editor(self):
        names = lambda: {d["name"] for d in lt.turn_declarations()}   # noqa: E731
        lt.begin_turn("build me a tip calculator app")
        self.assertIn("make_artifact", names())
        lt.begin_turn("edit the document and fix the second heading")
        self.assertNotIn("edit_artifact", names())

    def test_the_dispatcher_runs_it_without_asking(self):
        from actions import run_specs
        with mock.patch.object(art, "make", lambda spec: {"type": "artifact", "ok": True,
                                                          "message": "Made it."}):
            [r] = run_specs([{"type": "artifact", "kind": "doc", "title": "T", "request": "r"}])
        self.assertEqual(r["message"], "Made it.")
        self.assertNotIn("needs_permission", r)


class StopTests(unittest.IsolatedAsyncioTestCase):
    async def test_stop_cuts_off_the_writer(self):
        stop = asyncio.Event()
        art.attach(asyncio.get_running_loop(), stop)
        self.addCleanup(art.attach, None, None)

        async def slow(*a, **k):
            await asyncio.sleep(60)
            return "# never"
        loop = asyncio.get_running_loop()
        with mock.patch("llm.groq_bridge.quick_completion", slow):
            t0 = time.monotonic()
            job = loop.run_in_executor(None, art._write, "system", "user")
            await asyncio.sleep(0.3)
            stop.set()
            with self.assertRaises(art._Stopped):
                await asyncio.wait_for(job, 3)
        self.assertLess(time.monotonic() - t0, 2)

    async def test_asked_on_the_loop_itself_it_refuses_instead_of_freezing(self):
        art.attach(asyncio.get_running_loop(), asyncio.Event())
        self.addCleanup(art.attach, None, None)
        with self.assertRaisesRegex(RuntimeError, "own thread"):
            art._write("system", "user")


if __name__ == "__main__":
    unittest.main()
