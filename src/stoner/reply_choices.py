"""Structured questions carried by replies and displayed on the task board."""

import json

from stoner import shared


def heading():
    return shared.text("mailbox.choices_heading")


def _line(text, limit):
    if isinstance(text, str) and len(text.splitlines()) == 1:
        display = text.strip()
        if 0 < len(display) <= limit and not any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in display):
            return display
    raise ValueError(f"expected a nonempty single line of at most {limit} characters")


def validate(value):
    if not isinstance(value, dict) or value.keys() - {"question", "options", "show_on_web"}:
        raise ValueError("choices must contain question, options, and optionally show_on_web")
    question = _line(value.get("question"), 240)
    options = value.get("options")
    web = value.get("show_on_web", False)
    if not isinstance(options, list) or not 2 <= len(options) <= 8 or not isinstance(web, bool):
        raise ValueError("choices requires 2–8 options and a boolean show_on_web")
    entries = []
    for option in options:
        if not isinstance(option, dict) or option.keys() - {"label", "recommended", "impact"}:
            raise ValueError("each option requires label and may include recommended and impact")
        label = _line(option.get("label"), 80)
        recommended = option.get("recommended", False)
        if not isinstance(recommended, bool):
            raise ValueError("recommended must be a boolean")
        entry = {"label": label, "recommended": recommended}
        if "impact" in option:
            entry["impact"] = _line(option["impact"], 160)
        entries.append(entry)
    if len({entry["label"].casefold() for entry in entries}) != len(entries) or sum(e["recommended"] for e in entries) > 1:
        raise ValueError("choices requires distinct labels and at most one recommendation")
    return {"question": question, "options": entries, "show_on_web": web}


def load(raw):
    if not raw:
        return None
    try:
        return validate(json.loads(raw))
    except (ValueError, TypeError):
        return None


def for_message(conn, message_id):
    row = conn.execute("SELECT reply_choices FROM message WHERE id = ?", (message_id,)).fetchone()
    return load(row[0]) if row else None


def option_lines(choices, *, compact=False):
    for number, option in enumerate(choices["options"], 1):
        label = option["label"]
        recommendation = f" ({shared.text('mailbox.choices_recommended')})" if option.get("recommended") else ""
        impact = option.get("impact") if not compact else None
        yield f"{number}{')' if compact else '.'} {label}{recommendation}" + (f" — {impact}" if impact else "")


def display(choices):
    return "\n".join([choices["question"], *option_lines(choices)])



def append_to(body, choices):
    return f"{body}\n\n{heading()}\n{display(choices)}"
