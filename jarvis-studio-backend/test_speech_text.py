"""What the voice says for a Markdown reply (tts/speech_text.py)."""
import unittest

from tts.speech_text import math_to_speech, speakable, without_code
from tts.tts_engine import _strip_tags


class SpeakableTests(unittest.TestCase):
    def test_a_table_is_read_row_by_row(self):
        text = "Prices:\n| Fruit | Price |\n|---|---:|\n| Apple | $2 |\n| Pear | $3 |"
        self.assertEqual(_strip_tags(text), "Prices: Fruit, Price. Apple, $2. Pear, $3.")

    def test_one_streamed_row_alone_is_still_read_as_cells(self):
        self.assertEqual(speakable("| Apple | $2 |"), "Apple, $2.")
        self.assertEqual(speakable("|---|---|"), "")

    def test_emphasis_links_and_lists_lose_their_punctuation(self):
        self.assertEqual(
            _strip_tags("## Plan\n- **Buy** milk\n1. Read [the docs](https://x.y)"),
            "Plan Buy milk Read the docs")

    def test_arithmetic_and_identifiers_survive(self):
        self.assertEqual(speakable("2*3*4 and snake_case_name"), "2*3*4 and snake_case_name")

    def test_tags_still_go_first(self):
        self.assertEqual(_strip_tags('Here. [TABLE]{"rows":[["*a*"]]}[/TABLE] Done.'),
                         "Here. Done.")


class MathAndCodeTests(unittest.TestCase):
    """The phone's cases (brain/formatting.test.ts, 3.1)."""

    def test_math_is_said_as_words(self):
        integral = (r"The integral of $\frac{1}{x^9}$ (or $x^{-9}$) with respect to $x$ is:"
                    "\n\n"
                    r"$$\int x^{-9} \, dx = \frac{x^{-8}}{-8} + C = -\frac{1}{8x^8} + C$$"
                    "\n\nwhere $C$ is the constant of integration.")
        self.assertEqual(speakable(integral), (
            "The integral of 1 over x to the power of 9 (or x to the power of minus 9) with "
            "respect to x is:\n\nthe integral of x to the power of minus 9 dx equals x to the "
            "power of minus 8 over minus 8 plus C equals minus 1 over 8x to the power of 8 "
            "plus C\n\nwhere C is the constant of integration."))
        for tex, said in (
                (r"\sum_{i=1}^{n} i = \frac{n(n+1)}{2}",
                 "the sum from i equals 1 to n of i equals n(n plus 1) over 2"),
                (r"\sqrt[3]{27} = 3", "the cube root of 27 equals 3"),
                (r"\lim_{x \to 0} \frac{\sin x}{x} = 1",
                 "the limit as x to 0 of sine x over x equals 1"),
                (r"e^{i\pi} + 1 = 0", "e to the power of i pi plus 1 equals 0"),
                ("a^2 + b^2 = c^2", "a squared plus b squared equals c squared")):
            self.assertEqual(math_to_speech(tex), said)
        self.assertEqual(speakable("It costs $5 and $10."), "It costs $5 and $10.")

    def test_code_is_not_read_aloud(self):
        self.assertEqual(speakable("Here's your page:\n```html\n<h1>Hi</h1>\n```\nEnjoy."),
                         "Here's your page:\n\nEnjoy.")
        self.assertEqual(without_code("```js\nlet a = 1;"), "", "never closed: runs to the end")
        self.assertEqual(without_code("and ```inline``` text"), "and ```inline``` text")

    def test_a_streamed_reply_never_speaks_its_code(self):
        import main
        reply = "Here is your page:\n```html\n<h1>Hi.</h1>\n<p>Two.</p>\n```\nOpen it. Enjoy!"
        cursor, said = 0, []
        for n in range(1, len(reply) + 1):
            out, cursor = main._complete_sentences(without_code(reply[:n]), cursor)
            said += out
        said.append(without_code(reply)[cursor:].strip())
        self.assertEqual(said, ["Here is your page:", "Open it.", "Enjoy!"])


if __name__ == "__main__":
    unittest.main()
