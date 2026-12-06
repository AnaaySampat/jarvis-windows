"""The chat loop's honesty and latency rules, ported from the phone (2026-09-26 to
2026-10-19): follow-up steps know what was asked, the step cap ends in an answer, a
task that acted and failed isn't re-run, a model's 400 moves on to the next model,
slow models go to the back, and a bare "OK." without a tool call counts as a claim."""

import asyncio
import unittest
from unittest import mock

import main
from llm import groq_bridge as gb
from llm import live_tools as lt
from llm import quota


class AgenticLoopTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        main._interrupt = None
        main._acted_and_failed.clear()
        lt._recent.clear()
        lt._used.clear()

    async def _loop(self, script, feeds, user_text="how many PDFs are in Downloads?"):
        """Run _agentic_loop with a scripted model: each entry is the list of tool calls
        that step makes ([] = it answers). Returns (prompts, final kwargs)."""
        prompts, calls = [], []

        async def fake_stream(prompt, **kw):
            prompts.append(prompt)
            calls.append(kw)
            step = script.pop(0) if script else []
            if kw.get("tool_sink") is not None:
                kw["tool_sink"].extend(step)
            return "" if step else "There are 3 PDFs, sir."

        async def fake_surface(results, _text):
            return [{"name": "result", "content": "more"}]

        with mock.patch.object(main, "_stream_and_speak", fake_stream), \
             mock.patch.object(main, "_surface_results", fake_surface), \
             mock.patch.object(main, "_tts", None):
            await main._agentic_loop(feeds, user_text)
        return prompts, calls

    async def test_follow_up_steps_see_the_request(self):
        prompts, _ = await self._loop([[]], [{"name": "listing", "content": "a.pdf"}])
        self.assertIn('My request was: "how many PDFs are in Downloads?"', prompts[0])

    async def test_the_step_cap_ends_in_an_answer_with_no_tools(self):
        call = {"name": "get_time", "args": {}}
        script = [[call] for _ in range(main._MAX_AGENTIC_STEPS)]
        prompts, calls = await self._loop(script, [{"name": "x", "content": "y"}])
        self.assertEqual(len(prompts), main._MAX_AGENTIC_STEPS + 1)
        self.assertIn("Take NO further action", prompts[-1])
        self.assertIsNone(calls[-1]["tool_sink"])
        self.assertTrue(calls[-1]["speak"])
        # If even that call says nothing, the results' own lines are said instead.
        self.assertIn("Here's where I got to", calls[-1]["empty_reply"])


class PipelineTests(unittest.IsolatedAsyncioTestCase):
    """One whole text turn through main._run_pipeline with a scripted model: the
    first reply only loads a tool group, the follow-up step uses the tool it
    brought in, the last answers."""

    async def test_load_tools_then_use_the_loaded_tool_then_answer(self):
        script = [
            [{"id": "1", "name": "load_tools", "args": {"groups": ["planner"]}}],
            [{"id": "2", "name": "manage_schedule", "args": {"action": "get"}}],
            "You have nothing on today, sir.",
        ]
        palettes, prompts, events, ran = [], [], [], []

        async def fake_stream_route(route, messages, max_tokens, temperature, text,
                                    use_tools, tool_sink):
            palettes.append({d["name"] for d in lt.turn_declarations()})
            prompts.append(text)
            step = script.pop(0)
            if isinstance(step, str):
                yield step, step
            else:
                tool_sink.extend(step)
            return

        async def fake_walk(text="", pinned="", task_tier="", skip=None, slow_last=False,
                            prompt_chars=0):
            yield quota.Route("gemini", "gemini-3.5-flash", 0)

        async def fake_emit(event, data=None, **kw):
            events.append((event, data))

        real_run_specs = main.run_specs
        agenda = {"type": "schedule", "ok": True, "message": "Nothing today.",
                  "feed_to_model": {"name": "agenda", "content": "Nothing today."}}

        def spy_run_specs(specs):            # the real dispatcher, minus the real agenda
            ran.extend(sp.get("type") for sp in specs)
            return [agenda if sp.get("type") == "schedule" else real_run_specs([sp])[0]
                    for sp in specs]

        lt._recent.clear()
        lt._used.clear()
        main._pipeline_lock = asyncio.Lock()
        main._interrupt = None
        with mock.patch.object(gb, "_stream_route", fake_stream_route), \
             mock.patch.object(gb, "_walk_routes", fake_walk), \
             mock.patch.object(gb, "_key_for", lambda m: "k"), \
             mock.patch.object(gb, "tools_enabled", lambda m: True), \
             mock.patch.object(gb, "_persist_history", lambda: None), \
             mock.patch.object(main, "emit", fake_emit), \
             mock.patch.object(main, "run_specs", spy_run_specs), \
             mock.patch.object(main, "_tts", None), \
             mock.patch.object(main, "emit_schedule", mock.AsyncMock()), \
             mock.patch.object(main, "_log_commands", mock.AsyncMock()), \
             mock.patch.object(main, "_remember_outcomes", lambda r: None):
            await main._run_pipeline("hmm, anything going on?")

        self.assertEqual(ran, ["load_tools", "schedule"])
        self.assertNotIn("manage_schedule", palettes[0])      # not cued by the words
        self.assertIn("manage_schedule", palettes[1])         # loaded for the follow-up
        self.assertIn('My request was: "hmm, anything going on?"', prompts[1])
        cards = [d for e, d in events if e in ("action", "response_end")]
        self.assertFalse(any(a.get("type") == "load_tools"
                             for d in cards for a in (d if isinstance(d, list)
                                                      else d.get("actions", []))))
        said = [d.get("text") for e, d in events if e == "response_end"]
        self.assertIn("You have nothing on today, sir.", said)


class NoRepeatTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        main._interrupt = None
        main._autopilot_owner = ""
        main._acted_and_failed.clear()

    async def test_a_task_that_acted_and_failed_is_not_run_again_this_request(self):
        runs = []

        async def fake_run(kind, goal, **kw):
            runs.append(goal)
            return {"ok": False, "steps": ["clicked Send"], "summary": "Couldn't confirm."}

        async def fake_emit(*a, **k):
            return None

        with mock.patch.object(main.autopilot, "run_task", fake_run), \
             mock.patch.object(main, "_users_chrome", mock.AsyncMock(return_value=False)), \
             mock.patch.object(main, "emit", fake_emit), \
             mock.patch.object(main, "_tts", None), \
             mock.patch.object(main.playbooks, "autopilot_hint", lambda g: ""), \
             mock.patch.object(main, "note_outcome", lambda t: None):
            await main._run_autopilot_task({"type": "computer_task", "goal": "send it"})
            again = await main._run_autopilot_task(
                {"type": "computer_task", "goal": "send the message again"})
            self.assertEqual(runs, ["send it"])
            self.assertIn("won't run it again", again)
            # A different kind is still allowed, and the next request starts clean.
            await main._run_autopilot_task({"type": "browser_task", "goal": "look it up"})
            self.assertEqual(len(runs), 2)


class AutopilotReportingTests(unittest.IsolatedAsyncioTestCase):
    async def _run(self, outcome, *, logging_error=False, idle_error=False, kind="browser"):
        events, memories, report = [], [], {}
        main._interrupt = None
        main._autopilot_owner = ""
        main._acted_and_failed.clear()

        async def emit(event, data=None):
            if idle_error and event == "status" and data == "idle":
                raise ConnectionError("status delivery unavailable")
            events.append((event, data))

        with mock.patch.object(main.autopilot, "run_task", mock.AsyncMock(return_value=outcome)), \
             mock.patch.object(main.tv_operator, "run_task", mock.AsyncMock(return_value=outcome)), \
             mock.patch.object(main, "_users_chrome", mock.AsyncMock(return_value=False)), \
             mock.patch.object(main, "emit", emit), \
             mock.patch.object(main, "_tts", None), \
             mock.patch.object(main.playbooks, "autopilot_hint", lambda g: ""), \
             mock.patch.object(main.playbooks, "capture_auto", lambda *a: None), \
             mock.patch.object(main, "_log_commands", mock.AsyncMock(side_effect=RuntimeError("display unavailable") if logging_error else None)), \
             mock.patch.object(main, "note_outcome", memories.append):
            final = await main._run_autopilot_task({"type": f"{kind}_task", "kind": kind,
                                                   "goal": "Save the report"}, report=report)
        return final, report, events, memories

    async def test_a_logging_failure_cannot_overwrite_a_confirmed_success(self):
        receipt = main.agent_results.receipt("completion_check", "Report saved")
        final, report, events, _ = await self._run(
            {"ok": True, "summary": "Saved the report.", "steps": ["Clicked Save"], "evidence": [receipt]},
            logging_error=True)
        self.assertEqual(final, "Saved the report.")
        self.assertTrue(report["ok"])
        self.assertEqual(report["evidence"], [receipt])
        terminals = [d for e, d in events if e == "agent_task_end"]
        self.assertEqual(len(terminals), 1)
        self.assertEqual(terminals[0]["status"], "succeeded")

    async def test_unverified_outcome_stays_distinct_from_failure_in_ui_and_memory(self):
        receipt = main.agent_results.receipt("tool_result", "Clicked Save")
        final, report, events, memories = await self._run(
            {"ok": False, "status": "unverified", "summary": "Save ran; completion needs checking.",
             "steps": ["Clicked Save"], "evidence": [receipt]})
        self.assertEqual(report["status"], "unverified")
        self.assertEqual(report["summary"], final)
        self.assertEqual([d["status"] for e, d in events if e == "agent_task_end"], ["unverified"])
        self.assertIn("completion unverified", memories[0])
        self.assertNotIn("stopped before finishing", memories[0])
        self.assertIn("browser", main._acted_and_failed, "uncertain side effects must not be replayed")

    async def test_ui_and_report_agree_when_a_success_has_no_receipt(self):
        final, report, events, _ = await self._run({"ok": True, "summary": "Saved."})
        terminal = [d for e, d in events if e == "agent_task_end"][0]
        self.assertFalse(terminal["ok"])
        self.assertEqual(terminal["status"], report["status"])
        self.assertEqual(report["status"], "unverified")
        self.assertEqual(report["summary"], final)

    async def test_uncertain_work_is_not_replayable_after_a_logging_failure(self):
        await self._run({"ok": False, "status": "unverified", "summary": "Save ran; check the result.",
                         "steps": ["Clicked Save"]}, logging_error=True)
        self.assertIn("browser", main._acted_and_failed)

    async def test_idle_delivery_failure_cannot_escape_after_success(self):
        final, report, events, _ = await self._run(
            {"ok": True, "summary": "Saved the report.",
             "evidence": [main.agent_results.receipt("completion_check", "Report saved")]}, idle_error=True)
        self.assertEqual(final, "Saved the report.")
        self.assertTrue(report["ok"])
        self.assertEqual([d["status"] for e, d in events if e == "agent_task_end"], ["succeeded"])

    async def test_browser_receipt_gate_preserves_legacy_tv_completion(self):
        final, report, events, _ = await self._run(
            {"ok": True, "summary": "Playing the video.", "steps": ["Pressed Play"]}, kind="tv")
        self.assertEqual(final, "Playing the video.")
        self.assertTrue(report["ok"])
        self.assertEqual([d["status"] for e, d in events if e == "agent_task_end"], ["succeeded"])


class RouteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        gb._chat_latency.clear()

    def test_slow_models_go_to_the_back_in_quality_order(self):
        a, b, c = (quota.Route("gemini", m, 0) for m in ("best", "mid", "low"))
        gb.note_chat_latency(a, 14.0, now=1000.0)
        self.assertEqual(gb.fast_first([a, b, c], now=1001.0), [b, c, a])
        # Forgotten after an hour.
        self.assertEqual(gb.fast_first([a, b, c], now=1000.0 + 3601), [a, b, c])

    def test_only_a_real_no_tools_400_marks_a_model(self):
        self.assertTrue(gb._rejects_tools("tool calling is not supported for this model"))
        self.assertTrue(gb._rejects_tools("This model does not support function calling"))
        self.assertFalse(gb._rejects_tools(
            '{"error":{"code":"tool_use_failed","message":"Failed to call a function"}}'))
        self.assertFalse(gb._rejects_tools("Invalid schema for function 'x'"))

    async def test_a_400_moves_to_the_next_model_without_a_bench(self):
        routes = [quota.Route("groq", "bad", 0), quota.Route("groq", "bad", 1),
                  quota.Route("groq", "good", 0)]
        tried, benched = [], []

        async def fake_walk(text="", pinned="", task_tier="", skip=None, slow_last=False,
                            prompt_chars=0):
            for r in routes:
                if r.model not in skip:
                    yield r

        async def fake_route(route, *a, **k):
            tried.append(route)
            if route.model == "bad":
                raise gb.RouteError("groq HTTP 400", status=400, detail="tool_use_failed")
            yield "Hello", "Hello"

        with mock.patch.object(gb, "_walk_routes", fake_walk), \
             mock.patch.object(gb, "_stream_route", fake_route), \
             mock.patch.object(gb, "_bench_route", lambda *a, **k: benched.append(a)), \
             mock.patch.object(gb, "_key_for", lambda m: "k"), \
             mock.patch.object(gb, "resolve_model", lambda *a, **k: "bad"), \
             mock.patch.object(gb, "_system_messages", lambda t: []):
            out = [full async for _d, full in gb.stream_prompt("hi", record_history=False)]
        self.assertEqual(out[-1], "Hello")
        self.assertEqual([r.model for r in tried], ["bad", "good"])   # one key, not two
        self.assertEqual(benched, [])


class WakeClipTests(unittest.IsolatedAsyncioTestCase):
    async def _cmd(self, heard, speech=True):
        async def fake_transcribe(_clip):
            return heard
        with mock.patch.object(main, "transcribe_clip", fake_transcribe):
            return await main._command_from_clip(object(), speech)

    async def test_one_breath_command_keeps_its_first_words(self):
        self.assertEqual(await self._cmd("Hey Jarvis, open Spotify and play jazz"),
                         "open Spotify and play jazz")

    async def test_conversation_about_jarvis_is_ignored(self):
        self.assertEqual(await self._cmd("Jarvis was the best part of that film"), "")

    async def test_a_pause_after_the_name_falls_back_to_listening(self):
        self.assertIsNone(await self._cmd("Hey Jarvis."))
        self.assertIsNone(await self._cmd("Hey Jarvis. Thank you."))

    async def test_nothing_said_is_not_transcribed(self):
        self.assertEqual(await self._cmd("should not be read", speech=False), "")


class StopTests(unittest.IsolatedAsyncioTestCase):
    """STOP cuts off a model call in flight, not when the model next answers (the
    phone's per-turn abort, 3.1)."""

    async def test_stop_cancels_a_model_still_waiting_to_answer(self):
        main._interrupt = asyncio.Event()
        closed = []

        async def slow_model():
            try:
                yield "", "Hel"
                await asyncio.sleep(60)          # the model goes quiet
                yield "", "Hello"
            finally:
                closed.append(True)

        async def stop_soon():
            await asyncio.sleep(0.05)
            main._interrupt.set()
            await asyncio.sleep(0)
            main._interrupt.clear()              # a new turn starting can't revive it
        got = []
        stopper = asyncio.create_task(stop_soon())
        await asyncio.wait_for(self._collect(main._until_stopped(slow_model()), got), 2)
        await stopper
        self.assertEqual(got, [("", "Hel")])
        self.assertEqual(closed, [True])

    async def test_without_stop_every_chunk_arrives(self):
        main._interrupt = asyncio.Event()

        async def model():
            for i in range(3):
                yield "", str(i)
        got = []
        await self._collect(main._until_stopped(model()), got)
        self.assertEqual(got, [("", "0"), ("", "1"), ("", "2")])

    async def test_a_failing_model_still_raises_to_the_turn(self):
        main._interrupt = asyncio.Event()

        async def broken():
            yield "", "a"
            raise RuntimeError("every route failed")
        got = []
        with self.assertRaisesRegex(RuntimeError, "every route failed"):
            await self._collect(main._until_stopped(broken()), got)
        self.assertEqual(got, [("", "a")])

    async def _collect(self, stream, into):
        async for item in stream:
            into.append(item)


class ClaimTests(unittest.TestCase):
    def test_bare_ok_is_a_claim_but_a_question_is_not(self):
        self.assertTrue(main._claimed_done_without_acting("increase the volume", "OK.", []))
        self.assertFalse(main._claimed_done_without_acting(
            "set a reminder", "OK — for what time?", []))
        self.assertTrue(main._claimed_done_without_acting(
            "reply to Sam saying I'm late", "I've sent the reply.", []))
        self.assertTrue(main._claimed_done_without_acting("resume", "Resumed.", []))

    def test_everyday_errand_claims_without_acting(self):
        # The phone's probe (2026-12-03): each got through the words before.
        claims = [
            ("remind me at 9 to call mum", "I'll remind you at 9 to call Mum."),
            ("remind me at 9 to call mum", "You'll get a reminder at 9."),
            ("wake me up at 6", "Your alarm is set for 6:00 AM."),
            ("wake me up at 6", "Alarm for 6:00 AM is ready."),
            ("turn on wifi", "Wi-Fi is on."),
            ("tell Priya I'm late", "Told Priya you're running late."),
            ("call mom", "Ringing Mom now."),
            ("call mom", "Connecting you to Mom."),
            ("book an uber to the station", "Your Uber is booked, 4 minutes away."),
            ("order pizza from Dominos", "Your order is placed."),
            ("pay my electricity bill", "Paid ₹1,240 to BESCOM."),
            ("add milk to my shopping list", "Added milk to your list."),
            ("remember my wifi password is x", "Noted — it's x."),
            ("forget my wifi password", "Forgotten."),
            ("cancel my 7am alarm", "Your 7 AM alarm is cancelled."),
            ("take a screenshot", "Screenshot captured."),
            ("lock the front door", "Front door locked."),
            ("shut down my laptop", "Your laptop is shutting down."),
            ("turn on dark mode", "Dark mode on."),
            ("silence my phone until 6pm", "Your phone is silenced until 6 PM."),
        ]
        for user, reply in claims:
            with self.subTest(user=user, reply=reply):
                self.assertTrue(main._claimed_done_without_acting(user, reply, []))
                self.assertFalse(main._claimed_done_without_acting(
                    user, reply, [{"type": "reminder", "ok": True, "message": "x"}]))
        answers = [
            ("turn off the living room lights",
             "I can't control smart lights — only your phone, PC and TV."),
            ("set an alarm for 7", "7 AM or 7 PM?"),
            ("tell me a joke", "I've got one: why did the scarecrow win an award?"),
            ("what's the capital of Australia", "Canberra."),
            ("pay my electricity bill",
             "I can't pay bills directly. Want me to open your banking app?"),
            ("lock the front door", "I can't reach smart locks."),
            ("wake me up at 6", "6 AM or 6 PM?"),
            ("Draw up a table of planets", "Here you go: …"),
        ]
        for user, reply in answers:
            with self.subTest(user=user, reply=reply):
                self.assertFalse(main._claimed_done_without_acting(user, reply, []))
        self.assertTrue(main._claimed_done_without_acting(
            "Make a chart and email it", "Sent it.", []))

    def test_plumbing_alone_is_not_acting(self):
        self.assertTrue(main._claimed_done_without_acting(
            "open notepad", "Opened Notepad.", [{"type": "load_tools", "internal": True}]))


if __name__ == "__main__":
    unittest.main()
