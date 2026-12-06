"""One-shot reminders & timers — "remind me in 10 minutes to…", "set a timer for
5 minutes".

Unlike :mod:`routines` (recurring, day-based), a reminder fires exactly **once**
at an absolute moment. Ordinary reminders are deleted after firing; Hands-free
timers retain a bounded completion receipt for their activity view. Persisted
via :mod:`memory_store` to
``<storage-root>/memory/reminders.json`` so a restart doesn't lose them.

``due()`` returns the reminders whose moment has arrived and removes them, so the
telemetry tick can poll it freely. Best-effort; never raises into the caller.
"""

from __future__ import annotations

import datetime as _dt
import re
import threading
import time

import memory_store

_FILE = "reminders.json"

# due() is polled from the telemetry loop (event-loop thread) while add/remove run
# on executor threads from action dispatch. Without serialising the read→modify→
# write, two callers can both load the same list and the later _save resurrects a
# fired reminder (double-fire) or drops a just-added one. This lock makes each
# read-modify-write atomic.
_lock = threading.Lock()


def _all() -> list:
    data = memory_store.read_json(_FILE, [])
    return data if isinstance(data, list) else []


def _save(items: list) -> bool:
    return memory_store.write_json(_FILE, items)


# ── Reading a "when" ─────────────────────────────────────────────────────────
# Ported from the phone (core/src/language/reminder_time.rs, 2026-12-03). The old
# reader took a time of day only and rang at its next occurrence: "tomorrow at 9am"
# said at 8 rang today at 9, "on Friday at 5pm" today, "tonight at 8" at 08:00, "in
# 1.5 hours" after 5 hours, "half past 7 pm" at 19:00, "twenty five minutes" after 5.

_MONTH = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
          r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_UNITS = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
          "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen",
          "eighteen", "nineteen")
_TENS = ("twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
_ORDINALS = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth",
             "ninth", "tenth", "eleventh", "twelfth", "thirteenth", "fourteenth",
             "fifteenth", "sixteenth", "seventeenth", "eighteenth", "nineteenth")
_ORDINAL_WORD = (rf"(?:({'|'.join(_TENS)})[- ])?"
                 rf"({'|'.join(_ORDINALS)}|twentieth|thirtieth)")


def _ordinal(ten, unit) -> str:
    n = 10 * (_TENS.index(ten) + 2) if ten else 0
    n += {"twentieth": 20, "thirtieth": 30}.get(unit) or _ORDINALS.index(unit) + 1
    return f"{n}th"


def _spoken_numbers(s: str) -> str:
    """Spoken numbers as digits ("twenty-five" -> "25"), and a spoken day of the month
    next to its month ("the twenty-first of March", "March first") -> "21st"."""
    s = re.sub(rf"\b{_ORDINAL_WORD}( (?:of )?{_MONTH})\b",
               lambda m: _ordinal(m[1], m[2]) + m[3], s)
    s = re.sub(rf"\b{_MONTH} (the )?{_ORDINAL_WORD}\b",
               lambda m: f"{m[1]} {m[2] or ''}{_ordinal(m[3], m[4])}", s)
    s = re.sub(rf"\b({'|'.join(_TENS)})(?:[- ]({'|'.join(_UNITS[:9])}))?\b",
               lambda m: str(10 * (_TENS.index(m[1]) + 2)
                             + (_UNITS.index(m[2]) + 1 if m[2] else 0)), s)
    return re.sub(rf"\b({'|'.join(_UNITS)})\b", lambda m: str(_UNITS.index(m[1]) + 1), s)


_PAST_TO = re.compile(
    r"\b(half|quarter|\d{1,2})( (?:minutes?|mins?|hours?|hrs?))? (past|after|to|till|before)"
    r" (\d{1,2})(?:\s*(am|pm))?\b( (?:hours?|hrs?|minutes?|mins?|seconds?|secs?|days?|weeks?)\b)?")


def _past_and_to(s: str) -> str:
    """"half past 7 pm" -> "7:30 pm", "quarter to 8" -> "7:45", "10 minutes before
    5pm" -> "4:50 pm". A count of something else ("5 to 10 minutes") is left alone."""
    def one(m):
        if m[6]:
            return m[0]
        hours = bool(m[2]) and m[2].strip().startswith("h")
        offset = {"half": 30, "quarter": 15}.get(m[1]) or int(m[1]) * (60 if hours else 1)
        hour, meridiem = int(m[4]), m[5]
        if not offset or offset >= 24 * 60 or (not hours and offset >= 60) or hour > 23:
            return m[0]
        if meridiem and not 1 <= hour <= 12:
            return m[0]
        hour24 = hour + 12 if meridiem == "pm" and hour < 12 else \
            0 if meridiem == "am" and hour == 12 else hour
        at = (hour24 * 60 + (offset if m[3] in ("past", "after") else -offset)) % (24 * 60)
        if meridiem:
            h, mm = divmod(at, 60)
            return f"{h % 12 or 12}:{mm:02d} {'pm' if h >= 12 else 'am'}"
        if 1 <= hour <= 12 and at < 60:          # "quarter to 1" is 12:45, not 00:45
            at += 12 * 60
        return f"{at // 60}:{at % 60:02d}"
    return _PAST_TO.sub(one, s)


_NORMALISE = (
    (r"\b([ap])\.\s?m\b\.?", r"\g<1>m"),
    (r"(\d{4}-\d{1,2}-\d{1,2})t(\d)", r"\1 \2"),
    (r"\b(?:an|1) hour and a half\b|\b1 and a half hours?\b", "90 minutes"),
    (r"\b(\d+) and a half (hours?|minutes?)\b", r"\1.5 \2"),
    (r"\b(?:a )?half (?:an )?hour\b", "30 minutes"),
    (r"\b3 quarters (?:of )?(?:an )?hour\b", "45 minutes"),
    (r"\b(?:a )?quarter (?:of )?(?:an )?hour\b", "15 minutes"),
    (r"\b(?:an|a) (hours?|minutes?|seconds?|days?|weeks?)\b", r"1 \1"),
    (r"\b(\d{1,2}) ([0-5]\d)\s*(am|pm)\b", r"\1:\2 \3"),
    (r"\bat (\d{1,2}) ([0-5]\d)\b", r"at \1:\2"),
    (r"\s+", " "),
)


def _normalise(s: str) -> str:
    s = _spoken_numbers(s)
    for pattern, repl in _NORMALISE:
        s = re.sub(pattern, repl, s)
    return _past_and_to(s)


def _relative_seconds(s: str) -> int:
    """Total seconds from every '<n> <unit>' pair in the string (0 = none); n may be
    a decimal ("1.5 hours")."""
    total = 0.0
    for num, unit in re.findall(
            r"(\d+(?:\.\d+)?)\s*(hour|hours|hr|hrs|h|minute|minutes|min|mins|m|second|"
            r"seconds|sec|secs|s)\b", s):
        n = float(num)
        if unit.startswith(("hour", "hr", "h")):
            total += n * 3600
        elif unit.startswith(("min", "m")):
            total += n * 60
        else:
            total += n
    return round(total)


def _clock_time(s: str):
    """The first clock time in `s`, unchecked: (hour, minute, said am/pm itself)."""
    m = re.search(r"\b(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)\b", s)
    if m:
        h, mi = int(m[1]), int(m[2] or 0)
        if m[3] == "pm" and h < 12:
            h += 12
        elif m[3] == "am" and h == 12:
            h = 0
        return h, mi, True
    # "7.30" is a time only after "at": bare, "1.25" may be a number of hours.
    m = re.search(r"\b(?:at\s+)?(\d{1,2}):(\d{2})\b|\bat\s+(\d{1,2})\.(\d{2})\b", s)
    if m:
        return int(m[1] or m[3]), int(m[2] or m[4]), False
    m = re.search(r"\bat\s+(\d{1,2})\b|\b(\d{1,2})\s*o['’ ]?clock\b", s)
    if m:
        return int(m[1] or m[2]), 0, False
    if re.search(r"\b(?:noon|midday)\b", s):
        return 12, 0, True
    if re.search(r"\bmidnight\b", s):
        return 0, 0, True
    return None


_UNCLEAR = object()     # a day the words name but this can't place: better unread than wrong


def _day_of(s: str):
    """The day the words put the time on: None (unsaid), _UNCLEAR, ("ahead", days),
    ("weekday", Monday=0), or ("date", month, day, year or None)."""
    m = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", s)
    if m:
        year, month, day = int(m[1]), int(m[2]), int(m[3])
        return ("date", month, day, year) if 1 <= month <= 12 and day >= 1 else _UNCLEAR
    if re.search(r"\bday after tomorrow\b", s):
        return ("ahead", 2)
    if re.search(r"\b(?:tomorrow|tmrw|tmr|tomorow|tommorow|tommorrow)\b", s):
        return ("ahead", 1)
    m = re.search(r"\bin (\d{1,3}) (days?|weeks?)\b", s)
    if m:
        n = int(m[1]) * (7 if m[2].startswith("w") else 1)
        return ("ahead", n) if n else _UNCLEAR
    for i, name in enumerate(_WEEKDAYS):
        if re.search(rf"\b{name}\b", s):
            return ("weekday", i)
    ordinal = r"(\d{1,2})(?:st|nd|rd|th)?"
    m = re.search(rf"\b{ordinal} (?:of )?{_MONTH}\b", s)
    day_s, month_s = (m[1], m[2]) if m else (None, None)
    if not m:
        m = re.search(rf"\b{_MONTH} (?:the )?{ordinal}\b", s)
        day_s, month_s = (m[2], m[1]) if m else (None, None)
    if m:
        starts = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
                  "nov", "dec")
        month = next(i + 1 for i, p in enumerate(starts) if month_s.startswith(p))
        day = int(day_s)
        return ("date", month, day, None) if 1 <= day <= 31 else _UNCLEAR
    if re.search(r"\bnext (?:week|month|year)\b|\bweekend\b|\bin (?:\d+ )?(?:months?|years?)\b"
                 r"|\b\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?\b|\b\d{1,2}(?:st|nd|rd|th)\b", s) \
            or re.search(rf"\bthe (?:(?:twenty|thirty)[- ])?(?:{'|'.join(_ORDINALS)}"
                         r"|twentieth|thirtieth)\b", s):
        return _UNCLEAR
    return None


def _when_words(when) -> "tuple | None":
    """What a "when" says: ("relative", seconds), ("clock", hour, minute, day), or None
    when it names no time. Same three tiers as ever: an explicit "in N …" first (so a
    stray clock token can't hijack it), then a clock time, then a bare duration."""
    s = _normalise(str(when or "").strip().lower()).strip()
    if not s:
        return None
    if re.search(r"\bin\s+\d", s):
        seconds = _relative_seconds(s)
        if seconds > 0:
            return ("relative", seconds)
    day = _day_of(s)
    if day is _UNCLEAR:
        return None
    clock = _clock_time(s)
    if clock and clock[0] <= 23 and clock[1] <= 59:
        h, mi, said_meridiem = clock
        # "tonight at 8" is 20:00, not 08:00.
        if not said_meridiem and 1 <= h <= 11 and \
                re.search(r"\b(?:tonight|evening|afternoon|night)\b", s):
            h += 12
        return ("clock", h, mi, day)
    if day:              # a day with no time of day on it says nothing about when
        return None
    seconds = _relative_seconds(s)
    return ("relative", seconds) if seconds > 0 else None


def _on_day(day, h: int, mi: int, now: _dt.datetime) -> "_dt.datetime | None":
    """h:mi on the day the words named; None for a date that doesn't exist or a
    dated year already gone."""
    if day[0] == "ahead":
        return now.replace(hour=h, minute=mi, second=0, microsecond=0) + \
            _dt.timedelta(days=day[1])
    if day[0] == "weekday":
        t = now.replace(hour=h, minute=mi, second=0, microsecond=0) + \
            _dt.timedelta(days=(day[1] - now.weekday()) % 7)
        return t if t > now else t + _dt.timedelta(days=7)
    _, month, dom, year = day
    # A date without a year that has passed this year is next year's ("25 December"
    # said on the 26th); 29 February skips to a leap year at most four years on.
    for y in ([year] if year else range(now.year, now.year + 5)):
        try:
            t = _dt.datetime(y, month, dom, h, mi)
        except ValueError:
            continue
        if t > now:
            return t
    return None


def _parse_when(when, now: "_dt.datetime | None" = None) -> "tuple[float, str]":
    """Parse a time expression → (epoch_seconds, human_label). epoch 0 = invalid."""
    words = _when_words(when)
    if not words:
        return 0.0, ""
    now = now or _dt.datetime.now()
    if words[0] == "relative":
        return (now + _dt.timedelta(seconds=words[1])).timestamp(), _fmt_duration(words[1])
    _, h, mi, day = words
    if day:
        target = _on_day(day, h, mi, now)
        if not target:
            return 0.0, ""
    else:
        target = now.replace(hour=h, minute=mi, second=0, microsecond=0)
        if target <= now:                           # already passed → tomorrow
            target += _dt.timedelta(days=1)
    return target.timestamp(), target.strftime("%H:%M")


def _when_text(epoch: float, now: "_dt.datetime | None" = None) -> str:
    """"at 09:00", "tomorrow at 09:00", "on Friday 12 December at 17:00"."""
    at = _dt.datetime.fromtimestamp(epoch)
    today = (now or _dt.datetime.now()).date()
    if at.date() == today:
        return f"at {at:%H:%M}"
    if at.date() == today + _dt.timedelta(days=1):
        return f"tomorrow at {at:%H:%M}"
    return f"on {at:%A} {at.day} {at:%B} at {at:%H:%M}"


def _fmt_duration(secs: int) -> str:
    h, rem = divmod(secs, 3600)
    mi, s = divmod(rem, 60)
    bits = []
    if h:
        bits.append(f"{h} hour{'s' if h != 1 else ''}")
    if mi:
        bits.append(f"{mi} minute{'s' if mi != 1 else ''}")
    if s and not h:
        bits.append(f"{s} second{'s' if s != 1 else ''}")
    return " ".join(bits) or "a moment"


def add_reminder(when, text="", is_timer=False) -> "tuple[bool, str]":
    epoch, label = _parse_when(when)
    if not epoch:
        return False, ("I need a time, sir — like “in 10 minutes”, “at 3pm” or "
                       "“tomorrow at 9”.")
    text = (text or "").strip()
    with _lock:
        items = _all()
        items.append({"id": f"rem{int(time.time() * 1000)}", "at": epoch,
                      "text": text, "timer": bool(is_timer)})
        if not _save(items):
            return False, "I couldn't save that, sir — the write failed."
    if is_timer and not text:
        return True, f"Timer set, sir — I'll let you know in {label}."
    what = f" to {text}" if text else ""
    return True, f"I'll remind you{what} {_when_text(epoch)}, sir."


def due(now_epoch: "float | None" = None) -> list:
    """Reminders whose time has come. Removes them (they fire once)."""
    nowt = now_epoch if now_epoch is not None else time.time()
    with _lock:
        items = _all()
        fired = [r for r in items if (r.get("at") or 0) <= nowt
                 and r.get("state") != "finished"]
        if fired:
            # Hands-free keeps a bounded receipt so reloading its activity can
            # distinguish completion from cancellation without re-firing it.
            kept = [r for r in items if r not in fired]
            kept += [{**r, "state": "finished"} for r in fired if r.get("source") == "hands-free"]
            _save(kept)
    return fired


def spoken_for(reminder: dict) -> str:
    if reminder.get("source") == "hands-free":
        duration = _fmt_duration(reminder.get("seconds", 0))
        return f"{duration} timer finished for {reminder.get('label') or 'your activity'}."
    text = (reminder.get("text") or "").strip()
    if reminder.get("timer") and not text:
        return "Your timer's up, sir."
    if text:
        return f"Reminder, sir: {text}."
    return "Here's your reminder, sir."


def list_text() -> str:
    items = sorted((r for r in _all() if r.get("state") != "finished"), key=lambda r: r.get("at", 0))
    if not items:
        return "You have no reminders set, sir."
    lines = []
    for r in items:
        what = r.get("text") or ("timer" if r.get("timer") else "reminder")
        lines.append(f"- {_when_text(r.get('at', 0))}: {what}")
    return "Your reminders, sir:\n" + "\n".join(lines)


def clear() -> "tuple[bool, str]":
    if not _save([]):
        return False, "I couldn't clear the reminders, sir — the write failed."
    return True, "All reminders cleared, sir."


def remove(query) -> "tuple[bool, str]":
    q = str(query or "").strip().lower()
    if not q:
        return False, "Which reminder, sir?"
    with _lock:
        items = _all()
        kept = [r for r in items if q not in (r.get("text") or "").lower()
                and q != (r.get("id") or "")]
        n = len(items) - len(kept)
        if not n:
            return False, "I couldn't find a reminder matching that, sir."
        if not _save(kept):
            return False, "I couldn't save that, sir — the write failed."
    return True, f"Removed {n} reminder{'s' if n != 1 else ''}, sir."
