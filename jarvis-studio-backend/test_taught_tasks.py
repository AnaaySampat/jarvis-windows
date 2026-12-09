"""Taught tasks: compile a recording, replay it against a fake screen, promote after
three verified runs, turn off on drift. No Windows APIs (actions/teach_uia.py is the
real screen)."""

import pathlib
import tempfile
import unittest
from unittest import mock

import memory_store
import taught_tasks as tt


def A(aid="", name="", ct="ButtonControl", **extra):
    return {"automation_id": aid, "name": name, "control_type": ct, **extra}


NEW = A("newTab", "New tab")
EDIT = A("", "Text editor", "DocumentControl")
SAVE_AS = A("", "Save as", "MenuItemControl")


def recording():
    """Notepad: new tab, type, open the File menu's Save as."""
    return {
        "exe": "Notepad.exe", "exe_path": "C:/Windows/notepad.exe", "app_label": "Notepad",
        "truncated": False,
        "start": [NEW, EDIT],
        "events": [
            {"kind": "click", "target": NEW, "after": [NEW, EDIT, A("tab2", "Untitled", "TabItemControl")]},
            {"kind": "click", "target": EDIT, "after": [NEW, EDIT, A("tab2", "Untitled", "TabItemControl")]},
            {"kind": "set_text", "target": EDIT, "after": [NEW, EDIT, A("tab2", "Untitled", "TabItemControl")]},
            {"kind": "click", "target": A("File", "File", "MenuItemControl"), "after": [NEW, EDIT, SAVE_AS]},
        ],
    }


class FakeScreen:
    """Controls appear as the recorded app would show them."""

    def __init__(self, inert=False, extra_new=0):
        self.shown = [NEW, EDIT, A("File", "File", "MenuItemControl")]
        self.values = {}
        self.inert, self.extra_new = inert, extra_new
        self.clicks = []

    def open_app(self, app):
        return True

    def find(self, a):
        return [c for c in self.shown if tt.key(c) == tt.key(a)]

    def click(self, c):
        self.clicks.append(c)
        if self.inert:
            return
        if tt.key(c) == tt.key(NEW):
            self.shown.append(A("tab2", "Untitled", "TabItemControl"))
            self.shown += [EDIT] * self.extra_new   # a second look-alike of the next step
        if c.get("automation_id") == "File":
            self.shown.append(SAVE_AS)

    def set_value(self, c, text):
        self.values[tt.key(c)] = text

    def value(self, c):
        return self.values.get(tt.key(c))

    def anchors(self):
        return list(self.shown)


class TaughtTasks(unittest.TestCase):
    def setUp(self):
        root = pathlib.Path(tempfile.mkdtemp())
        p = mock.patch.object(memory_store, "_mem_dir", lambda: root)
        p.start()
        self.addCleanup(p.stop)

    def save(self, name="New note"):
        c = tt.compile_recording(recording(), name, ["new note"])
        self.assertEqual(c["problems"], [])
        return tt.save_task(c["task"])

    def test_compile_lists_steps_and_makes_typed_text_a_parameter(self):
        c = tt.compile_recording(recording(), "New note", [])
        self.assertTrue(c["ok"])
        self.assertEqual(c["steps"], ["Open Notepad", "Click “New tab”", "Click “Text editor”",
                                      "Type into “Text editor”", "Click “File”"])
        self.assertEqual(c["task"]["params"], ["text_editor"])
        # Step 1's postcondition: the new tab that appeared, and the next control.
        self.assertEqual([tt.key(a) for a in c["task"]["steps"][0]["post"]],
                         [tt.key(EDIT), ("id", "tab2", "TabItemControl")])
        self.assertEqual([tt.key(a) for a in c["task"]["steps"][3]["post"]], [tt.key(SAVE_AS)])

    def test_refusals_say_why(self):
        r = recording()
        r["events"][0]["target"] = A("", "Inbox (12)", "ListItemControl")
        r["events"][1]["target"] = A("", "Password", "EditControl", password=True)
        r["events"][3]["target"] = A("sendBtn", "Send")
        problems = " ".join(tt.compile_recording(r, "x", [])["problems"])
        self.assertIn("numbers", problems)
        self.assertIn("password field", problems)
        self.assertIn("sends, deletes", problems)
        r = recording()
        r["events"][0]["target"] = dict(NEW, count=3)
        self.assertIn("3 controls", tt.compile_recording(r, "x", [])["problems"][0])

    def test_three_verified_runs_promote_it_and_only_then_the_model_can_run_it(self):
        task = self.save()
        self.assertFalse(tt.run({"task_id": task["id"]}, ui=FakeScreen())["ok"])
        for n in range(3):
            screen = FakeScreen()
            out = tt.replay(task, {"text_editor": "hello"}, screen)
            self.assertTrue(out["ok"], out)
            self.assertEqual(out["checked"], out["expected"])
            self.assertEqual(screen.values[tt.key(EDIT)], "hello")
            tt.record_outcome(task["id"], task["revision"], out)
        self.assertEqual(tt.get(task["id"])["status"], "verified")
        self.assertIn(task["id"], tt.tool_description())
        res = tt.run({"task_id": task["id"], "parameters": '{"text_editor": "hi"}'}, ui=FakeScreen())
        self.assertTrue(res["ok"], res)

    def test_a_screen_that_does_nothing_fails_the_postcondition_and_turns_it_off(self):
        task = self.save()
        out = tt.replay(task, {"text_editor": "x"}, FakeScreen(inert=True), post_s=0.05, poll_s=0.01)
        self.assertEqual(out["kind"], "postcondition_failed")
        self.assertFalse(out["ok"])
        tt.record_outcome(task["id"], task["revision"], out)
        self.assertEqual(tt.get(task["id"])["status"], "disabled")

    def test_ambiguity_is_drift_and_nothing_is_clicked_after_it(self):
        task = self.save()
        screen = FakeScreen(extra_new=1)
        out = tt.replay(task, {"text_editor": "x"}, screen, resolve_s=0.05, poll_s=0.01)
        self.assertEqual(out["kind"], "drift")
        self.assertIn("2 controls match", out["summary"])
        self.assertEqual(len(screen.clicks), 1)

    def test_missing_parameter_and_stop(self):
        task = self.save()
        self.assertEqual(tt.replay(task, {}, FakeScreen())["kind"], "execution_failed")
        out = tt.replay(task, {"text_editor": "x"}, FakeScreen(), should_stop=lambda: True)
        self.assertEqual(out["kind"], "cancelled")

    def test_recording_it_again_starts_over(self):
        task = self.save()
        out = tt.replay(task, {"text_editor": "x"}, FakeScreen())
        tt.record_outcome(task["id"], task["revision"], out)
        again = self.save()
        self.assertEqual((again["id"], again["revision"], again["runs"]), (task["id"], 2, []))
        # A run of the old revision that finishes late doesn't count.
        self.assertEqual(tt.record_outcome(task["id"], 1, out), "")
        self.assertEqual(len(tt.all_tasks()), 1)


class HudHandlers(unittest.IsolatedAsyncioTestCase):
    """Finish → review → save through main's teach.* handlers (no real hook)."""

    async def test_finish_review_save(self):
        import main
        root = pathlib.Path(tempfile.mkdtemp())
        emit = mock.AsyncMock()
        rec = mock.Mock(label="Notepad")
        rec.finish.return_value = recording()
        with mock.patch.object(memory_store, "_mem_dir", lambda: root), \
                mock.patch.object(main, "emit", emit), \
                mock.patch.dict(main._teach, {"rec": rec, "review": None, "running": False,
                                              "note": "", "lines": []}):
            await main.handle_teach_finish({})
            state = [c.args[1] for c in emit.call_args_list if c.args[0] == "teach.state"][-1]
            self.assertEqual(state["recording"], "")
            self.assertIn("Click “New tab”", state["review"]["steps"])
            await main.handle_teach_save({"name": "send it", "triggers": ""})
            self.assertIn("sending", main._teach["note"])      # refused, review kept
            self.assertIsNotNone(main._teach["review"])
            await main.handle_teach_save({"name": "New note", "triggers": "new note, fresh note"})
            self.assertIsNone(main._teach["review"])
            self.assertEqual([t["triggers"] for t in tt.all_tasks()], [["new note", "fresh note"]])
            memory = [c.args[1] for c in emit.call_args_list if c.args[0] == "memory"][-1]
            self.assertEqual(memory["taught"][0]["status"], "candidate")


class NeverFromThePhone(unittest.TestCase):
    def test_teach_handlers_are_not_remote(self):
        src = pathlib.Path(__file__).with_name("main.py").read_text(encoding="utf-8")
        allow = src[src.index("set_remote_allowed({"):]
        allow = allow[:allow.index("})")]
        self.assertNotIn("teach.", allow)
        self.assertIn('register_handler("teach.start"', src)


if __name__ == "__main__":
    unittest.main()
