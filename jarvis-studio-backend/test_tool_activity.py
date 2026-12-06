"""The chat's "Tools used" rows (tool_activity.py): each row's state comes from its own
result, a call the dispatcher didn't run says so, and no argument ever leaves."""

import unittest

import tool_activity as ta


class ToolActivityTests(unittest.TestCase):
    def test_rows_never_carry_the_arguments(self):
        rows = ta.rows([{"name": "send_to_me", "args": {"text": "my bank pin is 1234"}, "spec_type": "send_to_me"},
                        {"name": "set_volume", "args": {"level": 30}, "spec_type": "set_volume"},
                        {"name": "load_tools", "args": {"group": "send"}, "spec_type": "load_tools"},
                        {"name": "brand_new_tool", "args": {}, "spec_type": "x"}], 1000.0)
        self.assertNotIn("1234", repr(rows))
        self.assertEqual([(r["title"], r["input"], r["state"]) for r in rows], [
            ("Send it to you", "Inputs kept private", "running"),
            ("Set the volume", "Volume: 30%", "running"),
            ("Brand new tool", "Inputs kept private", "running")])

    def test_each_row_takes_the_state_its_result_reports(self):
        rows = ta.rows([{"name": n, "args": {}, "spec_type": t} for n, t in (
            ("open_application", "open_app"), ("web_search", "web_search"), ("delete_file", "delete_file"),
            ("computer_task", "computer_task"), ("get_time", "time"), ("open_website", "open_url"))], 1000.0)
        done = ta.finish(rows, [
            {"type": "open_app", "ok": True, "message": "Opened Notepad."},
            {"type": "web_search", "ok": False, "message": "No results."},
            {"type": "delete_file", "needs_permission": True, "ok": None},
            {"type": "computer_task", "ok": False, "status": "unverified"},
            {"type": "time", "ok": False, "status": "stopped"},
        ], 2500.0)
        self.assertEqual([r["state"] for r in done],
                         ["completed", "failed", "waiting_for_approval", "unconfirmed", "stopped", "not_run"])
        self.assertEqual(done[0]["summary"], "Opened Notepad.")
        self.assertEqual(done[0]["elapsedMs"], 1500)
        self.assertEqual(done[5]["summary"], "The dispatcher didn't run it.")

    def test_two_calls_of_one_type_take_their_results_in_order(self):
        rows = ta.rows([{"name": "open_application", "args": {}, "spec_type": "open_app"}] * 2, 0.0)
        done = ta.finish(rows, [{"type": "open_app", "ok": True}, {"type": "open_app", "ok": False}], 1.0)
        self.assertEqual([r["state"] for r in done], ["completed", "failed"])
        self.assertNotEqual(done[0]["id"], done[1]["id"])


if __name__ == "__main__":
    unittest.main()
