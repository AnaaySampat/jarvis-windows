"""A reply as it should sound: the words, without Markdown's punctuation, code or TeX.

The chat renders **bold** and pipe tables (utils/markdown.js in the GUI); read aloud
raw they came out as "asterisk asterisk" and "vertical bar". A table is read row by
row, its cells separated by pauses. Works line by line, so it also holds for the single
sentences main.py streams to the voice as they arrive. Port of the Android app's
brain/formatting.ts stripMarkdownForSpeech, speakMath and splitCodeFences (3.1).
"""

from __future__ import annotations

import re

_DIVIDER = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")
_EDGES = (
    (re.compile(r"!\[([^\]]*)\]\([^\s)]+(?:\s+[^)]*)?\)"), r"\1"),   # image → alt text
    (re.compile(r"\[([^\]]+)\]\([^\s)]+(?:\s+[^)]*)?\)"), r"\1"),    # link → its label
    (re.compile(r"`{1,3}([^`]+)`{1,3}"), r"\1"),
    (re.compile(r"~~(?=\S)([\s\S]*?\S)~~"), r"\1"),
    (re.compile(r"\s*\(artifact [a-z0-9]+\)"), ""),                   # an artifact's id is for the model
    (re.compile(r"^\s{0,3}#{1,6}\s+", re.M), ""),                     # headings
    (re.compile(r"^(\s*)[-+*]\s+", re.M), r"\1"),                     # bullets
    (re.compile(r"^(\s*)\d+[.)]\s+", re.M), r"\1"),                   # numbered items
)
# Longest marker first so ***x*** goes as one unit; paired markers only, so 2*3*4 and
# snake_case survive.
_EMPHASIS = [re.compile(r"(^|[^\w\\])" + re.escape(m) + r"(?=\S)([\s\S]*?\S)" + re.escape(m),
                        re.M)
             for m in ("***", "___", "**", "__", "*", "_")]


# ── Code: for reading, not hearing (a page of HTML read out took minutes) ──

# A backtick fence's info string has no backtick: "```x```" on one line is inline code.
_FENCE_OPEN = re.compile(r"^\s{0,3}(`{3,}(?!.*`)|~{3,})\s*([\w+#.-]*)[^\n]*$")
_FENCE_CLOSE = re.compile(r"^\s{0,3}(`{3,}|~{3,})\s*$")


def without_code(text: str) -> str:
    """``text`` with each fenced code block (one never closed runs to the end) left as
    an empty line. Everything else keeps its place, so a reply spoken sentence by
    sentence as it streams (main._complete_sentences) never loses its cursor."""
    lines, out, i = (text or "").split("\n"), [], 0
    while i < len(lines):
        opened = _FENCE_OPEN.match(lines[i])
        i += 1
        if not opened:
            out.append(lines[i - 1])
            continue
        fence = opened.group(1)
        while i < len(lines):
            closed = _FENCE_CLOSE.match(lines[i])
            i += 1
            if closed and closed.group(1)[0] == fence[0] and len(closed.group(1)) >= len(fence):
                break
        out.append("")
    return "\n".join(out)


# ── Math, said as words: "1 over x to the power of 9", never "dollar backslash frac" ──

# Display first ($$…$$, \[…\] may span lines), then \(…\), then $…$ read the way Pandoc
# reads it so prices stay prices: "$5 and $10" is not math, "$x^2$" is.
_MATH = re.compile(r"\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]|\\\(([\s\S]+?)\\\)"
                   r"|(?<![\\$\w])\$(?=[^\s$])([^$\n]*?[^\s$\\])\$(?![\d$])")
_GREEK = set("alpha beta gamma delta epsilon varepsilon zeta eta theta vartheta iota kappa "
             "lambda mu nu xi omicron pi rho sigma tau upsilon phi varphi chi psi omega".split())
_SPOKEN = {
    "int": "the integral of", "iint": "the double integral of",
    "oint": "the contour integral of", "sum": "the sum of", "prod": "the product of",
    "lim": "the limit of", "infty": "infinity", "cdot": "times", "times": "times",
    "div": "divided by", "pm": "plus or minus", "mp": "minus or plus",
    "le": "is less than or equal to", "leq": "is less than or equal to",
    "ge": "is greater than or equal to", "geq": "is greater than or equal to",
    "ne": "is not equal to", "neq": "is not equal to", "approx": "is approximately",
    "equiv": "is equivalent to", "to": "to", "rightarrow": "to", "Rightarrow": "implies",
    "implies": "implies", "iff": "if and only if", "in": "in", "partial": "partial",
    "nabla": "del", "degree": "degrees", "circ": "degrees", "ln": "the natural log of",
    "log": "log", "sin": "sine", "cos": "cosine", "tan": "tangent",
    "ldots": "and so on", "cdots": "and so on", "dots": "and so on",
}
_GROUP = re.compile(r"\{([^{}]*)\}")
# A group that is a fraction's or root's argument (or follows one): read by the rules,
# not dropped as plain grouping.
_ARGUMENT_BEFORE = re.compile(r"(?:\\(?:[dt]?frac|sqrt)|[}\]])\s*$")


def _root(n: str) -> str:
    k = n.strip()
    return "the square root" if k == "2" else "the cube root" if k == "3" else f"the {k}th root"


def _power(e: str) -> str:
    e = e.strip()
    return " squared " if e == "2" else " cubed " if e == "3" else f" to the power of {e} "


def _big_op(m) -> str:
    return f" {_SPOKEN[m.group(1)].removesuffix(' of')} from {m.group(2)} to {m.group(3)} of "


def math_to_speech(tex: str) -> str:
    """TeX as words: ``\\frac{1}{x^9}`` is "1 over x to the power of 9". Innermost
    groups first, repeated until nothing changes, so nesting reads in order."""
    t = re.sub(r"\\(?:left|right|big|Big|bigg|Bigg)[lr]?\b", "", tex or "")
    t = re.sub(r"\\[,;:! ]|\\q?quad\b|~", " ", t)
    t = re.sub(r"\\(?:text|mathrm|mathbf|mathit|operatorname|textbf|mbox)\s*\{([^{}]*)\}",
               r" \1 ", t)
    for _ in range(12):
        before = t
        t = re.sub(r"\\[dt]?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}", r" \1 over \2 ", t)
        t = re.sub(r"\\sqrt\s*\[([^\]]*)\]\s*\{([^{}]*)\}",
                   lambda m: f" {_root(m.group(1))} of {m.group(2)} ", t)
        t = re.sub(r"\\sqrt\s*\{([^{}]*)\}", r" the square root of \1 ", t)
        t = re.sub(r"\\(int|sum|prod)\s*_\s*\{([^{}]*)\}\s*\^\s*\{([^{}]*)\}", _big_op, t)
        t = re.sub(r"\\(int|sum|prod)\s*_\s*([^\s{}\\])\s*\^\s*([^\s{}\\])", _big_op, t)
        t = re.sub(r"\\lim\s*_\s*\{([^{}]*)\}", r" the limit as \1 of ", t)
        t = re.sub(r"\^\s*\{([^{}]*)\}", lambda m: _power(m.group(1)), t)
        t = re.sub(r"\^\s*([^\s{}\\])", lambda m: _power(m.group(1)), t)
        t = re.sub(r"_\s*\{([^{}]*)\}", r" sub \1 ", t)
        t = re.sub(r"_\s*([^\s{}\\])", r" sub \1 ", t)
        if t == before:     # plain grouping braces only once nothing above applies
            t = _GROUP.sub(lambda m: m.group(0) if _ARGUMENT_BEFORE.search(
                m.string, 0, m.start()) else f" {m.group(1)} ", t)
        if t == before:
            break

    def command(m):
        name = m.group(1)
        if name in _SPOKEN:
            return f" {_SPOKEN[name]} "
        return f" {name.removeprefix('var') if name in _GREEK else name} "
    t = re.sub(r"\\([A-Za-z]+)", command, t)
    for rx, sub in ((r"\\.", " "), (r"\s*=\s*", " equals "), (r"\s*\+\s*", " plus "),
                    (r"(^|\s)-\s*", r"\1minus "), (r"\s+-\s*", " minus "),
                    (r"(\S)\s*-\s*(\S)", r"\1 minus \2"), (r"\s*<\s*", " is less than "),
                    (r"\s*>\s*", " is greater than "), (r"\s*\*\s*", " times "),
                    (r"\s*/\s*", " over "), (r"[{}&]", " "), (r"\s+", " ")):
        t = re.sub(rx, sub, t)
    return t.strip()


def speak_math(text: str) -> str:
    """Every piece of math in ``text`` replaced by its words."""
    def words(m):
        tex = next(g for g in m.groups() if g is not None)
        said = math_to_speech(tex.strip())
        # A space only where the words would otherwise run into a neighbouring word.
        pad = lambda c: " " if c and re.match(r"\w", c) else ""   # noqa: E731
        s = m.string
        return f"{pad(s[m.start() - 1:m.start()])}{said}{pad(s[m.end():m.end() + 1])}" \
            if said else ""
    return _MATH.sub(words, text or "")


def _row(line: str) -> str:
    cells = [c.strip().replace("\\|", "|")
             for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
    return ", ".join(c for c in cells if c) + "."


def speakable(text: str) -> str:
    lines = []
    for line in speak_math(without_code(text)).split("\n"):
        stripped = line.strip()
        if "|" in line and _DIVIDER.match(line):
            continue                                   # a table's |---|---| row
        if stripped.startswith("|") and stripped.endswith("|") and stripped.count("|") >= 2:
            line = _row(stripped)
        lines.append(line)
    spoken = "\n".join(lines)
    for rx, sub in _EDGES:
        spoken = rx.sub(sub, spoken)
    for rx in _EMPHASIS:
        spoken = rx.sub(r"\1\2", spoken)
    return spoken
