// CodeBlock.jsx — a fenced code block in a reply: the code, Copy, and for HTML or SVG a
// Preview. A preview never runs in the HUD's WebView (which talks to the backend): the
// backend writes the page to a temp file and opens it in the default browser
// (main.handle_preview_html). Port of the phone's components/CodeBlock.jsx (3.1).
import { useMemo, useState } from "react";
import { Icon } from "../hud/icons";
import { isPreviewableCode, previewPage } from "../utils/markdown";

// A small, dependency-free highlighter: comments, strings, numbers and common keywords.
// Good enough to make a reply's code scannable; it never changes the text itself.
const KEYWORDS =
  "function|const|let|var|return|if|else|elif|for|while|do|switch|case|break|continue|class|extends|new|import|from|export|default|async|await|try|catch|finally|throw|def|in|of|not|and|or|is|None|True|False|null|undefined|true|false|fn|pub|struct|enum|impl|use|mut|match|self|this|static|void|int|string|bool|echo|then|fi|done";
const HASH_COMMENT = /^(py|python|sh|bash|shell|zsh|yaml|yml|toml|rb|ruby|r|makefile|dockerfile|ps1|powershell)$/i;

function highlight(code, lang) {
  if (code.length > 20000) return code;
  const comment = HASH_COMMENT.test(lang || "") ? /#[^\n]*/ : /\/\/[^\n]*|\/\*[\s\S]*?\*\//;
  const str = /"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`/;
  const re = new RegExp(
    `(${comment.source})|(${str.source})|\\b(\\d+(?:\\.\\d+)?)\\b|\\b(${KEYWORDS})\\b|\\b([A-Za-z_$][\\w$]*)(?=\\()`,
    "g",
  );
  const out = [];
  let last = 0;
  let m;
  while ((m = re.exec(code))) {
    if (m.index > last) out.push(code.slice(last, m.index));
    const cls = m[1] ? "c" : m[2] ? "s" : m[3] ? "n" : m[4] ? "k" : "f";
    out.push(<span key={m.index} className={`tok-${cls}`}>{m[0]}</span>);
    last = m.index + m[0].length;
    if (m[0].length === 0) re.lastIndex++;
  }
  if (last < code.length) out.push(code.slice(last));
  return out;
}

/** `siblings`: the reply's other blocks, so a split-out CSS/JS block joins the preview. */
export default function CodeBlock({ lang, code, siblings, onPreview }) {
  const [note, setNote] = useState("");
  const shown = useMemo(() => highlight(code, lang), [code, lang]);
  const copy = () => navigator.clipboard?.writeText(code)
    .then(() => setNote("Copied."))
    .catch(() => setNote("Couldn't copy it."));
  const preview = () => {
    onPreview(previewPage(code, siblings));
    setNote("Opening it in your browser…");   // a failure comes back as a HUD warning
  };
  return (
    <div className="code-block">
      <div className="code-block__bar">
        <span className="code-block__lang">{lang || "code"}</span>
        {onPreview && isPreviewableCode(lang, code) && (
          <button type="button" className="code-block__btn code-block__btn--go" onClick={preview}>
            <Icon name="play" size={13} />Preview
          </button>
        )}
        <button type="button" className="code-block__btn" onClick={copy}>
          <Icon name="copy" size={13} />Copy
        </button>
      </div>
      <pre><code>{shown}</code></pre>
      {note && <p className="code-block__note" role="status">{note}</p>}
    </div>
  );
}
