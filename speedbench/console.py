"""Terminal-only results viewer. Reading a saved run never contacts the endpoint."""

from __future__ import annotations

import os
import shutil
import sys
import unicodedata
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from .report import CONCURRENT_LABEL, cache_percent, computed_tokens, condition, is_estimate, load_run, model_title


METRICS = (
    ("Decode", "decode_tps", "tok/s"),
    ("Prefill", "prefill_tps", "tok/s"),
    ("TTFT", "ttft_ms", "ms"),
    ("Total", "output_tps", "tok/s"),
)
CONCURRENT_METRICS = METRICS + (("Concurrent Decode", "concurrent_decode_tps", "tok/s"),)


def run_metrics(run):
    if "concurrent_decode_tps" in run["groups"][0]["stats"]:
        return CONCURRENT_METRICS
    return METRICS


COLORS = {
    "title": "1;97", "muted": "38;2;149;164;184", "accent": "1;38;2;77;224;215",
    "ok": "1;92", "warn": "93", "selected": "1;30;106", "blue": "38;2;117;145;255",
    "track": "38;2;57;70;90",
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
    return group["stats"][key]["mean"]


def metric_text(group, key, *, spread=False):
    value = metric_value(group, key)
    text = number(value)
    if key == "decode_tps" and value is not None and is_estimate(group):
        text = "~" + text
    deviation = group["stats"].get(key, {}).get("stdev")
    if spread and deviation is not None:
        text += " ± " + number(deviation)
    return text


def history():
    paths = Path("runs").glob("*/report.json")
    return sorted(paths, key=lambda p: p.stat().st_mtime_ns, reverse=True)


def run_info(run):
    settings = run["settings"]
    engine = settings.get("engine", "auto")
    if engine == "auto":
        source = next((g.get("prefill_source") for g in run["groups"] if g.get("prefill_source")), "")
        engine = source.split(":")[0] if ":" in source else "auto"
    engine = {"vllm": "vLLM", "sglang": "SGLang", "llama.cpp": "llama.cpp"}.get(engine, "API")
    stamp = datetime.fromisoformat(run["started_at"].replace("Z", "+00:00")).astimezone()
    return engine, stamp.strftime("%Y-%m-%d %H:%M")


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

    def header(self, run, run_number=None):
        engine, stamp = run_info(run)
        settings = run["settings"]
        ok = sum(g["success"] for g in run["groups"])
        count = sum(g["requests"] for g in run["groups"])
        title = "/// SPEEDBENCH"
        right = f"{engine}   {stamp}" if self.width >= 45 else engine
        if run_number and self.width >= 60:
            right = f"{run_number}   {right}"
        line = self.ink(title, "accent") + self.ink(right.rjust(self.width - len(title)), "muted")
        status = f"{ok}/{count} OK"
        name = fit(model_title(run), self.width - len(status) - 3)
        name_width = sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in name)
        model = self.ink(name, "title") + " " * (self.width - len(status) - name_width)
        model += self.ink(status, "ok" if count == ok else "warn")
        setup = (f"{settings['input_tokens']:,} in  /  {settings['max_output_tokens']:,} max out"
                 f"  /  C{settings['concurrency']}  /  {settings['requests']} runs  /  {settings['warmup']} warmup")
        return [line, model, self.ink(fit(setup, self.width), "muted"), self.rule()]

    def details(self, group, *, compact=False):
        stats = group["stats"]
        latency = metric_value(group, "prefill_ms")
        prefill = metric_text(group, "prefill_tps")
        speed = prefill + " tok/s" if prefill != "N/A" else prefill
        if latency is not None:
            speed = f"{speed} · {latency:.1f} ms" if prefill != "N/A" else f"{latency:.1f} ms"
        lines = []
        if self.width >= 74:
            span = self.width // 3
            headings = "  DECODE".ljust(span) + "  PREFILL".ljust(span) + "  TTFT"
            values = ("  " + metric_text(group, "decode_tps") + " tok/s").ljust(span)
            values += ("  " + speed).ljust(span) + "  " + metric_text(group, "ttft_ms") + " ms"
            lines.extend([self.ink(headings, "muted"), self.ink(values, "title")])
        else:
            lines.extend([f"  Decode   {metric_text(group, 'decode_tps')} tok/s",
                          f"  Prefill  {speed}", f"  TTFT     {metric_text(group, 'ttft_ms')} ms"])
        if "concurrent_decode_tps" in stats:
            value = metric_text(group, "concurrent_decode_tps", spread=True)
            valid = stats["concurrent_decode_tps"]["count"]
            rounds = len(group.get("concurrent_decode_rounds", []))
            label = f"  {CONCURRENT_LABEL}  {value}"
            if len(label) > self.width:
                lines.append(self.ink("  " + CONCURRENT_LABEL, "accent"))
                label = "  " + value
            coverage = f"   {valid}/{rounds} rounds"
            if rounds and len(label + coverage) <= self.width:
                label += coverage
            lines.append(self.ink(label, "accent"))
        if not compact:
            timing = (f"Total {number(group['output_tps'])} tok/s   ·   TPOT {number(stats['tpot_ms']['mean'])} ms"
                      f"   ·   E2E {number(stats['e2e_ms']['mean'], 1)} ms")
            lines.append(self.ink(fit("  " + timing, self.width), "muted"))
        tokens = (f"  Tokens   {number(stats['prompt_tokens']['mean'], 1)} in"
                  f"   {number(stats['completion_tokens']['mean'], 1)} out")
        computed = computed_tokens(group)
        if computed is not None and self.width >= 64:
            tokens += f"   {number(computed, 1)} computed"
        lines.append(fit(tokens, self.width))
        reused = cache_percent(group)
        if reused is not None and reused >= 0.1:
            lines.append(self.ink(fit(f"  ~{reused:.1f}% prefix reuse · prefill counts new tokens only", self.width), "warn"))
        return lines

    def render(self, run, selected=0, metric=0, position=None, height=30):
        groups = run["groups"]
        active = groups[selected]
        lines = self.header(run, position)
        metrics = run_metrics(run)
        name, key, unit = metrics[metric]
        if key == "prefill_tps" and all(metric_value(g, key) is None for g in groups):
            key, unit = "prefill_ms", "ms"
        tabs = []
        for i, (title, _, _) in enumerate(metrics):
            text = f" {i + 1} {title} "
            if i == metric:
                text = self.ink(text, "selected") if self.color else "[" + text.strip() + "]"
            tabs.append(text)
        if self.width >= (74 if len(metrics) > 4 else 60):
            lines.append(" ".join(tabs) + self.ink(f"   {unit}", "muted"))
        else:
            lines.append(f" {metric + 1}/{len(metrics)}  {name}  ({unit})")
        values = [metric_value(group, key) for group in groups]
        peak = max((value for value in values if value is not None), default=0)
        if height >= 25:
            lines.append("")
        # A single workload has no peers to compare.
        if len(groups) == 1:
            summary = f"  {name}   {metric_text(active, key, spread=True)} {unit}"
            lines.append(self.ink(fit(summary, self.width), "accent"))
        else:
            visible = min(len(groups), max(1, height - 11 - len(metrics)))
            start = max(0, min(selected - visible // 2, len(groups) - visible))
            for i in range(start, start + visible):
                group = groups[i]
                label = group["workload"].upper()
                value = values[i]
                value_text = metric_text(group, key, spread=self.width >= 56)
                space = min(46, self.width - (39 if self.width >= 56 else 27))
                bar = ""
                if space >= 4:
                    length = max(1, round(space * value / peak)) if value and peak else 0
                    bar = self.ink("█" * length, "accent" if i == selected else "blue")
                    bar += self.ink("░" * (space - length), "track") + "  "
                prefix = "› " if i == selected else "  "
                caption = self.ink(prefix + label.ljust(12), "accent" if i == selected else "title")
                lines.append(caption + bar + self.ink(value_text, "accent" if i == selected else "title"))
        if height >= 25:
            lines.append("")
        lines.append(self.rule())
        title = f"{active['workload'].upper()}   {active['success']}/{active['requests']}"
        lines.append(self.ink(title, "accent"))
        lines.extend(self.details(active, compact=height < 23))
        lines.append(self.rule())
        if self.width >= 63:
            help_line = "↑↓ Workload   1-4 Metric   ←→ History   N New test   Q Quit"
        elif self.width >= 46:
            help_line = "↑↓ Select   1-4 View   ←→ Runs   N New   Q Quit"
        else:
            help_line = "↑↓  1-4  ←→   N New   Q Quit"
        lines.append(self.ink(help_line.replace("1-4", f"1-{len(metrics)}"), "accent"))
        return "\n".join(lines)


def console_report(runs, width):
    """Static summaries for redirected output and multi-run comparisons."""
    screen = Screen(width)
    lines = []
    for index, run in enumerate(runs, 1):
        lines.extend(screen.header(run, f"Run {index}" if len(runs) > 1 else None))
        for group in run["groups"]:
            title = f"{group['workload'].upper()}   {group['success']}/{group['requests']}"
            if len(runs) > 1:
                title += "   " + condition(run, group)
            lines.append(title)
            lines.extend(screen.details(group))
            lines.append("")
    return "\n".join(lines)


def interactive():
    return sys.stdin.isatty() and sys.stdout.isatty() and (os.name == "nt" or os.environ.get("TERM") != "dumb")


@contextmanager
def terminal():
    """Use a temporary terminal screen and restore CMD's previous console mode."""
    vt = True
    if os.name == "nt":
        import ctypes
        import msvcrt
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(sys.stdout.fileno()))
        kernel = ctypes.windll.kernel32
        mode = ctypes.c_uint()
        vt = kernel.GetConsoleMode(handle, ctypes.byref(mode)) and kernel.SetConsoleMode(handle, mode.value | 4)
    try:
        if vt:
            print("\033[?1049h\033[?25l", end="", flush=True)
        yield vt
    finally:
        if vt:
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
    """Return True only when the user explicitly chooses to start a new test."""
    current = selected = metric = 0
    run = load_run(paths[0]) if paths else None
    with terminal() as vt:
        while True:
            screen = Screen(terminal_width(), color=vt and "NO_COLOR" not in os.environ)
            if run:
                view = screen.render(run, selected, metric, f"{current + 1}/{len(paths)}",
                                     shutil.get_terminal_size().lines)
            else:
                view = "/// SPEEDBENCH\n\nNo saved runs yet.\n\n[N] New test    [Q] Quit"
            if vt:
                print("\033[H" + view.replace("\n", "\033[K\n") + "\033[J", end="", flush=True)
            else:
                print(view)
            key = read_key()
            if key in ("q", "\x03", "\033"):
                return False
            if key == "n":
                return True
            if not run:
                continue
            if key in ("up", "down", "j", "k"):
                selected = (selected + (1 if key in ("down", "j") else -1)) % len(run["groups"])
            elif key in ("1", "2", "3", "4", "5") and int(key) <= len(run_metrics(run)):
                metric = int(key) - 1
            elif key in ("left", "right", "h", "l"):
                current = (current + (1 if key in ("left", "h") else -1)) % len(paths)
                run = load_run(paths[current])
                if metric >= len(run_metrics(run)):
                    metric = 0
                selected = 0
