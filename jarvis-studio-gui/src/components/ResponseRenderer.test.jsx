import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import ResponseRenderer from "./ResponseRenderer";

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
