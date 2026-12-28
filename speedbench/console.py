"""Terminal-only results viewer. Reading a saved run never contacts the endpoint."""

from __future__ import annotations

import os
import shutil
import sys
import unicodedata
from contextlib import contextmanager
from datetime import datetime

from . import storage_root
from .checks import CHECK_BANDS, check_band, score_text
from .report import (CONCURRENT_LABEL, CONCURRENT_PREFILL_LABEL, cache_percent, condition,
                     group_concurrency, is_estimate, load_run, metric_average, model_title,
                     overall_output_tps, rate_label)


def run_metrics(run):
    metrics = [
        ("Decode", "decode_tps", "tok/s"),
        ("Prefill", "prefill_estimate_tps", "tok/s"),
        ("TTFT", "ttft_ms", "ms"),
        ("Total", "output_tps", "tok/s"),
    ]
    if any("concurrent_decode_tps" in group["stats"] for group in run["groups"]):
        metrics.append(("Concurrent Decode", "concurrent_decode_tps", "tok/s"))
    if any("concurrent_prefill_tps" in group["stats"] for group in run["groups"]):
        metrics.append(("Concurrent Prefill", "concurrent_prefill_tps", "tok/s"))
    return metrics


COLORS = {
    "title": "1;97", "muted": "38;2;149;164;184", "accent": "1;38;2;77;224;215",
    "ok": "1;92", "warn": "93", "selected": "1;30;106", "blue": "38;2;117;145;255",
    "track": "38;2;57;70;90",
    **{"check_" + band.key: "1;38;2;" + ";".join(map(str, band.rgb)) for band in CHECK_BANDS.values()},
}


def terminal_width():
    return min(106, max(32, shutil.get_terminal_size().columns - 2))


def fit(text, width):
    """Fit a model name or label by terminal cells, including wide Korean characters."""
    used = 0
    for position, char in enumerate(text):
        used += 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
        if used > width:
            return text[:max(0, position - 1)] + "…"
    return text


def number(value, digits=2):
    return f"{value:,.{digits}f}" if value is not None else "N/A"


def metric_value(group, key):
    if key == "output_tps":
        return group["output_tps"]
    return group["stats"].get(key, {}).get("mean")


def metric_text(group, key, *, spread=False):
    value = metric_value(group, key)
    text = number(value)
    if value is not None and (key in ("input_ttft_tps", "prefill_estimate_tps", "concurrent_prefill_tps")
                              or (key in ("decode_tps", "tpot_ms") and is_estimate(group))):
        text = "~" + text
    deviation = group["stats"].get(key, {}).get("stdev")
    if spread and deviation is not None:
        text += " ± " + number(deviation)
    return text


def history():
    paths = (storage_root() / "runs").glob("*/report.json")
    return sorted(paths, key=lambda p: p.stat().st_mtime_ns, reverse=True)


def workload_label(run, group):
    name = group["workload"].upper()
    if isinstance(run["settings"]["concurrency"], list):
        return f"C{group['concurrency']} {name}"
    return name


def overall_values(groups, level, metrics):
    """Format one level without using the current chart selection."""
    values = []
    for _, key, unit in metrics:
        if key.startswith("concurrent_") and level == 1:
            values.append(("—", ""))
            continue
        if key == "output_tps":
            value = overall_output_tps(groups)
        else:
            value, _ = metric_average(groups, key)
        estimated = "prefill" in key or (key == "decode_tps" and any(
            is_estimate(g) and g["stats"].get(key, {}).get("count") for g in groups))
        prefix = "~" if estimated and value is not None else ""
        values.append((prefix + number(value), " " + unit if value is not None else ""))
    return values


class Screen:
    def __init__(self, width, color=False):
        self.width = width
        self.color = color

    def ink(self, text, style):
        if self.color:
            return f"\033[{COLORS[style]}m{text}\033[0m"
        return text

    def rule(self):
        return self.ink("─" * self.width, "muted")

    def check_lines(self, checks):
        """Share the same result text between the preflight and pinned footer."""
        band = check_band(checks)
        style = "check_" + band.key
        labels = ["FIXED CHECKS  " + score_text(checks), band.label]
        labels.extend(f'{t["name"]} {score_text(t)}' for t in checks["tasks"])
        if checks["invalid"]:
            labels.append(f'{checks["invalid"]} invalid')
        lines, line = [], ""
        for label in labels:
            joined = line + "  " + label if line else label
            if len(joined) > self.width and line:
                lines.append(self.ink(fit(line, self.width), style))
                line = label
            else:
                line = joined
        return [*lines, self.ink(fit(line, self.width), style)]

    def footer(self, run):
        lines = []
        if checks := run.get("checks"):
            lines = [*self.check_lines(checks), self.rule()]
        return lines + self.overall(run) if run.get("groups") else lines

    def metric_tabs(self, metrics, selected):
        """Keep the original numbered metrics visible on typical CMD widths."""
        unit = metrics[selected][2]
        titles = [title for title, _, _ in metrics]
        for names in (titles, ["Decode", "Prefill", "TTFT", "Total", "C.Dec", "C.Pre"],
                      ["Dec", "Pre", "TTFT", "Total", "CD", "CP"]):
            labels = [f"{i + 1} {title}" for i, title in enumerate(names[:len(metrics)])]
            if sum(len(label) + 3 for label in labels) + len(unit) + 2 > self.width:
                continue
            tabs = []
            for i, label in enumerate(labels):
                if i == selected:
                    tabs.append(self.ink(f" {label} ", "selected") if self.color else f"[{label}]")
                else:
                    tabs.append(f" {label} ")
            return " ".join(tabs) + self.ink(f"   {unit}", "muted")
        return fit(f" {selected + 1}/{len(metrics)}  {titles[selected]} ({unit})", self.width)

    def _short_frame(self, run, active, key, name, height, averages):
        """Keep averages on-screen even with checks, many levels or a short window."""
        height = max(1, height)
        if len(averages) > height - 3:
            averages = self.overall(run)
            if run.get("checks") and len(averages) <= height - 4:
                score = run["checks"]
                band = check_band(score)
                label = f'FIXED CHECKS  {score_text(score)}  {band.label}'
                averages.insert(0, self.ink(fit(label, self.width), "check_" + band.key))
        if len(averages) > height - 2:
            # Preserve at least the two main rates. A full report still lists
            # every metric and level when a terminal physically cannot fit them.
            levels = {}
            for group in run["groups"]:
                levels.setdefault(group_concurrency(run, group), []).append(group)
            averages = [self.ink(fit("OVERALL AVG · tok/s", self.width), "accent")]
            for level, groups in levels.items():
                dec, pre = overall_values(groups, level, run_metrics(run)[:2])
                label = f"C{level} Decode {dec[0]}  Prefill {pre[0]}"
                if len(label) > self.width:
                    label = f"C{level} D {dec[0]}  P {pre[0]}"
                averages.append(self.ink(fit(label, self.width), "title"))
        if len(averages) >= height:
            return "\n".join(averages[:height])
        remaining = height - len(averages) - 1
        groups = run["groups"]
        selected = groups.index(active)
        lines = []
        if remaining >= 3:
            lines.append(self.ink(fit(model_title(run), self.width), "title"))
        if remaining >= 4:
            lines.append(self.ink(fit(f"{name}  ·  {'ms' if key == 'ttft_ms' else 'tok/s'}", self.width), "muted"))
        space = remaining - len(lines) - int(remaining >= 3)
        start = max(0, min(selected - space // 2, len(groups) - space))
        for i in range(start, min(len(groups), start + space)):
            value = metric_text(groups[i], key, spread=self.width >= 56)
            label = ("› " if i == selected else "  ") + workload_label(run, groups[i])
            caption = label + value.rjust(max(len(value) + 1, self.width - len(label)))
            lines.append(self.ink(fit(caption, self.width), "accent" if i == selected else "title"))
        lines.extend([""] * max(0, remaining - len(lines) - 1))
        if len(lines) < remaining:
            lines.append(self.rule())
        lines.extend(averages)
        lines.append(self.ink(fit("↑↓ Select  P PNG  N New  Q Quit", self.width), "accent"))
        return "\n".join(lines)

    def overall(self, run):
        """Keep every workload in the footer, including rows outside the viewport."""
        levels = {}
        for group in run["groups"]:
            levels.setdefault(group_concurrency(run, group), []).append(group)
        metrics = run_metrics(run)
        data = [(f"C{level}", overall_values(groups, level, metrics)) for level, groups in levels.items()]
        titles = [name for name, _, _ in metrics]
        for compact in (False, True):
            headings = ["C" if compact else "OVERALL AVG"] + [
                title.replace("Concurrent ", "Conc. ") if compact else title for title in titles]
            rows = [[level] + [v if compact else v + unit for v, unit in values] for level, values in data]
            sizes = [max(map(len, column)) for column in zip(headings, *rows)]
            remaining = self.width - sum(sizes)
            if remaining < len(titles):
                continue
            gap, extra = divmod(remaining, len(titles))
            widths = [n + gap + (i < extra) for i, n in enumerate(sizes[1:])]

            def align(row):
                return row[0].ljust(sizes[0]) + "".join(s.rjust(w) for s, w in zip(row[1:], widths))

            result = [self.ink("OVERALL AVG · tok/s, TTFT in ms", "accent")] if compact else []
            result.append(self.ink(align(headings), "muted" if compact else "accent"))
            return result + [self.ink(align(row), "title") for row in rows]

        # Narrow terminals use a vertical list with a column per level.
        lines = [self.ink("OVERALL AVG · tok/s, TTFT in ms", "accent")]
        labels = ["Decode", "Prefill", "TTFT", "Total", "Conc. Dec", "Conc. Pre"]
        per_line = max(1, (self.width - 10) // 7)
        for start in range(0, len(data), per_line):
            block = data[start:start + per_line]
            width = (self.width - 10) // len(block)
            lines.append(self.ink(" " * 10 + "".join(c.rjust(width) for c, _ in block), "muted"))
            for i, label in enumerate(labels[:len(metrics)]):
                values = ""
                for _, row in block:
                    v = row[i][0]
                    if len(v) >= width:
                        v = v.replace(",", "")
                    if len(v) >= width:
                        marker = "~" if v.startswith("~") else ""
                        n = float(v.removeprefix("~"))
                        v = marker + f"{n:.0f}"
                        if len(v) >= width:
                            v = marker + f"{n / 1000:.0f}k"
                    values += v.rjust(width)
                lines.append(self.ink(label.ljust(10) + values, "title"))
        return lines

    def header(self, run, run_number=None):
        stamp = datetime.fromisoformat(run["started_at"].replace("Z", "+00:00")).astimezone()
        settings = run["settings"]
        ok = sum(g["success"] for g in run["groups"])
        count = sum(g["requests"] for g in run["groups"])
        title = "/// SPEEDBENCH"
        if run.get("interrupted"):
            title += "  PARTIAL"
        if settings.get("mode") == "hard":
            title += "  HARD"
        right = stamp.strftime("%Y-%m-%d %H:%M" if self.width >= 45 else "%H:%M")
        if run_number and self.width >= 60:
            right = f"{run_number}   {right}"
        line = self.ink(title, "accent") + self.ink(right.rjust(self.width - len(title)), "muted")
        skipped = sum(bool(g.get("data_error")) for g in run["groups"])
        status = f"{ok}/{count} OK" if count else "No measurements"
        if run.get("interrupted") and run.get("planned_requests"):
            status = f'{ok}/{run["planned_requests"]} planned OK'
        if skipped and self.width >= 60:
            status += f" · {skipped} skipped"
        name = fit(model_title(run), self.width - len(status) - 3)
        name_width = sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in name)
        model = self.ink(name, "title") + " " * (self.width - len(status) - name_width)
        model += self.ink(status, "ok" if count == ok and not skipped else "warn")
        temp = settings.get("temperature")
        sampling = "server" if temp is None else f"{temp:g}"
        length_mode = "fixed" if settings.get("exact_tg") else "max"
        rounds = settings.get("requests") if not run["groups"] or "rounds" in run["groups"][0] else None
        if rounds is not None:
            levels = settings["concurrency"]
            widths = "/".join(f"C{c}" for c in levels) if isinstance(levels, list) else f"C{levels}"
            plan = f"{rounds} round{'s' if rounds != 1 else ''} x {widths}"
        else:
            # Older reports configured a total request count with a rolling pool.
            plan = f"{settings['requests']} requests · C{settings['concurrency']}"
        warmup = f"{settings['warmup']} warmup"
        if "load_warmup_rounds" in settings:
            warmup = f"{settings['warmup']} probes + {settings['load_warmup_rounds']} load"
        setup = (f"{settings['input_tokens']:,} in · {settings['max_output_tokens']:,} {length_mode} out · "
                 f"{plan} · {warmup} · T {sampling}")
        usage = [g.get("thinking") for g in run["groups"] if g["success"]]
        if len(run["groups"]) > 1:
            share = "Thinking N/A"
            if usage and all(usage):
                total = sum(item["completion_tokens"] for item in usage)
                reasoning = sum(item["reasoning_tokens"] for item in usage)
                share = f"Thinking {100 * reasoning / total:.1f}%"
            if len(setup) + len(share) + 2 <= self.width:
                setup += share.rjust(self.width - len(setup))
        return [line, model, self.ink(fit(setup, self.width), "muted"), self.rule()]

    def workload_title(self, run, group):
        title = f"{workload_label(run, group)}   {group['success']}/{group['requests']}"
        usage = group.get("thinking")
        share = f"{usage['percent']:.1f}%" if usage else "N/A"
        detail = f"Thinking {share}"
        if usage:
            counts = f"  ({usage['reasoning_tokens']:,}/{usage['completion_tokens']:,} tok)"
            if len(title) + len(detail) + len(counts) + 2 <= self.width:
                detail += counts
        title = fit(title, self.width - len(detail) - 1)
        return self.ink(title, "accent") + self.ink(detail.rjust(self.width - len(title)), "title")

    def details(self, group, *, compact=False, selected_metric=None, preferred_lines=None):
        if group.get("data_error"):
            return [self.ink(fit("  " + group["data_error"], self.width), "warn")]
        stats = group["stats"]
        decode_label = rate_label("Decode", "decode_tps", [group])
        prefill_label = rate_label("Prefill", "prefill_estimate_tps", [group])
        prefill = metric_text(group, "prefill_estimate_tps")
        speed = prefill + " tok/s" if prefill != "N/A" else prefill
        lines, optional = [], []
        if self.width >= 74:
            span = self.width // 3
            headings = ("  " + decode_label).ljust(span) + ("  " + prefill_label).ljust(span) + "  TTFT"
            values = ("  " + metric_text(group, "decode_tps") + " tok/s").ljust(span)
            values += ("  " + speed).ljust(span) + "  " + metric_text(group, "ttft_ms") + " ms"
            lines.extend([self.ink(headings, "muted"), self.ink(values, "title")])
        else:
            lines.extend([fit(f"  {decode_label:<19} {metric_text(group, 'decode_tps')} tok/s", self.width),
                          fit(f"  {prefill_label:<19} {speed}", self.width),
                          fit(f"  {'TTFT':<19} {metric_text(group, 'ttft_ms')} ms", self.width)])
        load = group.get("load_warmup")
        if load and load["success"] < load["requests"]:
            lines.append(self.ink(fit(f"  Load warmup incomplete · {load['success']}/{load['requests']} OK",
                                      self.width), "warn"))
        if rejected := group.get("input_rejections"):
            required = group.get("required_input")
            reason = (f"server did not confirm {required:,} input tokens" if required is not None
                      else "server counts exceeded the context limit")
            lines.append(self.ink(fit(f"  Excluded {rejected} · {reason}", self.width), "warn"))
        baseline = group.get("prefill_baseline", {})
        clock = "TTFR" if "ttfr_ms" in baseline else "TTFT"
        if baseline.get("target"):
            valid = baseline["valid"]
            target = baseline["target"]
            count = stats["prefill_estimate_tps"]["count"]
            if valid < target:
                status = f"  Warmup {valid}/{target} valid in {baseline['attempts']} attempts"
            else:
                ms = baseline.get("ttfr_ms", baseline.get("ttft_ms"))
                status = f"  {clock} baseline {number(ms)} ms · {valid}/{target} valid"
                if baseline["attempts"] > target:
                    status += f" in {baseline['attempts']} attempts"
                if count < group["success"]:
                    status += f" · Prefill {count}/{group['success']}"
            if selected_metric in (None, "prefill_estimate_tps", "concurrent_prefill_tps") or count < group["success"]:
                lines.append(self.ink(fit(status, self.width), "warn" if count < group["success"] else "muted"))
                if stats["input_ttft_tps"]["count"]:
                    raw = number(stats["input_ttft_tps"]["mean"])
                    detail = f"  Raw TTFT rate {raw} tok/s"
                    if count:
                        tokens = number(stats["prefill_delta_tokens"]["mean"], 1)
                        ms = number(stats["prefill_delta_ms"]["mean"], 2)
                        detail += f" · Adjusted {tokens} tok in {ms} ms"
                    lines.append(self.ink(fit(detail, self.width), "muted"))
                reasons = {"warmup_incomplete": "Too few valid warmups", "input_too_short": "Input too short",
                           "incompatible_counts": "Input counts unavailable or incompatible",
                           "nonpositive_time": f"{clock} at or below baseline", "unstable_time": "High warmup jitter"}
                issues = group.get("prefill_issues", [])
                if issues:
                    explanation = ", ".join(reasons.get(key, key) for key in issues)
                    lines.append(self.ink(fit(f"  Prefill · {explanation}", self.width), "warn"))
        elif selected_metric in (None, "prefill_estimate_tps") and prefill != "N/A":
            lines.append(self.ink(f"  Raw {clock} · no calibration", "muted"))
        if selected_metric == "ttft_ms":
            if stats.get("ttfr_ms", {}).get("count"):
                lines.append(self.ink(fit(f"  TTFR {metric_text(group, 'ttfr_ms')} ms · first stream event", self.width), "muted"))
            stages = ("send_ms", "stream_wait_ms", "first_output_wait_ms")
            if group["success"] and all(stats.get(k, {}).get("count") == group["success"] for k in stages):
                send, wait, gap = (number(stats[k]["mean"], 1) for k in stages)
                detail = f"  TTFT (ms)   send {send} + wait for stream {wait} + first output {gap}"
                if len(detail) > self.width:
                    detail = f"  Send {send} + wait {wait} + output {gap} ms"
                lines.append(self.ink(fit(detail, self.width), "muted"))
            if stats.get("input_after_send_tps", {}).get("count"):
                rate = metric_text(group, "input_after_send_tps")
                lines.append(self.ink(fit(f"  Input after send   {rate} tok/s", self.width), "muted"))
        if selected_metric in ("decode_tps", "concurrent_decode_tps") and group.get("max_gap_ms") is not None:
            detail = f"  Max output gap {number(group['max_gap_ms'], 1)} ms"
            first = stats.get("first_batch_tokens", {})
            if first.get("count") == group["success"] and first.get("mean") is not None:
                batch = f"   ·   Avg first batch {number(first['mean'], 1)} tok"
                if len(detail + batch) <= self.width:
                    detail += batch
            lines.append(self.ink(fit(detail, self.width), "muted"))
        for metric, title in (("concurrent_decode", CONCURRENT_LABEL),
                              ("concurrent_prefill", CONCURRENT_PREFILL_LABEL)):
            key = metric + "_tps"
            if key not in stats:
                continue
            value = metric_text(group, key, spread=True)
            valid = stats[key]["count"]
            rounds = len(group.get(metric + "_rounds", []))
            label = f"  {title}  {value}"
            if len(label) > self.width:
                lines.append(self.ink(fit("  " + title, self.width), "accent"))
                label = "  " + value
            coverage = f"   {valid}/{rounds} rounds"
            if rounds and len(label + coverage) <= self.width:
                label += coverage
            lines.append(self.ink(label, "accent"))
        if "server_usage:first_event_assumed_one" in group["decode_sources"]:
            lines.append(self.ink(fit("  Legacy estimate · assumed one token in the first event", self.width), "warn"))
        elif "o200k_base:reference_only" in group["decode_sources"]:
            optional.append(len(lines))
            lines.append(self.ink(fit("  Decode · o200k_base reference tokens only · no server total", self.width), "warn"))
        elif "server_usage:first_batch_o200k_share" in group["decode_sources"]:
            optional.append(len(lines))
            lines.append(self.ink(fit("  Decode · first batch estimated with o200k_base", self.width), "muted"))
        elif "server_usage:first_batch_byte_share" in group["decode_sources"]:
            optional.append(len(lines))
            lines.append(self.ink(fit("  Decode · first batch estimated from its share of output bytes", self.width), "muted"))
        elif group.get("missing_decode_counts"):
            missing = group["missing_decode_counts"]
            hint = f"  Decode · {missing} missing token counts · use --tokenizer for an estimate"
            lines.append(self.ink(fit(hint, self.width), "warn"))
        elif group["success"] and not stats["decode_tps"]["count"]:
            lines.append(self.ink(fit("  Decode unavailable · no measurable token window", self.width), "warn"))
        if not compact:
            timing = (f"Total {number(group['output_tps'])} tok/s   ·   TPOT {metric_text(group, 'tpot_ms')} ms"
                      f"   ·   E2E {number(stats['e2e_ms']['mean'], 1)} ms")
            lines.append(self.ink(fit("  " + timing, self.width), "muted"))
        tokens = (f"  Tokens   {number(stats['prompt_tokens']['mean'], 1)} in"
                  f"   {number(stats['completion_tokens']['mean'], 1)} out")
        optional.append(len(lines))
        lines.append(fit(tokens, self.width))
        reused = cache_percent(group)
        if reused is not None and reused >= 0.1:
            lines.append(self.ink(fit(f"  {reused:.1f}% cached input", self.width), "warn"))
        if preferred_lines is not None:
            for index in reversed(optional[:max(0, len(lines) - preferred_lines)]):
                lines.pop(index)
        return lines

    def render(self, run, selected=0, metric=0, position=None, height=30):
        groups = run["groups"]
        lines = self.header(run, position)
        if not groups:
            return "\n".join([*lines, *self.footer(run), fit("←→ History   P PNG   N New test   Q Quit", self.width)])
        active = groups[selected]
        metrics = run_metrics(run)
        name, key, unit = metrics[metric]
        lines.append(self.metric_tabs(metrics, metric))
        values = [metric_value(group, key) for group in groups]
        peak = max((value for value in values if value is not None), default=0)
        averages = self.footer(run)
        # Reserve the footer first, independent of the selected metric or workload.
        if height < len(lines) + len(averages) + 6:
            return self._short_frame(run, active, key, name, height, averages)
        detail_space = max(0, height - len(lines) - len(averages) - 6)
        # Prefer showing all eight bars to spending the chart's space on
        # secondary timing details. Larger windows retain the full breakdown.
        minimum = 2 if self.width >= 74 else 3
        if len(metrics) > 4:
            minimum += 2
        detail_budget = min(detail_space, max(minimum, detail_space + 1 - min(8, len(groups))))
        detail_lines = self.details(active, compact=height < 23, selected_metric=key,
                                    preferred_lines=detail_budget)[:detail_budget]
        fixed_lines = len(lines) + len(detail_lines) + len(averages) + 5
        padding = height >= fixed_lines + len(groups) + 3
        if padding:
            lines.append("")
        # A single workload has no peers to compare.
        if len(groups) == 1:
            summary = f"  {name}   {metric_text(active, key, spread=True)} {unit}"
            lines.append(self.ink(fit(summary, self.width), "accent"))
        else:
            visible = min(len(groups), max(1, height - fixed_lines - 2 * int(padding)))
            start = max(0, min(selected - visible // 2, len(groups) - visible))
            label_width = max(12, max(len(workload_label(run, g)) for g in groups) + 2)
            for i in range(start, start + visible):
                group = groups[i]
                label = workload_label(run, group)
                value = values[i]
                value_text = metric_text(group, key, spread=self.width >= 56)
                space = min(46, self.width - label_width - (27 if self.width >= 56 else 15))
                bar = ""
                if space >= 4:
                    length = max(1, round(space * value / peak)) if value and peak else 0
                    bar = self.ink("█" * length, "accent" if i == selected else "blue")
                    bar += self.ink("░" * (space - length), "track") + "  "
                prefix = "› " if i == selected else "  "
                caption = self.ink(prefix + label.ljust(label_width), "accent" if i == selected else "title")
                lines.append(caption + bar + self.ink(fit(value_text, self.width - label_width - 2),
                                                     "accent" if i == selected else "title"))
        if padding:
            lines.append("")
        lines.append(self.rule())
        lines.append(self.workload_title(run, active))
        lines.extend(detail_lines)
        lines.extend([""] * max(0, height - len(lines) - len(averages) - 3))
        lines.append(self.rule())
        lines.extend(averages)
        lines.append(self.rule())
        if self.width >= 68:
            help_line = "↑↓ Pick   1-4 Metric   ←→ History   P PNG   N Speed   E Quality   Q"
        elif self.width >= 46:
            help_line = "↑↓  1-4  ←→ Runs  P PNG  N Speed  E Quality  Q"
        else:
            help_line = "↑↓ 1-4 ←→ P PNG N Speed E Eval Q"
        lines.append(self.ink(help_line.replace("1-4", f"1-{len(metrics)}"), "accent"))
        return "\n".join(lines)


def console_report(runs, width, *, color=False):
    """Static summaries for redirected output and multi-run comparisons."""
    screen = Screen(width, color=color)
    lines = []
    for index, run in enumerate(runs, 1):
        if run.get("kind") == "quality":
            from .quality.view import render
            lines.append(render(run, screen))
            continue
        lines.extend(screen.header(run, f"Run {index}" if len(runs) > 1 else None))
        for group in run["groups"]:
            lines.append(screen.workload_title(run, group))
            if len(runs) > 1:
                lines.append("  Condition " + condition(run, group))
            lines.extend(screen.details(group))
            lines.append("")
        lines.extend([screen.rule(), *screen.footer(run), screen.rule()])
    return "\n".join(lines)


def interactive():
    return sys.stdin.isatty() and sys.stdout.isatty() and (os.name == "nt" or os.environ.get("TERM") != "dumb")


@contextmanager
def terminal(*, alternate=True):
    """Enable ANSI output and restore CMD's previous console mode."""
    vt = True
    if os.name == "nt":
        import ctypes
        import msvcrt
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(sys.stdout.fileno()))
        kernel = ctypes.windll.kernel32
        mode = ctypes.c_uint()
        vt = kernel.GetConsoleMode(handle, ctypes.byref(mode)) and kernel.SetConsoleMode(handle, mode.value | 4)
    try:
        if vt and alternate:
            print("\033[?1049h\033[?25l", end="", flush=True)
        yield vt
    finally:
        if vt:
            if alternate:
                print("\033[0m\033[?25h\033[?1049l", end="", flush=True)
            if os.name == "nt":
                kernel.SetConsoleMode(handle, mode.value)


def read_key():
    if os.name == "nt":
        import msvcrt
        char = msvcrt.getwch()
        if char in ("\0", "\xe0"):
            return {"H": "up", "P": "down", "K": "left", "M": "right"}.get(msvcrt.getwch(), "")
        return char.lower()
    import select
    import termios
    import tty
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        char = os.read(fd, 1)
        if not char:
            raise EOFError
        if char == b"\033" and select.select([fd], [], [], 0.1)[0]:
            return {b"[A": "up", b"[B": "down", b"[D": "left", b"[C": "right"}.get(os.read(fd, 2), "")
        return char.decode("ascii", errors="ignore").lower()
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def browse(paths):
    """Return True for Speed, 'quality' for Quality, False to leave the viewer."""
    current = selected = metric = 0
    run = load_run(paths[0]) if paths else None
    notice = ""
    with terminal() as vt:
        while True:
            try:
                size = os.get_terminal_size(sys.stdout.fileno())
            except (AttributeError, OSError, ValueError):
                size = shutil.get_terminal_size()
            screen = Screen(min(106, max(32, size.columns - 2)), color=vt and "NO_COLOR" not in os.environ)
            quality = run and run.get("kind") == "quality"
            if quality:
                from .quality.view import render
                view = render(run, screen, f"{current + 1}/{len(paths)}", size.lines)
            elif run:
                view = screen.render(run, selected, metric, f"{current + 1}/{len(paths)}", size.lines)
            else:
                view = "/// SPEEDBENCH\n\nNo saved runs yet.\n\n[N] Speed test    [E] Quality    [Q] Quit"
            if notice:
                view = view.rsplit("\n", 1)[0] + "\n" + fit(notice, screen.width)
                notice = ""
            if vt:
                # Position by visible row instead of relying on newline/wrap
                # behavior in Windows consoles with different buffer heights.
                frame = "".join(f"\033[{i};1H\033[2K{line}" for i, line in enumerate(view.split("\n"), 1))
                print(frame + "\033[J", end="", flush=True)
            else:
                print(view)
            key = read_key()
            if key in ("q", "\x03", "\033"):
                return False
            if key == "n":
                return True
            if key == "e":
                return "quality"
            if not run:
                continue
            if key == "p":
                from .png import export_png
                try:
                    image = export_png(run, paths[current])
                    notice = f"Saved {image.name} in {image.parent.name}   ·   Q Quit"
                except (OSError, ValueError) as exc:
                    notice = str(exc)
                continue
            if run.get("groups") and key in ("up", "down", "j", "k"):
                selected = (selected + (1 if key in ("down", "j") else -1)) % len(run["groups"])
            elif not quality and key in ("1", "2", "3", "4", "5", "6") and int(key) <= len(run_metrics(run)):
                metric = int(key) - 1
            elif key in ("left", "right", "h", "l"):
                current = (current + (1 if key in ("left", "h") else -1)) % len(paths)
                run = load_run(paths[current])
                if run.get("kind") == "quality" or metric >= len(run_metrics(run)):
                    metric = 0
                selected = 0
