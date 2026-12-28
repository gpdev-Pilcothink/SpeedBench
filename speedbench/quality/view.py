"""One score for the entire Quality run, including when browsing older reports."""

from __future__ import annotations

from datetime import datetime

from ..console import fit
from . import COLORS, NAMES
from .results import complete, duration, parameters, percent, score


def render(run, screen, position=None, height=None):
    width = screen.width
    summary = run["summary"]
    level = run["settings"]["difficulty"]
    rgb = ";".join(str(v) for v in COLORS[level])

    def accent(text):
        return f"\033[1;38;2;{rgb}m{text}\033[0m" if screen.color else text

    def pair(left, right):
        return fit(left, width - len(right) - 1).ljust(width - len(right)) + right

    date = datetime.fromisoformat(run["started_at"]).astimezone().strftime("%Y-%m-%d %H:%M")
    heading = f'/// SPEEDBENCH  QUALITY v{run["pack_version"]}'
    pos = position or ""
    workload = f'{NAMES[level].upper()}   {summary["planned"]} tasks'
    if width < 64:
        workload = f'{NAMES[level].upper()}  {summary["planned"]}  C{run["settings"].get("concurrency", 1)}'
    header = [accent(pair(heading, pos if width < 53 else f"{pos}   {date}")),
              screen.ink(fit(run["model"], width), "title"),
              pair(workload, duration(run)),
              screen.rule()]
    if complete(run):
        filled = round(width * summary["correct"] / summary["planned"])
        label = "OVERALL ACCURACY" if width < 43 else f"OVERALL ACCURACY    {score(summary)} correct"
        body = [accent(pair(label, percent(run))),
                accent("█" * filled) + screen.ink("░" * (width - filled), "track")]
        if width < 43:
            body.append(f"{score(summary)} correct")
    else:
        body = [accent(pair("INCOMPLETE", f'{summary["graded"]}/{summary["planned"]} graded')),
                f'{summary["correct"]} correct   {summary["unavailable"]} unavailable']
        if run["errors"]:
            body.append(fit("  ".join(f"{k} x {v}" for k, v in run["errors"].items()), width))

    footer = [screen.rule()]
    if width >= 64:
        footer.append(screen.ink(fit(parameters(run), width), "muted"))
    if height:
        nav = "←→ History   P PNG   N Speed   E Quality   Q Quit" if width >= 50 else "←→  P PNG  N Speed  E Eval  Q"
        footer.append(accent(fit(nav, width)))
        space = height - len(header) - len(body) - len(footer)
        if space < 0:
            # On very short terminals keep the score and keys visible.
            essentials = [header[1], header[2], *body, footer[-1]]
            return "\n".join(essentials[-max(1, height):])
        pad = min(2, space // 2)
        body = [""] * pad + body + [""] * pad
        footer = [""] * (space - 2 * pad) + footer
    return "\n".join(header + body + footer)
