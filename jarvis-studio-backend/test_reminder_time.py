"""Reading a reminder's "when": the phone's cases (core/src/language/reminder_time.rs),
which found "tomorrow at 9" ringing today and "half past 7" ringing at 7."""

import datetime as dt
import unittest

import reminders

w = reminders._when_words


def rel(seconds):
    return ("relative", seconds)


def clock(h, m, day=None):
    return ("clock", h, m, day)


AHEAD1 = ("ahead", 1)
FRIDAY, SUNDAY = ("weekday", 4), ("weekday", 6)


class WhenWordsTests(unittest.TestCase):
    def check(self, cases):
        for said, want in cases:
            with self.subTest(said=said):
                self.assertEqual(w(said), want)

    def test_relative_times(self):
        self.check([("in 10 minutes", rel(600)), ("in 1 hour 30 minutes", rel(5400)),
                    ("5 min", rel(300)), ("in 2 hrs 5 secs", rel(7205))])

    def test_spoken_and_fractional_durations(self):
        self.check([("in 1.5 hours", rel(5400)), ("in half an hour", rel(1800)),
                    ("in an hour", rel(3600)), ("in a minute", rel(60)),
                    ("in an hour and a half", rel(5400)),
                    ("in 2 and a half hours", rel(9000)),
                    ("in a quarter of an hour", rel(900)), ("in ten minutes", rel(600)),
                    ("in forty five minutes", rel(2700)), ("in 0.1 hours", rel(360))])

    def test_clock_times(self):
        self.check([("at 3pm", clock(15, 0)), ("at 9am", clock(9, 0)),
                    ("12:15 am", clock(0, 15)), ("15:30", clock(15, 30)),
                    ("at 8", clock(8, 0))])

    def test_other_ways_of_saying_a_time(self):
        self.check([("at 7.30pm", clock(19, 30)), ("at 7 p.m.", clock(19, 0)),
                    ("6.45 a.m.", clock(6, 45)), ("at 7.30", clock(7, 30)),
                    ("8 o'clock", clock(8, 0)), ("at noon", clock(12, 0)),
                    ("12 noon", clock(12, 0)), ("at midnight", clock(0, 0))])

    def test_an_hour_said_for_the_evening_is_in_the_evening(self):
        self.check([("tonight at 8", clock(20, 0)), ("at 6 this evening", clock(18, 0)),
                    ("at 3 in the afternoon", clock(15, 0)),
                    ("at 10 at night", clock(22, 0)),
                    ("tonight at 11:30pm", clock(23, 30)),
                    ("tonight at 21:00", clock(21, 0)),
                    ("at 8 in the morning", clock(8, 0))])

    def test_keeps_the_day_a_time_is_for(self):
        self.check([
            ("tomorrow at 9am", clock(9, 0, AHEAD1)),
            ("at 7:30 tomorrow", clock(7, 30, AHEAD1)),
            ("tomorrow evening at 7", clock(19, 0, AHEAD1)),
            ("the day after tomorrow at 10am", clock(10, 0, ("ahead", 2))),
            ("in 3 days at 9am", clock(9, 0, ("ahead", 3))),
            ("in a week at 9am", clock(9, 0, ("ahead", 7))),
            ("on Friday at 5pm", clock(17, 0, FRIDAY)),
            ("next sunday 10:00", clock(10, 0, SUNDAY)),
            ("25 December at 9am", clock(9, 0, ("date", 12, 25, None))),
            ("on the 3rd of march at 8:15", clock(8, 15, ("date", 3, 3, None))),
            ("dec 25th, 9am", clock(9, 0, ("date", 12, 25, None))),
            ("2026-12-04T09:00:00", clock(9, 0, ("date", 12, 4, 2026))),
            ("2026-12-04 18:30", clock(18, 30, ("date", 12, 4, 2026))),
        ])

    def test_a_day_it_cannot_place_or_with_no_time_reads_as_nothing(self):
        self.check([(said, None) for said in (
            "next week at 9am", "this weekend at 10am", "15/01 at 9am",
            "on the 5th at 9am", "in 2 months at 9am", "tomorrow", "on friday",
            "in 2 days")])

    def test_spoken_numbers_with_tens(self):
        self.check([("in twenty five minutes", rel(1500)),
                    ("in twenty-five minutes", rel(1500)),
                    ("in fifty nine seconds", rel(59)), ("in twenty one hours", rel(75600)),
                    ("in three quarters of an hour", rel(2700)),
                    ("at seven pm", clock(19, 0)), ("at seven thirty pm", clock(19, 30)),
                    ("at one thirty", clock(1, 30))])

    def test_minutes_past_and_to_the_hour(self):
        self.check([
            ("half past 7 pm", clock(19, 30)), ("at quarter past seven", clock(7, 15)),
            ("quarter to 8 pm", clock(19, 45)), ("at twenty past 6pm", clock(18, 20)),
            ("at 5 to 6 pm", clock(17, 55)), ("at ten past six", clock(6, 10)),
            ("10 minutes before 5pm", clock(16, 50)), ("2 hours before 5pm", clock(15, 0)),
            ("30 minutes after 6pm", clock(18, 30)), ("quarter to 1", clock(12, 45)),
            ("quarter to 1 am", clock(0, 45)),
            ("on friday at half past six in the evening", clock(18, 30, FRIDAY)),
            ("tomorrow at quarter past nine", clock(9, 15, AHEAD1)),
            ("in 5 to 10 minutes", rel(600)),
        ])

    def test_a_spoken_day_of_the_month(self):
        self.check([
            ("on the twenty-first of march at 9am", clock(9, 0, ("date", 3, 21, None))),
            ("march first at 9am", clock(9, 0, ("date", 3, 1, None))),
            ("on the second of january at 10am", clock(10, 0, ("date", 1, 2, None))),
            ("on the thirtieth of june at 8pm", clock(20, 0, ("date", 6, 30, None))),
            ("on the fifth at 9", None), ("in a second", rel(1)),
        ])

    def test_edges(self):
        self.check([("remind me in 5 minutes about the 6pm meeting", rel(300)),
                    ("at 25:00", None), ("at 25:00 or 5 min", rel(300)),
                    ("", None), ("   ", None), ("whenever", None)])


class ParseWhenTests(unittest.TestCase):
    # Thursday 3 December 2026, 08:00.
    NOW = dt.datetime(2026, 12, 3, 8, 0)

    def at(self, said):
        epoch, _ = reminders._parse_when(said, self.NOW)
        return dt.datetime.fromtimestamp(epoch) if epoch else None

    def test_rings_on_the_day_the_words_name(self):
        self.assertEqual(self.at("tomorrow at 9am"), dt.datetime(2026, 12, 4, 9, 0))
        self.assertEqual(self.at("at 9am"), dt.datetime(2026, 12, 3, 9, 0))
        self.assertEqual(self.at("at 7am"), dt.datetime(2026, 12, 4, 7, 0))
        self.assertEqual(self.at("on Friday at 5pm"), dt.datetime(2026, 12, 4, 17, 0))
        # Today's weekday: today while the time is ahead, else next week.
        self.assertEqual(self.at("on thursday at 9am"), dt.datetime(2026, 12, 3, 9, 0))
        self.assertEqual(self.at("on thursday at 7am"), dt.datetime(2026, 12, 10, 7, 0))
        self.assertEqual(self.at("tonight at 8"), dt.datetime(2026, 12, 3, 20, 0))
        self.assertEqual(self.at("2026-12-04T09:00:00"), dt.datetime(2026, 12, 4, 9, 0))
        # A date gone this year is next year's; one with a year is simply gone.
        self.assertEqual(self.at("1 December at 9am"), dt.datetime(2027, 12, 1, 9, 0))
        self.assertIsNone(self.at("2026-12-01 09:00"))
        self.assertEqual(self.at("29 February at 9am"), dt.datetime(2028, 2, 29, 9, 0))
        self.assertIsNone(self.at("30 February at 9am"))

    def test_says_which_day(self):
        now = self.NOW
        self.assertEqual(reminders._when_text(dt.datetime(2026, 12, 3, 9).timestamp(), now),
                         "at 09:00")
        self.assertEqual(reminders._when_text(dt.datetime(2026, 12, 4, 9).timestamp(), now),
                         "tomorrow at 09:00")
        self.assertEqual(reminders._when_text(dt.datetime(2026, 12, 11, 17).timestamp(), now),
                         "on Friday 11 December at 17:00")


if __name__ == "__main__":
    unittest.main()
