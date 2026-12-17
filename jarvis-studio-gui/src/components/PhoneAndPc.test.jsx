import { act, create } from "react-test-renderer";
import { expect, it, vi } from "vitest";
import Settings from "./Settings";

async function render(sysInfo, onSave = vi.fn()) {
  let view;
  await act(async () => {
    view = create(<Settings initialSection="devices" sysInfo={sysInfo} onClose={vi.fn()} onSave={onSave} devices={[]} />);
  });
  return view;
}
const sw = (view, label) => view.root.findByProps({ role: "switch", "aria-label": label });
const save = (view) => view.root.findAllByType("button").find((b) => b.children.includes("Save changes"));

it("shows both phone switches on by default and saves them under devices", async () => {
  const onSave = vi.fn();
  const view = await render({}, onSave);
  expect(sw(view, "Open what my phone hands over").props.checked).toBe(true);
  expect(sw(view, "Accept files from my phone").props.checked).toBe(true);
  await act(async () => sw(view, "Accept files from my phone").props.onChange({ target: { checked: false } }));
  expect(sw(view, "Accept files from my phone").props.checked).toBe(false);
  await act(async () => save(view).props.onClick());
  expect(onSave).toHaveBeenCalledTimes(1);
  expect(onSave.mock.calls[0][0].devices).toEqual({ open_handoffs: true, accept_files: false });
  await act(async () => view.unmount());
});

it("starts from what the backend reports", async () => {
  const view = await render({ devices: { open_handoffs: false, accept_files: true } });
  expect(sw(view, "Open what my phone hands over").props.checked).toBe(false);
  expect(sw(view, "Accept files from my phone").props.checked).toBe(true);
  await act(async () => view.unmount());
});
