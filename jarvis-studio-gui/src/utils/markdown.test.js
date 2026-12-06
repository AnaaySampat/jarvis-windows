import { describe, expect, it } from "vitest";
import { documentBlocks, documentHtml, inlineMarkdownSegments, isPreviewableCode, plainPreview, previewPage, splitCodeFences, splitMarkdownTables } from "./markdown";

describe("inlineMarkdownSegments", () => {
  it("splits bold and bold italic, leaving single asterisks alone", () => {
    expect(inlineMarkdownSegments("a **b** c ***d*** 2*3*4")).toEqual([
      { kind: "text", content: "a " },
      { kind: "bold", content: "b" },
      { kind: "text", content: " c " },
      { kind: "boldItalic", content: "d" },
      { kind: "text", content: " 2*3*4" },
    ]);
  });

  it("returns plain text untouched", () => {
    expect(inlineMarkdownSegments("no marks")).toEqual([{ kind: "text", content: "no marks" }]);
  });
});

describe("splitMarkdownTables", () => {
  it("pulls a table out from between prose", () => {
    const text = "Here you go:\n| Name | Price |\n|---|:--:|\n| Apple | $2 |\n| Pear |\nEnjoy.";
    expect(splitMarkdownTables(text)).toEqual([
      { kind: "text", content: "Here you go:" },
      { kind: "table", header: ["Name", "Price"], rows: [["Apple", "$2"], ["Pear", ""]] },
      { kind: "text", content: "Enjoy." },
    ]);
  });

  it("keeps an escaped pipe inside a cell and ignores pipes without a divider", () => {
    expect(splitMarkdownTables("| a \\| b | c |\n| - | - |\n| 1 | 2 |")[0].header).toEqual([
      "a | b",
      "c",
    ]);
    expect(splitMarkdownTables("x | y")).toEqual([{ kind: "text", content: "x | y" }]);
  });
});

describe("plainPreview", () => {
  it("flattens a reply to one readable line", () => {
    const reply = "# Forecast\n**29°C** and `partly cloudy`, see [the map](https://x.y).\n"
      + "| Day | High |\n|---|---|\n| Mon | 31 |\n```json\n{\"a\": 1}\n```\n- 2*3 in my_file.txt";
    expect(plainPreview(reply)).toBe("Forecast 29°C and partly cloudy, see the map. 2*3 in my_file.txt");
  });

  it("is empty for a reply that is only a chart or table", () => {
    expect(plainPreview("```chart\n{}\n```")).toBe("");
    expect(plainPreview("| a |\n|---|")).toBe("");
    expect(plainPreview(undefined)).toBe("");
  });
});

// The phone's cases (brain/formatting.test.ts, 3.1).
describe("inline code and math", () => {
  it("keeps code literal and finds TeX, leaving prices alone", () => {
    expect(inlineMarkdownSegments("run `__init__` with $PATH")).toEqual([
      { kind: "text", content: "run " },
      { kind: "code", content: "__init__" },
      { kind: "text", content: " with $PATH" },
    ]);
    expect(inlineMarkdownSegments("It costs $5 and $10.")).toEqual([
      { kind: "text", content: "It costs $5 and $10." },
    ]);
    expect(inlineMarkdownSegments("$$\\frac{a}{b}$$")).toEqual([
      { kind: "math", content: "\\frac{a}{b}", display: true, source: "$$\\frac{a}{b}$$" },
    ]);
  });

  it("keeps bold around math, and TeX underscores out of the emphasis parse", () => {
    expect(inlineMarkdownSegments("**so $x$ is**")).toEqual([
      { kind: "bold", content: "so " },
      { kind: "math", content: "x", display: false, source: "$x$" },
      { kind: "bold", content: " is" },
    ]);
    expect(inlineMarkdownSegments("$a__1 + b__2$")).toEqual([
      { kind: "math", content: "a__1 + b__2", display: false, source: "$a__1 + b__2$" },
    ]);
  });
});

describe("code blocks", () => {
  it("splits fenced blocks out with their language", () => {
    expect(splitCodeFences("Here:\n```HTML\n<h1>Hi</h1>\n```\nand ```inline``` text\n~~~\nx\n~~~")).toEqual([
      { kind: "text", content: "Here:" },
      { kind: "code", lang: "html", content: "<h1>Hi</h1>" },
      { kind: "text", content: "and ```inline``` text" },
      { kind: "code", lang: "", content: "x" },
    ]);
    expect(splitCodeFences("```js\nlet a = 1;")).toEqual([{ kind: "code", lang: "js", content: "let a = 1;" }]);
  });

  it("previews HTML and SVG only, with the reply's CSS and JS folded in", () => {
    expect(isPreviewableCode("html", "<p>x</p>")).toBe(true);
    expect(isPreviewableCode("", "<!DOCTYPE html><p>x</p>")).toBe(true);
    expect(isPreviewableCode("js", "alert(1)")).toBe(false);
    const page = previewPage("<html><head></head><body><p>x</p></body></html>", [
      { kind: "code", lang: "css", content: "p{color:red}" },
      { kind: "code", lang: "js", content: "let s='</script>'" },
    ]);
    expect(page).toContain("<style>\np{color:red}\n</style></head>");
    expect(page).toContain("let s='<\\/script>'\n</script></body>");
  });
});

describe("documentBlocks", () => {
  it("reads a document artifact's Markdown as blocks, in order", () => {
    const doc = [
      "# Photosynthesis", "Plants make **food**", "from light.", "",
      "- light", "- water", "Then:", "1. absorb", "2) convert",
      "> Quote one", "> and two", "---", "```", "# not a heading", "```",
      "| a | b |", "|---|---|", "| 1 | 2 |",
    ].join("\n");
    expect(documentBlocks(doc)).toEqual([
      { kind: "heading", level: 1, content: "Photosynthesis" },
      { kind: "text", content: "Plants make **food**\nfrom light." },
      { kind: "list", ordered: false, items: ["light", "water"] },
      { kind: "text", content: "Then:" },
      { kind: "list", ordered: true, items: ["absorb", "convert"] },
      { kind: "quote", content: "Quote one\nand two" },
      { kind: "rule" },
      { kind: "code", content: "# not a heading" },
      { kind: "table", header: ["a", "b"], rows: [["1", "2"]] },
    ]);
  });

  it("prints a document with every bit of its text escaped", () => {
    const page = documentHtml("<Notes>", "# Hi <b>\n\n**bold** <script>alert(1)</script>");
    expect(page).toContain("<title>&lt;Notes&gt;</title>");
    expect(page).toContain("<h1>Hi &lt;b&gt;</h1>");
    expect(page).toContain("<p><strong>bold</strong> &lt;script&gt;alert(1)&lt;/script&gt;</p>");
    expect(page.match(/<script>/g)).toHaveLength(1);   // only the print call
  });
});
