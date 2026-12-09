"""The chat's "Tools used" line (the phone's ChatToolActivity, 3.1): one row per tool call
in a turn, running while it runs, then the state its actual result reports. A row never
carries the call's arguments (they can hold messages, paths, addresses): only the tool's
name, a title, and a volume level, the one input that is safe to show."""

import uuid

TITLES = {
    "web_search": "Search the web", "get_weather": "Check weather", "get_news": "Read news",
    "get_time": "Check the time", "get_day": "Check the date", "set_volume": "Set the volume",
    "system_control": "Control the PC", "power_control": "Power the PC off or on",
    "open_application": "Open an app", "close_application": "Close an app",
    "open_website": "Open a website", "open_folder": "Open a folder",
    "open_saved_file": "Open a saved file", "read_file": "Read a file", "read_pdf": "Read a PDF",
    "list_directory": "List a folder", "delete_file": "Delete a file",
    "read_clipboard": "Read the clipboard", "manage_schedule": "Manage the agenda",
    "set_reminder": "Set a reminder", "manage_routine": "Manage a routine",
    "manage_playbook": "Manage a playbook", "run_taught_task": "Run a taught task", "remember_fact": "Remember information",
    "forget_fact": "Forget information", "generate_image": "Generate an image",
    "make_qr_code": "Create a QR code", "make_artifact": "Make a page, document or code",
    "edit_artifact": "Edit a page, document or code", "take_screenshot": "Take a screenshot",
    "see_screen": "Look at the screen", "customize_screen": "Customize JARVIS",
    "control_interface": "Control JARVIS", "clear_conversation": "Clear the chat",
    "browser_task": "Run a browser task", "browser_control": "Control the browser",
    "computer_task": "Run a PC task", "computer_control": "Control the PC",
    "phone_command": "Run a phone task", "tv_control": "Control the TV",
    "control_spotify": "Control Spotify", "find_places": "Find places",
    "get_directions": "Get directions", "set_my_location": "Set location",
    "get_location": "Find the location", "get_ip": "Check the IP address",
    "internet_speed": "Test internet speed", "consult_agent": "Consult an agent",
    "read_agent_result": "Read saved results", "check_email": "Check email",
    "read_email": "Read an email", "draft_email": "Draft an email", "send_to_me": "Send it to you",
    "text_to_pdf": "Save as a PDF", "record": "Record",
}
# The model's own plumbing: the user never sees these (main._shown drops their results).
_INTERNAL = {"load_tools", "read_skill"}


def rows(calls: "list[dict]", now: float) -> "list[dict]":
    """A running row for each tool call ({"name", "args", "spec_type"}) the model made.
    `now` is in milliseconds, as the HUD's Date.now()."""
    out = []
    for c in calls:
        name = str(c.get("name") or "")
        if name in _INTERNAL:
            continue
        level = (c.get("args") or {}).get("level")
        shown = (f"Volume: {int(level)}%" if name == "set_volume" and isinstance(level, (int, float))
                 and 0 <= level <= 100 else "Inputs kept private")
        out.append({"id": uuid.uuid4().hex[:12], "tool": name, "spec_type": c.get("spec_type", ""),
                    "title": TITLES.get(name) or name.replace("_", " ").capitalize(),
                    "input": shown, "state": "running", "at": now, "startedAt": now})
    return out


def _state(r: dict) -> str:
    if r.get("needs_permission"):
        return "waiting_for_approval"
    if r.get("status") == "stopped":
        return "stopped"
    if r.get("ok"):
        return "completed"
    if r.get("status") in ("unverified", "partial"):
        return "unconfirmed"
    return "failed"


def finish(rows_: "list[dict]", results: "list[dict]", now: float) -> "list[dict]":
    """Each row's state from the result of the same type, taken in order. The dispatcher
    can merge or drop calls, so a row whose call left no result says it was not run."""
    left = list(results or [])
    out = []
    for row in rows_:
        r = next((x for x in left if str(x.get("type")) == row["spec_type"]), None)
        if r is not None:
            left.remove(r)
        state = _state(r) if r is not None else "not_run"
        out.append({**row, "state": state, "at": now,
                    "elapsedMs": round(now - row["startedAt"]),
                    "summary": str((r or {}).get("message") or "")[:200]
                               or ("The dispatcher didn't run it." if r is None else "")})
    return out
