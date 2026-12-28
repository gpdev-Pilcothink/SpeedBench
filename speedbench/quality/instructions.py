"""Quality constrained answers, with independent content and presentation checks."""

from __future__ import annotations

import re

# Only complete words may be marked. Decorations do not change the semantic answer.
_TOKEN = re.compile(r"([a-zA-Z]+|\d+)|\*\*([a-zA-Z]+|\d+)\*\*|\[([a-zA-Z]+|\d+)\]")


def verify(item, text):
    """Return content and rule flags for the local checker. Never persist item verdicts."""
    rules = item["format_rules"]
    text = text.strip()
    if not text or len(text) > 8192 or not text.isascii():
        return False, {}
    quoted = len(text) >= 2 and text.startswith('"') and text.endswith('"')
    if quoted:
        text = text[1:-1].strip()
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    title, ending = rules.get("title"), rules.get("end_checker") or rules.get("postscript")
    has_title = bool(title and lines and lines[0] == title)
    if has_title:
        lines.pop(0)
    has_end = bool(ending and lines and lines[-1] == ending)
    if has_end:
        lines.pop()
    if not lines:
        return False, {}
    values, bold, brackets = [], [], []
    bullets = 0
    for line in lines:
        if line.startswith("* "):
            bullets += 1
            line = line[2:].strip()
        for part in re.split(r"\s*,\s*|\s+", line):
            found = _TOKEN.fullmatch(part)
            if not found:
                return False, {}
            values.append(found[1] or found[2] or found[3])
            if found[2]:
                bold.append(len(values))
            if found[3]:
                brackets.append(len(values))

    plain = " ".join(values)
    if (quoted and "quotation" not in rules
            or bullets and "number_bullet_lists" not in rules
            or bold and "number_highlighted_sections" not in rules
            or brackets and "number_placeholders" not in rules):
        return False, {}
    checks = {}
    for key, arg in rules.items():
        if key == "title":
            checks[key] = has_title
        elif key in ("postscript", "end_checker"):
            checks[key] = has_end
        elif key == "quotation":
            checks[key] = quoted
        elif key in ("english_capital", "english_lowercase"):
            checks[key] = plain.isupper() if key == "english_capital" else plain.islower()
        elif key == "no_comma":
            checks[key] = "," not in text
        elif key == "number_bullet_lists":
            checks[key] = len(lines) == bullets == arg
        elif key == "number_highlighted_sections":
            checks[key] = bold == arg
        elif key == "number_placeholders":
            checks[key] = brackets == arg
        else:
            raise ValueError("Unknown instruction constraint in the Quality pack.")
    content = [s.lower() for s in values] == item["target"]
    return content, checks


def passes(item, text):
    content, checks = verify(item, text)
    return content and bool(checks) and all(checks.values())
