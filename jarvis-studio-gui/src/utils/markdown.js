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

export const ARTIFACT_KIND = { page: "Web page", doc: "Document", code: "Code" };

/** A document artifact's Markdown as blocks: the subset the writer is asked for (headings,
 *  paragraphs, lists, quotes, code blocks, rules, tables). Nested lists come out flat.
 *  Rendered by React, so nothing in it can become HTML. The phone's documentBlocks. */
export function documentBlocks(text) {
  const lines = (text ?? "").replace(/\r\n/g, "\n").split("\n");
  const out = [];
  let para = [];
  const flush = () => {
    if (para.join("").trim()) out.push(...splitMarkdownTables(para.join("\n")));
    para = [];
  };
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (/^\s*```/.test(line)) {
      flush();
      const lang = (line.match(/^\s*```\s*([\w+#.-]*)/)?.[1] ?? "").toLowerCase();
      const code = [];
      for (i++; i < lines.length && !/^\s*```/.test(lines[i]); i++) code.push(lines[i]);
      out.push({ kind: "code", content: code.join("\n"), ...(lang ? { lang } : {}) });
      continue;
    }
    const heading = line.match(/^\s{0,3}(#{1,6})\s+(.*?)[\s#]*$/);
    const item = line.match(/^\s*([-*+]|\d+[.)])\s+(.*)$/);
    const quote = line.match(/^\s*>\s?(.*)$/);
    if (!line.trim()) flush();
    else if (heading) {
      flush();
      out.push({ kind: "heading", level: heading[1].length, content: heading[2] });
    } else if (/^\s{0,3}([-*_])(?:\s*\1){2,}\s*$/.test(line)) {
      flush();
      out.push({ kind: "rule" });
    } else if (item) {
      flush();
      const last = out[out.length - 1];
      const ordered = /\d/.test(item[1]);
      if (last?.kind === "list" && last.ordered === ordered) last.items.push(item[2]);
      else out.push({ kind: "list", ordered, items: [item[2]] });
    } else if (quote) {
      flush();
      const last = out[out.length - 1];
      if (last?.kind === "quote" && /^\s*>/.test(lines[i - 1] ?? "")) last.content += `\n${quote[1]}`;
      else out.push({ kind: "quote", content: quote[1] });
    } else para.push(line);
  }
  flush();
  return out;
}

const escapeHtml = (s) =>
  s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const inlineHtml = (s) => inlineMarkdownSegments(s).map((p) =>
  p.kind === "bold" ? `<strong>${escapeHtml(p.content)}</strong>`
    : p.kind === "boldItalic" ? `<strong><em>${escapeHtml(p.content)}</em></strong>`
    : p.kind === "code" ? `<code>${escapeHtml(p.content)}</code>`
    : p.kind === "math" ? `<code>${escapeHtml(p.source)}</code>`
    : escapeHtml(p.content)).join("");

const PRINT_CSS =
  "@page{margin:18mm 16mm}body{font:11pt/1.55 Georgia,'Noto Serif',serif;color:#111;max-width:46em;margin:auto}" +
  "h1,h2,h3,h4,h5,h6{font-family:Helvetica,Arial,sans-serif;break-after:avoid}" +
  "h1{font-size:20pt;margin:0 0 10pt}h2{font-size:15pt;margin:16pt 0 6pt}" +
  "h3,h4,h5,h6{font-size:12pt;margin:12pt 0 4pt}p,li,blockquote{white-space:pre-line}" +
  "blockquote{margin:0 0 8pt;padding-left:10pt;border-left:3px solid #999;color:#444}" +
  "pre{font:9.5pt/1.45 'Courier New',monospace;background:#f4f4f4;padding:8pt;" +
  "white-space:pre-wrap;break-inside:avoid}table{border-collapse:collapse;margin:0 0 10pt}" +
  "th,td{border:1px solid #bbb;padding:4pt 8pt;text-align:left}th{background:#eee}" +
  "hr{border:0;border-top:1px solid #bbb}";

/** A document as a printable page (Save as PDF): the blocks the viewer shows, every bit of
 *  text escaped, and the print dialog opened as it loads. The phone's documentHtml. */
export function documentHtml(title, markdown) {
  const body = documentBlocks(markdown).map((b) => {
    if (b.kind === "heading") return `<h${b.level}>${inlineHtml(b.content)}</h${b.level}>`;
    if (b.kind === "list") {
      const tag = b.ordered ? "ol" : "ul";
      return `<${tag}>${b.items.map((i) => `<li>${inlineHtml(i)}</li>`).join("")}</${tag}>`;
    }
    if (b.kind === "quote") return `<blockquote>${inlineHtml(b.content)}</blockquote>`;
    if (b.kind === "code") return `<pre>${escapeHtml(b.content)}</pre>`;
    if (b.kind === "rule") return "<hr>";
    if (b.kind === "table") {
      const cells = (row, tag) => `<tr>${row.map((c) => `<${tag}>${inlineHtml(c)}</${tag}>`).join("")}</tr>`;
      return `<table><thead>${cells(b.header, "th")}</thead><tbody>${b.rows.map((r) => cells(r, "td")).join("")}</tbody></table>`;
    }
    return `<p>${inlineHtml(b.content)}</p>`;
  }).join("\n");
  return `<!DOCTYPE html><html><head><meta charset="utf-8"><title>${escapeHtml(title)}</title>` +
    `<style>${PRINT_CSS}</style></head><body>${body}<script>addEventListener("load",()=>print())</script></body></html>`;
}
