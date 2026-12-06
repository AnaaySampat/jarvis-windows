// The small, safe Markdown subset the chat renders: **bold** / ***bold italic***, `code`
// and TeX math inline, fenced code blocks, and GitHub-style pipe tables. Models write both unprompted, and shown raw they were
// asterisks and rows of pipes. No HTML is ever interpreted. Port of the Android app's
// brain/formatting.ts; the backend's tts/speech_text.py says the same text aloud.

// Inline code as CommonMark has it: N backticks closed by exactly N, on one line. Matched
// before math and emphasis, so `$PATH` and `__init__` inside it stay as written.
const CODE = /(?<!`)(`+)([^`\n](?:[^\n]*?[^`\n])?)\1(?!`)/g;
// CommonMark drops one space each side, so `` `x` `` can show a backtick.
const unpad = (s) => (/^ .*\S.* $/.test(s) ? s.slice(1, -1) : s);
// TeX as models write it. Display first ($$…$$, \[…\] may span lines), then \(…\), then
// $…$ read the way Pandoc reads it so prices stay prices: "$5 and $10" is not math.
const MATH =
  /\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]|\\\(([\s\S]+?)\\\)|(?<![\\$\w])\$(?=[^\s$])([^$\n]*?[^\s$\\])\$(?![\d$])/g;
// Code and math held out of the emphasis parse: `x__1` inside TeX is not bold.
const HELD = /(\d+)/;

/** Split text into text / bold / boldItalic / code / math segments (the phone's
 *  brain/formatting.ts). Math: {kind:"math", content, display, source}. */
export function inlineMarkdownSegments(text) {
  const source = text ?? "";
  const atoms = [];
  const hold = (seg) => { atoms.push(seg); return `${atoms.length - 1}`; };
  const held = source.includes("") ? source : source
    .replace(CODE, (_w, _ticks, body) => hold({ kind: "code", content: unpad(body) }))
    .replace(MATH, (whole, d1, d2, i1, i2) => (whole.includes("") ? whole : hold({
      kind: "math", content: (d1 ?? d2 ?? i1 ?? i2 ?? "").trim(),
      display: d1 !== undefined || d2 !== undefined, source: whole,
    })));
  const out = [];
  // Longest marker first, so ***x*** isn't read as ** + *x.
  const emphasis = /(\*\*\*|___|\*\*|__)(?=\S)([\s\S]*?\S)\1/g;
  let cursor = 0;
  let match;
  while ((match = emphasis.exec(held)) !== null) {
    if (match.index > cursor) out.push({ kind: "text", content: held.slice(cursor, match.index) });
    out.push({ kind: match[1].length === 3 ? "boldItalic" : "bold", content: match[2] });
    cursor = match.index + match[0].length;
  }
  if (cursor < held.length) out.push({ kind: "text", content: held.slice(cursor) });
  if (!atoms.length) return out.length ? out : [{ kind: "text", content: source }];
  // Put the code and math back, splitting a bold run around them.
  return out.flatMap((seg) => seg.content.split(new RegExp(HELD.source, "g")).flatMap((part, i) =>
    i % 2 ? [atoms[Number(part)]] : part ? [{ kind: seg.kind, content: part }] : []));
}

// A backtick fence's info string has no backtick: "```x```" on one line is inline code.
const FENCE_OPEN = /^\s{0,3}(`{3,}(?!.*`)|~{3,})\s*([\w+#.-]*)[^\n]*$/;

/** Split fenced code blocks out of a reply: [{kind:"text", content}] and
 *  [{kind:"code", lang, content}] in order. A fence never closed runs to the end. */
export function splitCodeFences(text) {
  const lines = (text ?? "").replace(/\r\n/g, "\n").split("\n");
  const out = [];
  let prose = [];
  const flush = () => {
    const content = prose.join("\n").trim();
    if (content) out.push({ kind: "text", content });
    prose = [];
  };
  for (let i = 0; i < lines.length; i++) {
    const open = lines[i].match(FENCE_OPEN);
    if (!open) { prose.push(lines[i]); continue; }
    flush();
    const fence = open[1];
    const code = [];
    for (i++; i < lines.length; i++) {
      const close = lines[i].match(/^\s{0,3}(`{3,}|~{3,})\s*$/);
      if (close && close[1][0] === fence[0] && close[1].length >= fence.length) break;
      code.push(lines[i]);
    }
    out.push({ kind: "code", lang: open[2].toLowerCase(), content: code.join("\n") });
  }
  flush();
  return out.length ? out : [{ kind: "text", content: text ?? "" }];
}

/** A page (or picture) a Preview can open: named HTML or SVG, or unnamed and starting like one. */
export function isPreviewableCode(lang, code) {
  if (["html", "htm", "xhtml", "svg"].includes((lang ?? "").toLowerCase())) return true;
  return !lang && /^\s*(?:<!doctype\s+html|<html[\s>]|<svg[\s>])/i.test(code ?? "");
}

/** The page a Preview opens: the HTML block plus the reply's CSS and JS blocks, when the
 *  model split them out (it usually writes style.css and script.js beside index.html). */
export function previewPage(html, siblings = []) {
  const of = (langs) => siblings.filter((b) => b.kind === "code" && langs.includes(b.lang))
    .map((b) => b.content).join("\n");
  const css = of(["css"]);
  const js = of(["js", "javascript"]);
  let page = html;
  if (css) {
    const style = `<style>\n${css}\n</style>`;
    page = /<\/head>/i.test(page) ? page.replace(/<\/head>/i, `${style}</head>`) : style + page;
  }
  if (js) {
    const script = `<script>\n${js.replace(/<\/script/gi, "<\\/script")}\n</script>`;
    page = /<\/body>/i.test(page) ? page.replace(/<\/body>/i, `${script}</body>`) : page + script;
  }
  return page;
}

const TABLE_DIVIDER = /^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$/;

/** One pipe-table row's cells; `\|` is a literal pipe inside a cell. */
function tableCells(line) {
  return line
    .trim()
    .replace(/^\|/, "")
    .replace(/(?<!\\)\|$/, "")
    .split(/(?<!\\)\|/)
    .map((c) => c.trim().replace(/\\\|/g, "|"));
}

/** Split pipe tables (header row, `|---|:--:|` divider, body rows) out of a reply:
 *  [{kind:"text", content}] and [{kind:"table", header, rows}] blocks, in order. */
export function splitMarkdownTables(text) {
  const lines = (text ?? "").split("\n");
  const out = [];
  let prose = [];
  const flush = () => {
    const content = prose.join("\n").trim();
    if (content) out.push({ kind: "text", content });
    prose = [];
  };
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const divider = lines[i + 1];
    if (!line.includes("|") || divider === undefined || !divider.includes("|") || !TABLE_DIVIDER.test(divider)) {
      prose.push(line);
      continue;
    }
    const header = tableCells(line);
    const rows = [];
    for (i += 2; i < lines.length && lines[i].includes("|") && lines[i].trim(); i++) {
      // Every row as wide as the header, so a short row doesn't shift its neighbours.
      const cells = tableCells(lines[i]);
      rows.push(header.map((_, c) => cells[c] ?? ""));
    }
    i--;
    flush();
    out.push({ kind: "table", header, rows });
  }
  flush();
  return out.length ? out : [{ kind: "text", content: text ?? "" }];
}

/** A reply as one plain line, for the home screen's preview card: no code blocks,
 *  table rows, list/heading/quote markers, link targets or emphasis marks. Single
 *  asterisks and underscores (2*3, my_file.txt) are text and stay. */
export function plainPreview(text) {
  const flat = (text ?? "")
    .replace(/```[\s\S]*?(```|$)/g, " ")
    .split("\n")
    .filter((line) => !/^\s*\|/.test(line))
    .map((line) => line.replace(/^\s{0,3}(#{1,6}|>|[-*+]|\d+[.)])\s+/, ""))
    .join(" ")
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/`([^`]*)`/g, "$1");
  return inlineMarkdownSegments(flat).map((s) => s.content).join("").replace(/\s+/g, " ").trim();
}
