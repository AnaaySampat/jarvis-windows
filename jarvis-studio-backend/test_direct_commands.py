"""Commands run without a model (direct_commands.py): the phone's cases
(core/src/language/direct_commands*.rs) for what a PC does, chains, learned phrasings,
and the pipeline running them through run_specs."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import direct_commands as d
import memory_store


def cmd(text, tv=False):
    return d.command(text, tv, learned=[])


class MatcherTests(unittest.TestCase):
    def check(self, cases):
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(cmd(text), want)

    def test_reads_a_request_as_plain_words(self):
        s = d.said_of("Hey Jarvis, set a timer for twenty five minutes!")
        self.assertEqual(s.texts, ["hey", "jarvis", "set", "a", "timer", "for", "25", "minutes"])
        self.assertEqual(d.said_of("volume to 40%").texts, ["volume", "to", "40", "percent"])
        self.assertEqual(d.said_of("volume to a hundred").texts, ["volume", "to", "100"])
        self.assertIsNone(d.said_of("set volume to -5"))
        self.assertTrue(d.said_of("is it loud?").asks())
        self.assertFalse(d.said_of("can you lock the screen?").asks())

    def test_the_time_and_the_date_may_be_asked(self):
        t, day = ("get_time", {}), ("get_day", {})
        self.check([(x, t) for x in ("what time is it?", "what's the time", "tell me the time",
                                     "time please", "could you tell me what time it is?",
                                     "what's the time right now")])
        self.check([(x, day) for x in ("what's today's date", "what day is it today",
                                       "what's the date?", "what day of the week is it")])
        self.check([(x, None) for x in ("what time is it in Tokyo", "what time is the match",
                                        "what day is it tomorrow", "what's today",
                                        "have a nice day")])

    def test_volume_steps(self):
        up = ("system_control", {"command": "volume_up"})
        self.check([(x, up) for x in ("turn the volume up", "volume up", "increase the volume",
                                      "turn up the sound", "louder", "make it louder",
                                      "a bit louder please", "raise the volume a little")])
        self.check([("lower the volume", ("system_control", {"command": "volume_down"})),
                    ("make it quieter", ("system_control", {"command": "volume_down"}))])
        self.check([(x, None) for x in ("turn it up", "volume", "turn the volume up and down",
                                        "lower the blinds")])
        self.assertIsNone(cmd("turn the volume up", tv=True), "may mean the TV")

    def test_volume_levels(self):
        self.check([(x, ("set_volume", {"level": n})) for x, n in (
            ("set volume to 40", 40), ("volume 40 percent", 40), ("set the volume at forty", 40),
            ("turn the volume down to 20", 20), ("turn the volume up to 60%", 60),
            ("max volume", 100), ("Please change the volume to 0 percent.", 0))])
        self.check([(x, None) for x in (
            "set volume to 101", "set volume to 4.5", "set volume to -5", "set volume to 40?",
            "set volume to 40 on the TV", "how do I set volume to 40",
            "set volume to 40 and 50")])

    def test_timers(self):
        self.check([(x, ("set_timer", {"seconds": n})) for x, n in (
            ("set a timer for 5 minutes", 300), ("set a 5 minute timer", 300),
            ("5 min timer", 300), ("timer for five minutes", 300),
            ("set a timer for twenty five minutes", 1500), ("timer 90 seconds", 90),
            ("set a timer for an hour", 3600), ("set a timer for half an hour", 1800),
            ("set a timer for an hour and a half", 5400),
            ("set a timer for 1 and a half hours", 5400), ("set a timer for 1.5 hours", 5400),
            ("set a timer for 1 hour 20 minutes", 4800),
            ("set a timer for 1 hour and 20 minutes", 4800),
            ("start a countdown for 10 secs", 10), ("put a timer on for 2 hrs please", 7200))])
        self.check([(x, None) for x in (
            "set a timer for 0 minutes", "set a timer for 9999999 hours", "set a timer for 5",
            "set a timer for 5 minutes tomorrow", "set a timer for 5 minutes and 3 minutes later",
            "cancel my timer", "set a timer", "remind me in 5 minutes",
            "set a timer for 0.5 seconds")])

    def test_lock(self):
        lock = ("system_control", {"command": "lock"})
        self.check([("lock my pc", lock), ("lock the screen please", lock),
                    ("lock screen", lock), ("lock my computer", lock),
                    ("screen lock", None), ("lock it", None),
                    ("turn off screen lock", None)])

    def test_opens_a_named_app_as_said(self):
        self.check([(x, ("open_application", {"name": n})) for x, n in (
            ("Open Spotify.", "Spotify"), ("please launch the Notepad app", "Notepad"),
            ("open up Chrome", "Chrome"), ("start the calculator", "calculator"),
            ("open file explorer", "file explorer"), ("open VS Code", "VS Code"))])
        self.check([(x, None) for x in (
            "open it", "open the door", "open wifi settings", "open youtube.com",
            "open spotify and discord", "start the timer", "open my emails")])


class ChainTests(unittest.TestCase):
    def test_runs_a_chain_of_direct_commands_in_order(self):
        self.assertEqual(d.calls("open Spotify and set volume to 40", learned=[]),
                         [("open_application", {"name": "Spotify"}),
                          ("set_volume", {"level": 40})])
        self.assertEqual(
            d.calls("Lock the screen, then set a timer for 5 minutes. Thanks!", learned=[]),
            [("system_control", {"command": "lock"}), ("set_timer", {"seconds": 300})])
        self.assertEqual(len(d.calls(", ".join(["louder", "quieter"] * 3), learned=[])), 6)

    def test_leaves_anything_but_a_whole_chain_to_the_model(self):
        for text in ("set volume to 40 and play lofi", "open spotify and then",
                     ", ".join(["louder", "quieter", "lock my pc"] * 3),
                     "what's the weather and the time"):
            with self.subTest(text=text):
                self.assertIsNone(d.calls(text, learned=[]))

    def test_a_chain_that_all_worked_says_each_result(self):
        ok = [{"ok": True, "message": "Opened Spotify"},
              {"ok": True, "message": "Volume set to 40%."}]
        self.assertEqual(d.reply(ok), "Opened Spotify. Volume set to 40%.")

    def test_a_chain_says_which_step_failed_and_what_never_ran(self):
        out = d.reply([{"ok": True, "message": "Opened Spotify."},
                       {"ok": False, "message": "Setting an exact volume needs pycaw."}])
        self.assertIn("I couldn't finish all of that", out)
        self.assertIn("(failed) Setting an exact volume needs pycaw.", out)
        out = d.reply([{"ok": True, "message": "Locking your screen."}],
                      [("set_timer", {"seconds": 300})])
        self.assertIn("Stopped, so this didn't run: set a timer for 5 minutes.", out)
        self.assertEqual(d.reply([]), "Stopped. None of that ran.")

    def test_one_failed_command_says_its_own_words(self):
        self.assertEqual(d.reply([{"ok": False, "message": "Couldn't find Steam"}]),
                         "Couldn't find Steam.")

    def test_a_timer_runs_as_a_timer(self):
        self.assertEqual(d.spec("set_timer", {"seconds": 300}),
                         {"type": "timer", "when": "in 300 seconds"})
        self.assertEqual(d.spec("set_volume", {"level": 40}),
                         {"type": "set_volume", "level": 40})


class LearnedTests(unittest.TestCase):
    def setUp(self):
        root = Path(tempfile.mkdtemp(prefix="jarvis-phrasings-"))
        p = mock.patch.object(memory_store, "_mem_dir", lambda: root)
        p.start()
        self.addCleanup(p.stop)

    def phrase(self, text, name, args, after=""):
        got = d.learnable(text, name, args, after)
        return got and got["phrase"]

    def test_learns_a_phrasing_without_its_filler(self):
        mute = ("system_control", {"command": "mute"})
        self.assertEqual(self.phrase("kill the sound", *mute), "kill sound")
        self.assertEqual(self.phrase("please kill the sound now", *mute), "kill sound")
        self.assertEqual(self.phrase("crank it to 70", "set_volume", {"level": 70}), None,
                         "leans on the conversation")
        self.assertEqual(self.phrase("set the volume to 70", "set_volume", {"level": 70}),
                         None, "the matcher already knows it")
        self.assertEqual(self.phrase("crank the tunes to 70", "set_volume", {"level": 70}),
                         "crank tunes #")

    def test_does_not_learn_what_it_cannot_trust(self):
        mute = ("system_control", {"command": "mute"})
        for text, after in (("kill the sound", "Mute or pause?"),
                            ("kill the sound and lock", ""), ("don't kill the sound", ""),
                            ("kill the sound tomorrow", ""), ("yes", ""), ("do it", ""),
                            ("kill the sound for a minute", "")):
            with self.subTest(text=text):
                self.assertIsNone(d.learnable(text, *mute, after))
        self.assertIsNone(d.learnable("crank the tunes to 70", "set_volume", {"level": 60}),
                          "the value must read back as the model called it")
        self.assertIsNone(d.learnable("kill the sound", "power_control",
                                      {"command": "shutdown"}), "never a power command")

    def test_runs_directly_after_the_model_answered_twice_the_same_way(self):
        mute = ("system_control", {"command": "mute"})
        self.assertEqual(d.learn_from("kill the sound", *mute, now=1)["seen"], 1)
        self.assertIsNone(d.calls("kill the sound"), "once is not enough")
        self.assertEqual(d.learn_from("please kill the sound", *mute, now=2)["seen"], 2)
        self.assertEqual(d.calls("kill the sound"), [mute])
        self.assertEqual(d.calls("kill the sound and lock my pc"),
                         [mute, ("system_control", {"command": "lock"})], "in a chain too")
        self.assertIsNone(d.command("kill the sound", tv=True), "a TV may be meant")
        # Answered another way: it starts over.
        self.assertEqual(d.learn_from("kill the sound", "system_control",
                                      {"command": "play_pause"}, now=3)["seen"], 1)
        self.assertIsNone(d.calls("kill the sound"))
        d.forget("kill sound")
        self.assertEqual(d.phrasings(), [])

    def test_a_volume_phrasing_reads_each_new_level(self):
        d.learn_from("crank the tunes to 70", "set_volume", {"level": 70})
        d.learn_from("crank the tunes to 30", "set_volume", {"level": 30})
        self.assertEqual(d.calls("crank the tunes to 55"), [("set_volume", {"level": 55})])


class PipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_direct_chain_runs_through_run_specs_without_a_model(self):
        import main
        emitted, ran = [], []

        async def fake_emit(event, data=None):
            emitted.append((event, data))

        def fake_run_specs(specs):
            ran.extend(specs)
            return [{"type": specs[0]["type"], "ok": True, "message": f"did {specs[0]['type']}"}]

        async def no_model(*a, **k):
            raise AssertionError("the model was asked")

        with mock.patch.object(main, "emit", fake_emit), \
             mock.patch.object(main, "run_specs", fake_run_specs), \
             mock.patch.object(main, "_tts", None), \
             mock.patch.object(main, "_interrupt", None), \
             mock.patch.object(main, "_tv_paired", lambda: False), \
             mock.patch.object(main, "_apply_action_side_effects", mock.AsyncMock()), \
             mock.patch.object(main, "remember_turn_outcome") as remembered, \
             mock.patch.object(main.direct_commands, "confirmed", lambda: []), \
             mock.patch.object(main, "_chat_turn", no_model):
            self.assertTrue(await main._direct_turn("lock my pc and set volume to 40"))
            self.assertFalse(await main._direct_turn("what's the weather like"))
            # A step that needs approval goes to the model path, which asks.
            with mock.patch.object(main, "needs_permission", lambda s: (True, "k", "d")):
                self.assertFalse(await main._direct_turn("open notepad"))
        self.assertEqual(ran, [{"type": "system", "target": "lock"},
                               {"type": "set_volume", "level": 40}])
        end = [d_ for e, d_ in emitted if e == "response_end"]
        self.assertEqual(end[0]["text"], "did system. did set_volume.")
        remembered.assert_called_once()


if __name__ == "__main__":
    unittest.main()
