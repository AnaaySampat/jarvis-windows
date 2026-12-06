// Artifacts: the web pages, documents and code JARVIS made (make_artifact), kept on this
// PC with their versions. A page runs, and a document prints, in the default browser
// (onPreview → backend preview_html), never in the HUD's WebView. Port of the phone's
// components/Artifacts.jsx (3.1), in the Memory overlay's layout.
import { useState } from "react";
import { Icon } from "./icons";
import CodeBlock from "../components/CodeBlock";
import { DocumentView } from "../components/ResponseRenderer";
import { ARTIFACT_KIND, documentHtml } from "../utils/markdown";

const when = (ts) => (ts ? new Date(ts * 1000).toLocaleString([], {
  month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "");

export function ArtifactsOverlay({ open, onClose, items = [], artifact, onCmd, onPreview }) {
  const [draft, setDraft] = useState(null);        // the text being edited, or null
  const [versionsOpen, setVersionsOpen] = useState(false);
  const [armed, setArmed] = useState(false);       // Delete waits for a second click
  const a = artifact && !artifact.missing ? artifact : null;
  const reset = () => { setDraft(null); setVersionsOpen(false); setArmed(false); };
  const pick = (id) => { reset(); onCmd("open", id); };
  const close = () => { reset(); onClose(); };          // App sends "close" when it shuts
  const save = () => { onCmd("save", a.id, { content: draft }); setDraft(null); };
  const remove = () => {
    if (!armed) { setArmed(true); return; }
    reset();
    onCmd("delete", a.id);
  };
  const versions = [...(a?.versions || [])].map((v, index) => ({ ...v, index })).reverse();

  return (
    <div className={`memx ${open ? "open" : ""}`} aria-hidden={!open}>
      <div className="memx-scrim" onClick={close} />
      <section className="memx-panel" role="dialog" aria-label="Artifacts">
        <header className="memx-hd">
          <div className="memx-hd-txt">
            <span className="memx-kicker">Artifacts</span>
            <h2 className="memx-title">{a ? a.title : "What JARVIS made"}</h2>
            {a && <p className="memx-loc">{ARTIFACT_KIND[a.kind]}{a.language ? ` · ${a.language}` : ""} · {when(a.updated)}</p>}
          </div>
          <div className="memx-hd-tools">
            <button className="memx-close" onClick={close} aria-label="Close artifacts"><Icon name="close" /></button>
          </div>
        </header>

        <div className="memx-body">
          <nav className="memx-nav" aria-label="Artifacts">
            {items.map((x) => (
              <button key={x.id} className={`memx-navbtn ${a?.id === x.id ? "is-on" : ""}`}
                      aria-current={a?.id === x.id} onClick={() => pick(x.id)}>
                <span className="memx-sw" />
                <span className="memx-navl">{x.title}</span>
                <span className="memx-count">{ARTIFACT_KIND[x.kind]}</span>
              </button>
            ))}
            <p className="memx-navnote">
              {items.length ? "Ask JARVIS to change one, or edit it yourself." : "Nothing yet. Ask JARVIS to make a page, a document or some code."}
            </p>
          </nav>

          <div className="memx-main">
            {artifact?.missing && <p className="memx-empty">That one was deleted.</p>}
            {!a && !artifact?.missing && items.length > 0 && <p className="memx-empty">Pick one on the left.</p>}
            {a && (
              <>
                <div className="art-bar">
                  {a.kind === "page" && (
                    <button type="button" className="art-btn art-btn--go" onClick={() => onPreview(a.content)}>
                      <Icon name="play" size={13} />Run in browser
                    </button>
                  )}
                  {a.kind === "doc" && (
                    <button type="button" className="art-btn art-btn--go" onClick={() => onPreview(documentHtml(a.title, a.content))}>
                      <Icon name="download" size={13} />Save as PDF
                    </button>
                  )}
                  {draft === null
                    ? <button type="button" className="art-btn" onClick={() => setDraft(a.content)}><Icon name="edit" size={13} />Edit</button>
                    : <>
                        <button type="button" className="art-btn art-btn--go" onClick={save} disabled={!draft.trim() || draft === a.content}>Save</button>
                        <button type="button" className="art-btn" onClick={() => setDraft(null)}>Cancel</button>
                      </>}
                  {versions.length > 0 && (
                    <button type="button" className={`art-btn ${versionsOpen ? "is-on" : ""}`} aria-pressed={versionsOpen}
                            onClick={() => setVersionsOpen((o) => !o)}>
                      <Icon name="history" size={13} />{versions.length} earlier
                    </button>
                  )}
                  <button type="button" className={`art-btn art-btn--danger ${armed ? "is-armed" : ""}`}
                          onClick={remove} onBlur={() => setArmed(false)}>
                    <Icon name="trash" size={13} />{armed ? "Delete it?" : "Delete"}
                  </button>
                </div>

                {versionsOpen && (
                  <ul className="art-versions">
                    {versions.map((v) => (
                      <li key={v.index}>
                        <span>{v.title}</span>
                        <span className="memx-meta">{when(v.updated)}</span>
                        <button type="button" className="memx-open" onClick={() => { onCmd("restore", a.id, { index: v.index }); setVersionsOpen(false); }}>
                          Restore
                        </button>
                      </li>
                    ))}
                    <li className="memx-meta">Restoring keeps the current one here too.</li>
                  </ul>
                )}

                {draft !== null ? (
                  <textarea className="art-edit" value={draft} onChange={(e) => setDraft(e.target.value)}
                            aria-label={`Edit ${a.title}`} spellCheck={a.kind === "doc"} />
                ) : a.kind === "doc" ? (
                  <DocumentView text={a.content} onPreview={onPreview} />
                ) : (
                  <CodeBlock lang={a.kind === "page" ? "html" : a.language || ""} code={a.content} />
                )}
              </>
            )}
          </div>
        </div>
      </section>
    </div>
  );
}
