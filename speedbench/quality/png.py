"""A self-contained Quality scorecard. Only aggregate fields reach the canvas."""

from __future__ import annotations

from datetime import datetime, timezone

from ..png import _font, _model, require_pillow
from . import COLORS, NAMES
from .results import complete, duration, parameters, percent, score


def render(run):
    image, drawing, _ = require_pillow()
    width, height, scale = 1560, 552, 2
    canvas = image.new("RGB", (width * scale, height * scale), "black")
    draw = drawing.Draw(canvas)
    left, right = 72, width - 72
    accent = COLORS[run["settings"]["difficulty"]]
    white, pale, muted = "#FFFFFF", "#D0D0D0", "#A4A4A4"
    line, track = "#323232", "#282828"
    g, full = run["summary"], complete(run)

    def points(*xy):
        return tuple(round(n * scale) for n in xy)

    def put(x, y, text, size=24, weight=500, color=white, *, end=False, room=None):
        cjk = any(ord(ch) > 0x2fff for ch in text)
        font = _font(size * scale, weight, cjk)
        if room and draw.textlength(text, font=font) > room * scale:
            size = max(24, int(size * room * scale / draw.textlength(text, font=font)))
            font = _font(size * scale, weight, cjk)
            if draw.textlength(text, font=font) > room * scale:
                while text and draw.textlength(text + "…", font=font) > room * scale:
                    text = text[:-1]
                text += "…"
        draw.text(points(x, y), text, font=font, fill=color, anchor="rs" if end else "ls")

    def rule(y, ink=line):
        draw.line(points(left, y, right, y), fill=ink, width=scale)

    for i in range(3):
        x = left + i * 16
        draw.polygon(points(x, 75, x + 13, 46, x + 23, 46, x + 10, 75), fill=white)
    put(145, 74, "SpeedBench", 32, 780)
    put(372, 72, f'QUALITY   /   V{run["pack_version"]}', 22, 650, pale)
    date = datetime.fromisoformat(run["started_at"]).astimezone(timezone.utc)
    put(right, 72, date.strftime("%Y-%m-%d   %H:%M UTC"), 22, 500, muted, end=True)
    rule(111)

    level = NAMES[run["settings"]["difficulty"]].upper()
    put(left, 198, f'{level}    /    {g["planned"]} ITEMS', 25, 700, accent)
    put(left - 2, 284, _model(run), 60, 700, room=870)
    if full:
        put(right, 287, percent(run), 118, 740, accent, end=True)
        put(right, 343, "OVERALL ACCURACY", 22, 660, muted, end=True)
        put(left, 343, f'{score(g)} correct    ·    {duration(run)}', 27, 510, pale)
        draw.rectangle(points(left, 406, right, 419), fill=track)
        if g["correct"]:
            stop = left + (right - left) * g["correct"] / g["planned"]
            draw.rectangle(points(left, 406, stop, 419), fill=accent)
    else:
        put(right, 278, "INCOMPLETE", 59, 760, accent, end=True)
        put(right, 343, f'{g["graded"]}/{g["planned"]} graded', 27, 550, pale, end=True)
        put(left, 343, f'{g["correct"]} correct    ·    {g["unavailable"]} unavailable    ·    {duration(run)}',
            27, 510, pale)
        rule(413)
    put(left, 496, parameters(run), 23, 510, pale, room=1040)
    put(right, 496, "Pack  " + run["pack_sha256"][:12], 22, 470, muted, end=True)
    return canvas.resize((width, height), image.Resampling.LANCZOS)
