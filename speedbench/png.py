"""Offline, shareable rendering of a saved benchmark. No remote fonts or assets."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile

from .checks import check_band, score_text
from .report import display_name, is_estimate, metric_average
from .workloads import WORKLOADS


def require_pillow():
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:
        raise ValueError("PNG export needs Pillow. Install with python -m pip install Pillow") from exc
    return Image, ImageDraw, ImageFont


@lru_cache(maxsize=32)
def _font(size, weight, cjk=False):
    """Load the same variable font on every platform, including offline exports."""
    _, _, fonts = require_pillow()
    filename = "NotoSansKR.ttf" if cjk else "NotoSans.ttf"
    face = fonts.truetype(str(Path(__file__).with_name("fonts") / filename), size)
    face.set_variation_by_axes([weight] if cjk else [weight, 100])
    return face


def _value(value, decimals=2):
    return "N/A" if value is None else f"{value:,.{decimals}f}"


def _model(run):
    # Never include labels, endpoint fields, prompts, or source file names.
    name = display_name(run.get("model") or "")
    if re.search(r"[@?=#:\\]|\blocalhost\b|(?:^|/)users/|(?:^|/)home/", name, re.I):
        return "Model"
    return name[:180] or "Model"


def _workload_name(name):
    if name == "json":
        return "JSON"
    return name.capitalize() if name in (*WORKLOADS, "hard") else "Custom"


def _rates(group, key):
    stats = group["stats"].get(key, {})
    value, deviation = stats.get("mean"), stats.get("stdev")
    estimate = "prefill" in key or (key == "decode_tps" and is_estimate(group))
    prefix = "~" if estimate and value is not None else ""
    return prefix + _value(value), ("± " + _value(deviation) if deviation is not None else "")


def _level_panels(groups, levels):
    """Place up to three concurrency levels side by side, preserving CLI order."""
    names = list(dict.fromkeys(group["workload"] for group in groups))
    by_level = {c: {} for c in levels}
    for group in groups:
        by_level[group["concurrency"]][group["workload"]] = group
    columns = [(c, [by_level[c].get(name) for name in names]) for c in levels if by_level[c]]
    n = (len(columns) + 2) // 3
    return [columns[i * len(columns) // n:(i + 1) * len(columns) // n] for i in range(n)]


def _render(run):
    if run.get("kind") == "quality":
        from .quality.png import render
        return render(run)
    image, drawing, _ = require_pillow()
    groups, settings = run["groups"], run["settings"]
    concurrent = any("concurrent_decode_tps" in g["stats"] for g in groups)
    width, margin, top = 1640, 64, 256
    row_height = 133 if concurrent else 100
    bottom = top + row_height * len(groups)
    height = bottom + 282
    levels = settings.get("concurrency", 1)
    panels = _level_panels(groups, levels) if isinstance(levels, list) else []
    if panels:
        row_height = 184
        panel_height = 98 + len(panels[0][0][1]) * row_height + 168
        bottom = 187 + panel_height * len(panels)
        height = bottom + 80
    if not groups:
        bottom, height = 187, 227
    checks = run.get("checks")
    checks_height = 128 if checks else 0
    height += checks_height
    right = width - margin
    # Keep monochrome reports for skipped and historical runs.
    def gray(value):
        return (value, value, value) if checks else value

    paper, panel, rule, track = map(gray, (0, 23, 54, 68))
    ink, secondary, muted = map(gray, (255, 192, 157))
    scale = 2
    canvas = image.new("RGB" if checks else "L", (width * scale, height * scale), paper)
    draw = drawing.Draw(canvas)

    def coords(*points):
        return tuple(round(v * scale) for v in points)

    def put(x, baseline, value, size, weight=500, color=ink, *, align="left", limit=None):
        text = str(value)
        cjk = any(ord(c) > 0x2fff for c in text)
        face = _font(size * scale, weight, cjk)
        if limit:
            length = draw.textlength(text, font=face) / scale
            if length > limit:
                size = max(16, int(size * limit / length))
                face = _font(size * scale, weight, cjk)
                if draw.textlength(text, font=face) > limit * scale:
                    while text and draw.textlength(text + "…", font=face) > limit * scale:
                        text = text[:-1]
                    text += "…"
        draw.text(coords(x, baseline), text, fill=color, font=face,
                  anchor="rs" if align == "right" else "ls")

    def divider(y, color=rule, thickness=1):
        draw.line(coords(margin, y, right, y), fill=color, width=thickness * scale)

    def mean(g, key):
        return g["stats"].get(key, {}).get("mean")

    def rate(group, key, x, y, span, high):
        value = mean(group, key)
        deviation = group["stats"].get(key, {}).get("stdev")
        estimated = key == "prefill_estimate_tps" or is_estimate(group)
        marker = "~" if estimated and value is not None else ""
        put(x, y + 48, marker + _value(value), 30, 670, ink if value is not None else muted,
            limit=span * .6 if deviation is not None else span)
        if deviation is not None:
            put(x + span, y + 48, "± " + _value(deviation), 21, 450, secondary, align="right", limit=span * .38)
        if len(groups) > 1:
            draw.rectangle(coords(x, y + 66, x + span, y + 72), fill=track)
            if value and high:
                draw.rectangle(coords(x, y + 66, x + span * value / high, y + 72), fill=ink)

    total = sum(g["requests"] for g in groups)
    ok = sum(g["success"] for g in groups)
    date = datetime.fromisoformat(run["started_at"].replace("Z", "+00:00")).astimezone(timezone.utc)
    # Upper margin, wordmark and model name.
    for i in range(3):
        x = margin + 17 * i
        draw.polygon(coords(x, 65, x + 13, 36, x + 23, 36, x + 10, 65), fill=ink)
    put(137, 63, "SpeedBench", 31, 780)
    mode = {"standard": "Standard", "hard": "Hard"}.get(settings.get("mode"), "Saved run")
    if groups:
        mode += "   ·   Concurrency comparison" if panels else f"   ·   C{levels}"
    if run.get("interrupted"):
        mode += "   ·   PARTIAL"
    draw.line(coords(350, 37, 350, 66), fill=track, width=scale)
    put(373, 61, mode, 22, 520, secondary, limit=850)
    put(right, 61, date.strftime("%Y-%m-%d    %H:%M UTC"), 22, 470, secondary, align="right")
    put(margin - 2, 150, _model(run), 54, 700, limit=1180)
    status = f"{ok} / {total}  successful"
    if run.get("interrupted"):
        status = (f'{ok} / {run.get("planned_requests", total)}  planned OK'
                  if groups else f'{checks["total"]} / 12  checked')
    put(right, 146, status, 24, 560, align="right", limit=285)
    divider(187, ink, 2)

    if checks:
        # One strip per run, regardless of the number of workloads and levels.
        band = check_band(checks)
        accent = band.rgb
        shade = tuple(round(channel * .10) for channel in accent)
        draw.rectangle(coords(margin, bottom, right, bottom + checks_height), fill=shade)
        draw.rectangle(coords(margin, bottom, margin + 6, bottom + checks_height), fill=accent)
        put(margin + 26, bottom + 48, "Fixed checks", 25, 680, accent)
        summary = band.label
        if checks["unavailable"]:
            summary += f' · {checks["unavailable"]} unavailable'
        elif checks["invalid"] and band.key != "danger":
            summary += f' · {checks["invalid"]} invalid'
        put(margin + 26, bottom + 91, summary, 19, 590, accent, limit=306)
        left = margin + 352
        step = (right - left) / (len(checks["tasks"]) + 1)
        for i, task in enumerate([*checks["tasks"], checks]):
            x = left + i * step
            draw.line(coords(x, bottom + 23, x, bottom + 104), fill=rule, width=scale)
            put(x + 23, bottom + 44, task.get("name", "Total passed"), 20, 560, secondary, limit=step - 36)
            put(x + 23, bottom + 94, score_text(task), 34, 680, accent if task is checks else ink, limit=step - 36)
        divider(bottom + checks_height)
    if not groups:
        return canvas.resize((width, height), image.Resampling.LANCZOS)
    legend = bottom + checks_height
    method = {"generation_ttfr_v1": "Warmup-adjusted TTFR", "raw_ttfr": "Raw TTFR",
              "generation_ttft_v1": "Warmup-adjusted TTFT"}.get(settings.get("prefill_method"), "Raw TTFT")
    put(margin, legend + 41, "~  Estimated     ±  Sample standard deviation     N/A  Unavailable", 18, 460, secondary)
    seed = settings.get("seed")
    note = f"Prefill   {method}"
    if type(seed) is int:
        note += f"     ·     Seed {seed}"
    put(right, legend + 41, note, 18, 460, secondary, align="right", limit=710)

    if panels:
        # One column per level. Columns in successive panels use the same bar scales.
        keys = ("decode_tps", "prefill_estimate_tps", "concurrent_decode_tps", "concurrent_prefill_tps")
        peaks = {k: max(mean(g, k) or 0 for g in groups) for k in keys[:2]}
        start = margin + 224
        for block, columns in enumerate(panels):
            y0 = 187 + block * panel_height
            step = (right - start) / len(columns)
            cell = step / 2 - 30
            divider(y0, ink, 2)
            put(margin, y0 + 44, "Workload", 23, 640)
            put(margin, y0 + 77, "Rates in tok/s", 18, 440, muted)
            for i, name in enumerate(dict.fromkeys(g["workload"] for g in groups)):
                y = y0 + 98 + i * row_height
                divider(y)
                put(margin, y + 37, _workload_name(name), 26, 680)
                put(margin, y + 79, "Per request", 19, 500, secondary)
                put(margin, y + 126, "Concurrent", 19, 500, secondary)
                put(margin, y + 163, "TTFT / Total / Thinking", 17, 450, muted, limit=213)
            footer = y0 + panel_height - 168
            draw.rectangle(coords(margin, footer, right, footer + 144), fill=panel)
            put(margin + 16, footer + 35, "Average", 24, 670)
            put(margin + 16, footer + 78, "Per request", 19, 500, secondary)
            put(margin + 16, footer + 121, "Concurrent", 19, 500, secondary)
            for j, (level, series) in enumerate(columns):
                left = start + j * step + 16
                edge = left + step - 30
                if j:
                    draw.line(coords(left - 16, y0 + 16, left - 16, footer + 130), fill=rule, width=scale)
                put(left, y0 + 44, f"C{level}", 30, 720, limit=step / 2)
                available = [g for g in series if g is not None]
                done, planned = sum(g["success"] for g in available), sum(g["requests"] for g in available)
                put(edge, y0 + 43, f"{done}/{planned} OK", 19, 500, secondary, align="right", limit=step / 2 - 32)
                put(left, y0 + 77, "Decode", 19, 580)
                put(left + step / 2, y0 + 77, "Prefill  ~", 19, 580)
                for i, group in enumerate(series):
                    y = y0 + 98 + i * row_height
                    if group is None:
                        put(left, y + 94, "—", 22, 540, muted)
                        continue
                    if group.get("data_error"):
                        put(left, y + 94, "Insufficient Data", 22, 540, muted, limit=step - 32)
                        continue
                    actual = f'{_value(mean(group, "prompt_tokens"), 1)} in  ·  {_value(mean(group, "completion_tokens"), 1)} out'
                    put(left, y + 35, actual, 17, 450, secondary, limit=step - 145)
                    put(edge, y + 35, f'{group["success"]}/{group["requests"]} OK', 17, 450, muted,
                        align="right", limit=100)
                    for k, key in enumerate(keys):
                        x = left + (k % 2) * step / 2
                        line = y + (79 if k < 2 else 126)
                        value, deviation = _rates(group, key)
                        if k >= 2 and level == 1:
                            value = "—"
                        color = ink if mean(group, key) is not None else muted
                        put(x, line, value, 24, 640, color, limit=cell * .59 if deviation else cell)
                        if deviation:
                            put(x + cell, line, deviation, 17, 440, secondary, align="right", limit=cell * .39)
                        if k < 2:
                            draw.rectangle(coords(x, y + 91, x + cell, y + 95), fill=track)
                            if mean(group, key) and peaks[key]:
                                draw.rectangle(coords(x, y + 91, x + cell * mean(group, key) / peaks[key], y + 95),
                                               fill=ink)
                    usage = group.get("thinking")
                    thinking = f'{usage["percent"]:.1f}%' if usage else "N/A"
                    put(left, y + 163, f'{_value(mean(group, "ttft_ms"), 1)} ms', 17, 470, secondary, limit=step * .30)
                    put(left + step * .34, y + 163, f'{_value(group["output_tps"])} tok/s', 17, 470, secondary,
                        limit=step * .36)
                    put(edge, y + 163, thinking, 17, 470, secondary, align="right", limit=step * .20)
                for k, key in enumerate(keys):
                    x = left + (k % 2) * step / 2
                    if k < 2:
                        put(x, footer + 35, f"C{level}   {'Decode' if k == 0 else 'Prefill'}", 18, 540, secondary,
                            limit=cell)
                    avg, count = metric_average(available, key)
                    estimated = "prefill" in key or (key == "decode_tps" and any(is_estimate(g) for g in available))
                    marker = "~" if estimated and count else ""
                    label = "—" if level == 1 and k >= 2 else marker + _value(avg)
                    line = footer + (78 if k < 2 else 121)
                    put(x, line, label, 26, 670, ink if count else muted, limit=cell * .70)
                    if count:
                        put(x + cell, line, f"n={count}", 16, 450, muted, align="right", limit=cell * .27)
        return canvas.resize((width, height), image.Resampling.LANCZOS)

    put(margin, 232, "Workload", 22, 640)
    for x, title, offset in ((347, "Decode", 97), (698, "Prefill", 81)):
        put(x, 232, title, 22, 640)
        put(x + offset, 232, "tok/s", 19, 450, muted)
    for x, title in ((1194, "TTFT  (ms)"), (1400, "Total  (tok/s)"), (right, "Thinking")):
        put(x, 232, title, 21, 610, align="right")

    peaks = {k: max((mean(g, k) or 0 for g in groups), default=0)
             for k in ("decode_tps", "prefill_estimate_tps")}
    for i, group in enumerate(groups):
        y = top + row_height * i
        divider(y)
        title = _workload_name(group["workload"])
        put(margin, y + 44, title, 26, 630, limit=171)
        if group.get("data_error"):
            put(347, y + 56, "Insufficient Data", 24, 540, muted)
            continue
        put(302, y + 43, f'{group["success"]}/{group["requests"]}', 18, 490, muted, align="right", limit=66)
        actual = f'{_value(mean(group, "prompt_tokens"), 1)} in  /  {_value(mean(group, "completion_tokens"), 1)} out'
        put(margin, y + 74, actual, 18, 440, secondary, limit=241)
        rate(group, "decode_tps", 347, y, 290, peaks["decode_tps"])
        rate(group, "prefill_estimate_tps", 698, y, 298, peaks["prefill_estimate_tps"])
        for x, value, span in ((1194, mean(group, "ttft_ms"), 160), (1400, group["output_tps"], 166)):
            put(x, y + 58, _value(value), 26, 530, ink if value is not None else muted, align="right", limit=span)
        usage = group.get("thinking")
        share = f'{usage["percent"]:.1f}%' if usage else "N/A"
        put(right, y + 58, share, 25, 530, ink if usage else muted, align="right", limit=140)
        if concurrent:
            for x, kind in ((347, "decode"), (965, "prefill")):
                key = f"concurrent_{kind}"
                if key + "_tps" not in group["stats"]:
                    continue
                rounds = group.get(key + "_rounds", [])
                stats = group["stats"][key + "_tps"]
                value, spread = _rates(group, key + "_tps")
                put(x, y + 111, f'Concurrent {kind.capitalize()}   {value} {spread} tok/s   ·   {stats["count"]}/{len(rounds)} rounds',
                    18, 500, secondary, limit=595)

    divider(bottom, ink, 2)

    # The two averages form a single end band. Their weights are independent.
    y = legend + 72
    draw.rectangle(coords(margin, y, right, height - 40), fill=panel)
    draw.line(coords(width / 2, y + 32, width / 2, height - 72), fill=track, width=scale)
    for left, key, title in ((margin, "decode_tps", "Average Decode"),
                             (width // 2, "prefill_estimate_tps", "Average Prefill")):
        avg, used = metric_average(groups, key)
        estimate = key == "prefill_estimate_tps" or any(is_estimate(g) for g in groups if mean(g, key) is not None)
        marker = "~" if estimate and avg is not None else ""
        put(left + 38, y + 54, title, 24, 550, ink)
        put(left + 716, y + 54, f"{used}/{total} valid requests", 18, 450, secondary, align="right", limit=330)
        put(left + 36, y + 131, marker + _value(avg), 57, 660, ink, limit=555)
        if used:
            put(left + 716, y + 129, "tok/s", 25, 480, secondary, align="right")
    return canvas.resize((width, height), image.Resampling.LANCZOS)


def export_png(run, path: Path) -> Path:
    """Replace the generated image atomically, leaving saved measurements alone."""
    directory = path if path.is_dir() else path.parent
    name = "summary.png" if path.is_dir() or path.name == "report.json" else path.stem + ".png"
    target = directory / name
    canvas = _render(run)
    with NamedTemporaryFile(dir=directory, suffix=".png", delete=False) as file:
        tmp = Path(file.name)
    try:
        canvas.save(tmp, format="PNG")
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)
    return target
