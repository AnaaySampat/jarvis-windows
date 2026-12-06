import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import ResponseRenderer from "./ResponseRenderer";
import { ArtifactsOverlay } from "../hud/ArtifactsOverlay";
import ChatToolActivity from "./ChatToolActivity";

describe("ResponseRenderer text", () => {
  it("draws **bold** and a pipe table instead of raw punctuation", () => {
    const html = renderToStaticMarkup(
      <ResponseRenderer text={"The **cheapest**:\n| Fruit | Price |\n|---|---|\n| Apple | $2 |"} />,
    );
    expect(html).toContain("<strong>cheapest</strong>");
    expect(html).toContain("<th>Fruit</th>");
    expect(html).toContain("<td>$2</td>");
    expect(html).not.toContain("|");
  });

  it("shows an uncertain task without a failure cross", () => {
    const html = renderToStaticMarkup(
      <ResponseRenderer text="" actions={[{ type: "browser_task", ok: false, status: "unverified", message: "The page opened; completion needs checking." }]} />,
    );
    expect(html).toContain("action-card--uncertain");
    expect(html).toContain('class="action-state">?</span>');
    expect(html).not.toContain("action-card--fail");
  });

  it("shows fenced code with Copy, and Preview only for a page when previews can open", () => {
    const reply = "Here:\n```html\n<h1>Hi</h1>\n```\nand `npm test` runs it.";
    const html = renderToStaticMarkup(<ResponseRenderer text={reply} onPreview={() => {}} />);
    expect(html).toContain('class="code-block__lang">html</span>');
    expect(html).toContain("Preview");
    expect(html).toContain("Copy");
    expect(html).toContain("&lt;h1&gt;Hi&lt;/h1&gt;");
    expect(html).toContain('<code class="md-code">npm test</code>');
    expect(renderToStaticMarkup(<ResponseRenderer text={reply} />)).not.toContain("Preview");
  });

  it("shows TeX as written until KaTeX has loaded", () => {
    const html = renderToStaticMarkup(<ResponseRenderer text="So $x^2$ grows." />);
    expect(html).toContain('<code class="math-raw">$x^2$</code>');
  });
});

describe("artifacts", () => {
  const made = { type: "artifact", ok: true, message: "Made the document \"Notes\" (artifact ab12).",
    artifact: { id: "ab12", title: "Notes", kind: "doc" } };

  it("gives a made artifact an Open button, only when the chat can open one", () => {
    const html = renderToStaticMarkup(<ResponseRenderer text="" actions={[made]} onOpenArtifact={() => {}} />);
    expect(html).toContain('class="action-artifact-kind">Document</span>');
    expect(html).toContain('class="action-artifact-title">Notes</span>');
    expect(renderToStaticMarkup(<ResponseRenderer text="" actions={[made]} />)).not.toContain("action-artifact");
    expect(renderToStaticMarkup(<ResponseRenderer text="" actions={[{ ...made, ok: false }]} onOpenArtifact={() => {}} />))
      .not.toContain("action-artifact");
  });

  it("shows a document as a document and a page as code to run", () => {
    const view = (a) => renderToStaticMarkup(
      <ArtifactsOverlay open items={[a]} artifact={a} onCmd={() => {}} onClose={() => {}} onPreview={() => {}} />);
    const doc = view({ id: "ab12", title: "Notes", kind: "doc", content: "# Cells\n\n- one", versions: [{ title: "Notes" }] });
    expect(doc).toContain("Save as PDF");
    expect(doc).toContain("<h1>Cells</h1>");
    expect(doc).toContain("1 earlier");
    expect(doc).not.toContain("Run in browser");
    const page = view({ id: "cd34", title: "Quiz", kind: "page", content: "<p>hi</p>", versions: [] });
    expect(page).toContain("Run in browser");
    expect(page).toContain("&lt;p&gt;");
    expect(page).not.toContain("earlier");
  });
});

describe("tools used", () => {
  it("lists each tool with its state and never an argument", () => {
    const html = renderToStaticMarkup(<ChatToolActivity finished rows={[
      { id: "1", tool: "open_application", title: "Open an app", input: "Inputs kept private", state: "completed", startedAt: 0, elapsedMs: 120 },
      { id: "2", tool: "delete_file", title: "Delete a file", input: "Inputs kept private", state: "failed", startedAt: 0, elapsedMs: 40 },
    ]} />);
    expect(html).toContain("Open an app");
    expect(html).toContain("Failed");
    expect(html).toContain("1 completed");
    expect(renderToStaticMarkup(<ChatToolActivity rows={[]} />)).toBe("");
  });
});
