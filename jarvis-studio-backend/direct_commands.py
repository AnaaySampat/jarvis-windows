"""Complete one-step commands, run without asking a model. Ported from the phone
(core/src/language/direct_commands*.rs, 3.1) and cut to what a PC does: the time,
the date, a volume level or step, a timer, locking the screen, opening a well-known
app.

A request is read as words, not matched against whole sentences: each kind of
command has its own words, and a request is that command when every word is one of
them, its value, or filler. Any other word leaves it to the model, so a loose match
can't run the wrong thing ("turn on the torch when I get home", "what time is it in
Tokyo" both go to the model).

Two to six such commands joined by "and", "then", a comma… run in order, still
without a model, when every part is one ("open Spotify and set volume to 40").

Phrasings learned from the model fill the gaps: when the model answers a request it
didn't know with one of these commands, twice the same way, those words run directly
from then on ("kill the sound" → volume 0). It only ever repeats what the model chose.

Each command is a tool call (name, args) like the model's, so it runs through the
same live_tools.to_spec → actions.run_specs path as any other.
"""

from __future__ import annotations

import re
import time

import memory_store

MAX_CHAIN = 6
_MAX_TIMER_SECONDS = 2_147_483_647

# ── Words ─────────────────────────────────────────────────────────────────────

# Words that never change what a command does.
_FILLER = {"please", "pls", "plz", "kindly", "now", "just", "quickly", "quick", "jarvis",
           "hey", "hi", "ok", "okay", "thanks", "thank", "you", "can", "could", "would",
           "will", "sir", "the", "a", "an", "my", "me", "for", "to", "up", "again"}
# Runs of words that never change what a command does.
_FILLER_PHRASES = [p.split() for p in (
    "go ahead and", "go ahead", "right now", "real quick", "i want", "i need", "i'd like",
    "i would like", "on my pc", "on the pc", "on my computer", "on the computer",
    "on my laptop", "on the laptop", "on this pc", "on this computer")]

_UNITS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
          "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen",
          "seventeen", "eighteen", "nineteen")
_TENS = ("twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")


class Said:
    """A request as words: ``texts`` lowercase with number words as digits, ``said``
    each word as spoken (an app's name), whether it ended on "?" and was asked politely."""

    def __init__(self, texts, said, question, polite):
        self.texts, self.said, self.question, self.polite = texts, said, question, polite

    def asks(self) -> bool:
        """A question rather than a request: "is it loud?", not "can you lock it?"."""
        return self.question and not self.polite

    def only_filler(self) -> bool:
        i = 0
        while i < len(self.texts):
            n = filler_at(self.texts, i)
            if not n:
                return False
            i += n
        return True


def filler_at(words, i: int) -> int:
    """How many words of filler start at ``i`` (0 for none)."""
    phrase = max((len(p) for p in _FILLER_PHRASES if words[i:i + len(p)] == p), default=0)
    return phrase or (1 if i < len(words) and words[i] in _FILLER else 0)


def _numbers(raw):
    """Number words as digits: "five" → "5", "twenty five" → "25", "a hundred" → "100"."""
    texts, said, i = [], [], 0
    while i < len(raw):
        lower = raw[i].lower()
        nxt = raw[i + 1].lower() if i + 1 < len(raw) else ""
        used = 1
        if lower in _TENS:
            text = (_TENS.index(lower) + 2) * 10
            if nxt in _UNITS and 1 <= _UNITS.index(nxt) <= 9:
                text, used = text + _UNITS.index(nxt), 2
            text = str(text)
        elif lower in _UNITS:
            text = str(_UNITS.index(lower))
        elif lower == "hundred":
            if texts and texts[-1] in ("1", "a"):
                texts.pop()
                said.pop()
            text = "100"
        else:
            text = lower
        texts.append(text)
        said.append(" ".join(raw[i:i + used]))
        i += used
    return texts, said


def said_of(text: str) -> "Said | None":
    """``text`` as words, or None for a negative number, which no command takes."""
    text = (text or "").strip().replace("’", "'").replace("‘", "'")
    if re.search(r"(?:^|\s)-\s?\d", text):
        return None
    question = bool(re.search(r"\?[\s.!?]*$", text))
    text = re.sub(r"(\d)([^\W\d_])", r"\1 \2", text)          # "7am" → "7 am"
    text = re.sub(r"\b([ap])\.\s?m\b\.?", r" \1m ", text, flags=re.I)
    text = re.sub(r"\bo'\s?clock\b|\bo clock\b", " oclock ", text, flags=re.I)
    text = text.replace("%", " percent ")
    text = re.sub(r"[,;!?\"()\-–—]", " ", text)
    raw = [w.strip(".:'") for w in text.split()]
    texts, said = _numbers([w for w in raw if w])
    polite = any(a in ("can", "could", "would", "will") and b == "you"
                 for a, b in zip(texts, texts[1:]))
    return Said(texts, said, question, polite)


def scan(words, skip, lexicon):
    """Read ``words`` (``skip``: those a value already took) as one command: every
    word one of ``lexicon``'s (the longest run wins) or filler. The entries found as
    (start, length, tag), or None when some word is neither."""
    def free(start, n):
        return not any(skip[j] for j in range(start, min(start + n, len(skip))))
    found, i = [], 0
    while i < len(words):
        if i < len(skip) and skip[i]:
            i += 1
            continue
        entry = max(((len(p.split()), tag) for p, tag in lexicon
                     if words[i:i + len(p.split())] == p.split() and free(i, len(p.split()))),
                    key=lambda e: e[0], default=None)
        filler = filler_at(words, i)
        filler = filler if filler and free(i, filler) else 0
        if entry and (not filler or filler <= entry[0]):
            found.append((i, entry[0], entry[1]))
            i += entry[0]
        elif filler:
            i += filler
        else:
            return None
    return found


def _one(items):
    """The one value in ``items`` (all equal), or None."""
    items = list(items)
    return items[0] if items and all(x == items[0] for x in items) else None


def _number(w: str) -> "float | None":
    return float(w) if re.fullmatch(r"\d{1,7}(?:\.\d{1,3})?", w) else None


def _has_digits(w: str) -> bool:
    return bool(w) and w[0].isdigit()


# ── Intents ───────────────────────────────────────────────────────────────────

def _lock(w):
    """"Lock my PC", "lock the screen": "lock" first ("screen lock" is a setting)."""
    found = scan(w, [], [("lock", "lock"), ("pc", "obj"), ("computer", "obj"),
                         ("laptop", "obj"), ("screen", "obj"), ("workstation", "obj")])
    if found and found[0][2] == "lock" and sum(t == "lock" for *_, t in found) == 1 \
            and any(t == "obj" for *_, t in found):
        return ("system_control", {"command": "lock"})
    return None


def _volume_step(w):
    """One step: "turn the volume up", "louder". "Turn it up" says nothing about what."""
    lex = [("up", "up"), ("increase", "up"), ("raise", "up"), ("higher", "up"),
           ("boost", "up"), ("down", "down"), ("decrease", "down"), ("lower", "down"),
           ("reduce", "down"), ("louder", "louder"), ("quieter", "softer"),
           ("softer", "softer"), ("volume", "volume"), ("sound", "volume"), ("it", "it"),
           ("turn", "glue"), ("make", "glue"), ("bit", "glue"), ("little", "glue"),
           ("notch", "glue"), ("slightly", "glue")]
    found = scan(w, [], lex)
    if found is None:
        return None
    tags = [t for *_, t in found]
    up = _one(t in ("up", "louder") for t in tags if t in ("up", "down", "louder", "softer"))
    if up is None:
        return None
    comparative = "louder" in tags or "softer" in tags
    if not comparative and ("it" in tags or "volume" not in tags):
        return None
    return ("system_control", {"command": "volume_up" if up else "volume_down"})


def level(w):
    """The one volume level the words give (0-100, or max/full), with the words it took."""
    taken, levels = [False] * len(w), []
    for i, word in enumerate(w):
        if word in ("max", "maximum", "full"):
            lvl = 100
        elif _has_digits(word):
            if not word.isdigit() or int(word) > 100:
                return None                  # "4.5", "7:30": not a level
            lvl = int(word)
        else:
            continue
        levels.append(lvl)
        taken[i] = True
    return (levels[0], taken) if len(levels) == 1 else None


def _set_volume(w):
    """"Set volume to 40", "volume 40 percent", "max volume"."""
    got = level(w)
    if not got:
        return None
    lvl, taken = got
    lex = [("volume", "v"), ("sound", "v"), ("set", "g"), ("change", "g"), ("put", "g"),
           ("turn", "g"), ("make", "g"), ("bring", "g"), ("down", "g"), ("at", "g"),
           ("percent", "g"), ("level", "g")]
    found = scan(w, taken, lex)
    return ("set_volume", {"level": lvl}) if found and any(t == "v" for *_, t in found) else None


def _unit(w):
    return {"second": 1, "seconds": 1, "sec": 1, "secs": 1, "minute": 60, "minutes": 60,
            "min": 60, "mins": 60, "hour": 3600, "hours": 3600, "hr": 3600,
            "hrs": 3600}.get(w)


def _length_part(w, i):
    """One part of a length at ``i``: (seconds, words taken). "5 minutes", "an hour",
    "half an hour", "1 and a half hours", "a minute and a half"."""
    at = lambda j: w[j] if j < len(w) else ""   # noqa: E731
    if at(i) == "half":
        if at(i + 1) in ("a", "an"):
            u = _unit(at(i + 2))
            return (u / 2, 3) if u else None
        u = _unit(at(i + 1))
        return (u / 2, 2) if u else None
    count = 1.0 if at(i) in ("a", "an") else _number(at(i))
    if count is None:
        return None
    if [at(i + 1), at(i + 2), at(i + 3)] == ["and", "a", "half"]:
        u = _unit(at(i + 4))
        return ((count + 0.5) * u, 5) if u else None
    u = _unit(at(i + 1))
    if not u:
        return None
    if [at(i + 2), at(i + 3), at(i + 4)] == ["and", "a", "half"]:
        return ((count + 0.5) * u, 5)
    return (count * u, 2)


def duration(w):
    """The one length the words give, in whole seconds, with the words it took."""
    taken, spans, joined, i = [False] * len(w), [], False, 0
    while i < len(w):
        part = _length_part(w, i)
        if part:
            secs, n = part
            if joined and spans:
                spans[-1] += secs
            else:
                spans.append(secs)
            for j in range(i, i + n):
                taken[j] = True
            i, joined = i + n, True
            continue
        if joined and w[i] == "and" and _length_part(w, i + 1):
            taken[i] = True
            i += 1
            continue
        joined = False
        i += 1
    if len(spans) != 1:
        return None
    whole = round(spans[0])
    if abs(spans[0] - whole) > 1e-6 or not 1 <= whole <= _MAX_TIMER_SECONDS:
        return None
    return whole, taken


def _timer(w):
    """"Set a timer for 5 minutes", "5 minute timer", "countdown 90 seconds"."""
    got = duration(w)
    if not got:
        return None
    secs, taken = got
    lex = [("timer", "t"), ("countdown", "t")] + [(g, "g") for g in (
        "set", "start", "put", "create", "make", "begin", "run", "new", "of", "on")]
    found = scan(w, taken, lex)
    return ("set_timer", {"seconds": secs}) if found and any(t == "t" for *_, t in found) \
        else None


_ASKING = ["what", "what's", "whats", "is", "it", "tell", "current", "do you know",
           "which", "today"]


def _asked(w, topics, glue=()):
    lex = [(t, "topic") for t in topics] + [(g, "glue") for g in (*_ASKING, *glue)]
    found = scan(w, [], lex)
    return bool(found) and any(t == "topic" for *_, t in found)


def _time(w):
    return ("get_time", {}) if _asked(w, ["time", "the time"]) else None


def _date(w):
    return ("get_day", {}) if _asked(w, ["date", "day", "today's date", "todays date"],
                                     ["today's", "todays", "of the week"]) else None


# Apps on practically every Windows PC, or installed by name often enough. Anything
# else ("open my emails", "open youtube.com") is the model's, or a learned phrasing.
APPS = ("notepad", "calculator", "paint", "file explorer", "explorer", "task manager",
        "settings", "control panel", "command prompt", "powershell", "terminal",
        "chrome", "google chrome", "edge", "microsoft edge", "firefox", "brave", "opera",
        "spotify", "discord", "whatsapp", "telegram", "steam", "zoom", "teams",
        "microsoft teams", "outlook", "word", "excel", "powerpoint", "onenote",
        "vs code", "vscode", "visual studio code", "obs", "vlc", "snipping tool",
        "camera", "photos", "calendar", "clock", "microsoft store")


def _open_app(said: Said):
    """"Open Spotify", "launch the Notepad app", "open up Chrome". The name as said."""
    lex = [("open", "open"), ("launch", "open"), ("start", "open"), ("app", "glue"),
           ("application", "glue")] + [(a, "app") for a in APPS]
    found = scan(said.texts, [], lex)
    if not found or found[0][2] != "open" or sum(t == "open" for *_, t in found) != 1:
        return None
    apps = [(i, n) for i, n, t in found if t == "app"]
    if len(apps) != 1:
        return None
    i, n = apps[0]
    return ("open_application", {"name": " ".join(said.said[i:i + n])})


def _intent(said: Said, tv: bool):
    """The command ``said`` is, or None. ``tv``: a TV is paired, so a volume step is
    left to the model (it may mean the TV). Two readings that disagree: neither."""
    w = said.texts
    found = [_time(w), _date(w)]
    if not said.asks():
        found += [_lock(w), _set_volume(w), _timer(w), _open_app(said)]
        if not tv:
            found.append(_volume_step(w))
    found = [f for f in found if f]
    return _one(found)


# ── Learned phrasings ─────────────────────────────────────────────────────────

_PHRASINGS_FILE = "learned_phrasings.json"
CONFIRMATIONS = 2          # the model answered the same words the same way this often
_MAX_PHRASINGS = 200
_MAX_WORDS = 10

# Words that lean on the conversation, ask more than one step, or a later time: the
# one command the model ran may not be all of what they mean.
_CONTEXT = {"it", "its", "it's", "that", "that's", "this", "these", "those", "them",
            "they", "him", "her", "he", "she", "his", "there", "same", "instead", "else",
            "other", "another", "also", "too", "again", "undo", "last", "first", "one"}
_NOT_ONE_STEP = {"and", "then", "after", "before", "plus", "&", "+", "not", "no", "don't",
                 "dont", "never", "without", "except", "nor", "can't", "won't", "in",
                 "later", "soon", "until", "till", "when", "whenever", "if", "unless",
                 "every", "daily", "tomorrow", "tonight", "morning", "afternoon",
                 "evening", "night", "week", "weekend", "monday", "tuesday", "wednesday",
                 "thursday", "friday", "saturday", "sunday", "while", "moment", "bit"}
_ACKNOWLEDGING = {"yes", "yeah", "yep", "yup", "sure", "fine", "done", "enabled", "fixed",
                  "continue", "proceed", "retry", "try", "go", "do", "correct", "right",
                  "absolutely", "alright", "cool", "great", "perfect", "nope", "nah"}
_TIME_UNITS = {"second", "seconds", "sec", "secs", "minute", "minutes", "min", "mins",
               "hour", "hours", "hr", "hrs"}
# system_control commands a phrasing may run (the tool's own, sleep included).
_SYSTEM = {"lock", "sleep", "mute", "volume_up", "volume_down", "play_pause", "next",
           "previous"}


def _kind(name: str, args: dict) -> "str | None":
    if name == "system_control" and args.get("command") in _SYSTEM:
        return "fixed"
    if name in ("get_time", "get_day"):
        return "fixed"
    if name == "open_application" and 1 <= len(str(args.get("name") or "")) <= 40:
        return "fixed"
    if name == "set_volume":
        return "volume"
    return None


def phrase_of(said: Said) -> str:
    """A request's phrasing: its words without filler, each number (and am/pm) "#",
    and a final "?" when it asks."""
    kept, i, w = [], 0, said.texts
    while i < len(w):
        n = filler_at(w, i)
        if n:
            i += n
            continue
        kept.append("#" if _has_digits(w[i]) or w[i] in ("am", "pm") else w[i])
        i += 1
    if said.asks():
        kept.append("?")
    return " ".join(kept)


def learnable(text: str, name: str, args: dict, after: str = "") -> "dict | None":
    """The phrasing to learn from ``text``, which the model answered with the one call
    ``name(args)`` after JARVIS said ``after``; None when it shouldn't be learned: the
    matcher already knows it, it leans on the conversation, asks more than that one
    command, answers a question, or the value can't be read back as the model called it."""
    if (after or "").rstrip().endswith("?"):
        return None
    kind = _kind(name, args or {})
    said = said_of(text)
    if not kind or not said:
        return None
    phrase = phrase_of(said)
    count = len(phrase.split())
    if _intent(said, False) or not count or count > _MAX_WORDS:
        return None
    if said.asks() and name not in ("get_time", "get_day"):
        return None
    w = said.texts
    taken = [False] * len(w)
    if kind == "volume":
        got = level(w)
        if not got or got[0] != _int(args.get("level")):
            return None
        taken = got[1]
    free = [x for x, t in zip(w, taken) if not t]
    if any(x in _CONTEXT or x in _NOT_ONE_STEP or _has_digits(x)
           or (kind == "fixed" and x in _TIME_UNITS) for x in free):
        return None
    if all(x in _ACKNOWLEDGING for x in phrase.split() if x not in ("#", "?")):
        return None
    return {"phrase": phrase, "name": name, "args": dict(args or {})}


def _int(v) -> "int | None":
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _recall(said: Said, tv: bool, learned: list):
    """The command a learned phrasing gives ``said``, if it is ``said``'s phrasing."""
    phrase = phrase_of(said)
    hit = next((p for p in reversed(learned) if p.get("phrase") == phrase), None)
    if not hit:
        return None
    name, args = hit.get("name", ""), dict(hit.get("args") or {})
    kind = _kind(name, args)
    if kind == "volume":
        got = level(said.texts)
        return ("set_volume", {"level": got[0]}) if got else None
    if not kind:
        return None
    if tv and name == "system_control" and args.get("command") in (
            "mute", "volume_up", "volume_down", "play_pause", "next", "previous"):
        return None
    return (name, args)


def phrasings() -> list:
    """Every phrasing kept, confirmed or not (Memory ▸ Learned phrasings)."""
    data = memory_store.read_json(_PHRASINGS_FILE, [])
    return [p for p in data if isinstance(p, dict) and isinstance(p.get("phrase"), str)
            and isinstance(p.get("name"), str) and isinstance(p.get("args"), dict)
            and isinstance(p.get("seen"), int)] if isinstance(data, list) else []


def confirmed() -> list:
    return [p for p in phrasings() if p["seen"] >= CONFIRMATIONS]


def _save(items: list) -> None:
    items = sorted(items, key=lambda p: p.get("at", 0), reverse=True)[:_MAX_PHRASINGS]
    memory_store.write_json(_PHRASINGS_FILE, items)


def learn_from(text: str, name: str, args: dict, after: str = "",
               now: "float | None" = None) -> "dict | None":
    """Note a request the model answered with the one call ``name(args)``, which
    worked. The same phrasing answered the same way again counts once more; another
    way, it starts over with the new command."""
    got = learnable(text, name, args, after)
    if not got:
        return None
    items = phrasings()
    earlier = next((p for p in items if p["phrase"] == got["phrase"]), None)
    same = earlier and earlier["name"] == got["name"] and (
        got["name"] == "set_volume" or earlier["args"] == got["args"])
    entry = {**got, "said": text.strip(), "seen": earlier["seen"] + 1 if same else 1,
             "at": now or time.time()}
    _save([p for p in items if p is not earlier] + [entry])
    return entry


def forget(phrase: str) -> None:
    _save([p for p in phrasings() if p["phrase"] != phrase])


# ── A whole request, or a chain of them ───────────────────────────────────────

def _unwrap_politeness(text: str) -> str:
    s = (text or "").strip().replace("’", "'")
    for pattern, repl in ((r"^(?:hey )?jarvis[,.:!]? +", ""), (r"^please,? ", ""),
                          (r"^(?:can|could|would|will) you (?:please )?(.+?)\??$", r"\1"),
                          (r"[.!]$", ""), (r",? please$", ""), (r" for me$", "")):
        s = re.sub(pattern, repl, s, count=1, flags=re.I)
    return s


def command(text: str, tv: bool = False, learned: "list | None" = None):
    """The (name, args) a whole request is, or None for the model."""
    said = said_of(text)
    if not said:
        return None
    return _intent(said, tv) or _recall(said, tv, learned if learned is not None
                                        else confirmed())


_CHAIN_JOIN = re.compile(r"\s*[,;]\s*|[.!?]\s+|\s+(?:and|then|also|after that|&|\+)\s+", re.I)
_CHAIN_LEAD = re.compile(r"^(?:(?:and|then|also|after that|please),?(?:\s+|$))+", re.I)


def calls(text: str, tv: bool = False, learned: "list | None" = None) -> "list | None":
    """The commands a request is, in order: one whole command, or two to MAX_CHAIN
    parts joined by "and", "then", a comma… each one whole command. One part that
    isn't sends the whole request to the model ("set volume to 40 and play lofi")."""
    learned = learned if learned is not None else confirmed()
    one = command(text, tv, learned)
    if one:
        return [one]
    parts = [_CHAIN_LEAD.sub("", p.strip()) for p in
             _CHAIN_JOIN.split(_unwrap_politeness(text))]
    parts = [p for p in parts if (s := said_of(p)) and s.texts and not s.only_filler()]
    if not 2 <= len(parts) <= MAX_CHAIN:
        return None
    out = []
    for part in parts:
        c = command(part, tv, learned)
        if not c:
            return None
        out.append(c)
    return out


def spec(name: str, args: dict) -> dict:
    """The action spec a command runs: the model's own tool mapping, and a timer as a
    timer (set_reminder would say "I'll remind you at …")."""
    if name == "set_timer":
        return {"type": "timer", "when": f"in {int(args['seconds'])} seconds"}
    from llm import live_tools
    return live_tools.to_spec(name, args)


def describe(name: str, args: dict) -> str:
    """A step in words, for a reply that says what didn't run."""
    if name == "set_volume":
        return f"set the volume to {args.get('level')}%"
    if name == "set_timer":
        from reminders import _fmt_duration
        return f"set a timer for {_fmt_duration(int(args.get('seconds') or 0))}"
    if name == "open_application":
        return f"open {args.get('name')}"
    if name == "get_time":
        return "tell you the time"
    if name == "get_day":
        return "tell you the date"
    return {"lock": "lock the screen", "volume_up": "turn the volume up",
            "volume_down": "turn the volume down"}.get(
        str(args.get("command")), name.replace("_", " "))


def reply(results: list, not_run: "list | None" = None) -> str:
    """What a direct request answers, in its results' own words. Every step ran and
    worked: each message as a sentence. Otherwise each step labelled, and what never
    ran (STOP)."""
    not_run = not_run or []
    if not results:
        return "Stopped. None of that ran."

    def sentence(r):
        m = str(r.get("speak") or r.get("message") or "").strip()
        return m if not m or m[-1] in ".!?…" else m + "."
    if not not_run and (len(results) == 1 or all(r.get("ok") for r in results)):
        # One command: its own words, which say how it went.
        return " ".join(s for s in map(sentence, results) if s) or (
            "Done, sir." if all(r.get("ok") for r in results) else "That didn't work, sir.")
    said = [("" if r.get("ok") else "(failed) ") + sentence(r) for r in results
            if sentence(r)]
    out = ("I couldn't finish all of that, sir. Here's what I did get: "
           + " — ".join(said)) if said else "I worked on that but couldn't fully finish it."
    if not_run:
        steps = [describe(n, a) for n, a in not_run]
        out += (f" Stopped, so {'this' if len(steps) == 1 else 'these'} didn't run: "
                f"{', '.join(steps)}.")
    return out
