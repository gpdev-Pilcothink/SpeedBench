"""Aggregate-only result schema shared by CLI, history, comparison and PNG."""

from __future__ import annotations

import json
import math
import re
from datetime import datetime
from tempfile import NamedTemporaryFile
from pathlib import Path

from .. import __version__
from ..png import _model
from . import DOMAINS, LEVELS, NAMES, PACK_HASHES, VERSION


def scorecard(settings, model, date, *, version=VERSION):
    settings = {"concurrency": 1, **settings}
    total = LEVELS[settings["difficulty"]]
    return {"schema_version": 2, "kind": "quality", "client_version": __version__, "model": _model({"model": model}),
            "started_at": date.isoformat(), "settings": settings, "pack_version": version,
            "pack_sha256": PACK_HASHES[version], "elapsed_s": 0, "interrupted": False,
            "summary": dict(planned=total, graded=0, correct=0, unavailable=0),
            "accuracy_percent": None, "errors": {}}


def record(run, verdict, error=None):
    """A transport failure can never become a model error or a pass."""
    summary = run["summary"]
    if error:
        run["errors"][error] = run["errors"].get(error, 0) + 1
        summary["unavailable"] += 1
    else:
        summary["graded"] += 1
        summary["correct"] += int(verdict)
    run["accuracy_percent"] = accuracy(run)


def complete(run):
    return not run["interrupted"] and run["summary"]["graded"] == run["summary"]["planned"]


def score(group):
    return f'{group["correct"]}/{group["graded"]}' if group["graded"] else "N/A"


def accuracy(run):
    summary = run["summary"]
    return round(100 * summary["correct"] / summary["planned"], 1) if complete(run) else None


def percent(run):
    value = accuracy(run)
    return f"{value:.1f}%" if value is not None else "INCOMPLETE"


def duration(run):
    minutes, secs = divmod(int(run["elapsed_s"]), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def parameters(run):
    s = run["settings"]
    temp = "server" if s["temperature"] is None else f'{s["temperature"]:g}'
    return (f'C{s.get("concurrency", 1)}  ·  T {temp}  ·  {s["max_output_tokens"]:,} max out'
            f'  ·  {s["tool_mode"]} tools  ·  {s["timeout"]:g}s/item')


def validate(run):
    """Validate persisted reports without requiring the original pack or an endpoint."""
    try:
        # Older Quality runs always submitted exactly one item at a time.
        settings = {"concurrency": 1, **run["settings"]}
        run = dict(run, settings=settings)
        datetime.fromisoformat(run["started_at"].replace("Z", "+00:00"))
        total = LEVELS[settings["difficulty"]]
        temp = settings["temperature"]
        failed = run["errors"]
        if (run["schema_version"] not in (1, 2) or type(run["pack_version"]) not in (int, str)
                or run["pack_version"] not in PACK_HASHES
                or not re.fullmatch("[a-f0-9]{64}", run["pack_sha256"])
                or not isinstance(run["model"], str) or run["model"] != _model(run)
                or not math.isfinite(run["elapsed_s"]) or run["elapsed_s"] < 0
                or type(run["interrupted"]) is not bool or not isinstance(failed, dict)
                or any(not re.fullmatch(r"HTTP [0-9]{3}|timeout|connection|response|worker", k)
                       or type(v) is not int or v < 1 for k, v in failed.items())
                or temp is not None and (type(temp) not in (int, float) or not 0 <= temp <= 2)
                or type(settings["concurrency"]) is not int or not 1 <= settings["concurrency"] <= total
                or type(settings["timeout"]) not in (int, float) or not 0 < settings["timeout"] < math.inf
                or type(settings["max_output_tokens"]) is not int or not 1 <= settings["max_output_tokens"] <= 2**20
                or settings["tool_mode"] not in ("native", "json")):
            raise ValueError
        summary = run["summary"]

        def check(group, planned):
            if (group.keys() != {"planned", "graded", "correct", "unavailable"}
                    or any(type(v) is not int or v < 0 for v in group.values()) or group["planned"] != planned
                    or group["correct"] > group["graded"] or group["graded"] + group["unavailable"] > planned):
                raise ValueError

        check(summary, total)
        if sum(failed.values()) != summary["unavailable"]:
            raise ValueError
        count = summary["graded"] + summary["unavailable"]
        if not count or count < total and not run["interrupted"]:
            raise ValueError
        if run["schema_version"] == 2:
            if "domains" in run or "tiers" in run or run["accuracy_percent"] != accuracy(run):
                raise ValueError
            return run
        # Check older reports before discarding their breakdowns in memory.
        # Never rewrite user history when viewing or exporting a PNG.
        by_tier = {}
        start = 0
        for key, end in LEVELS.items():
            if end <= total:
                by_tier[key] = end - start
            start = end
        for name, sizes in (("tiers", by_tier), ("domains", {key: total // len(DOMAINS) for key in DOMAINS})):
            groups = run[name]
            if groups.keys() != sizes.keys():
                raise ValueError
            for key, size in sizes.items():
                check(groups[key], size)
            for field in ("correct", "graded", "unavailable"):
                if sum(g[field] for g in groups.values()) != summary[field]:
                    raise ValueError
        overall = {k: v for k, v in run.items() if k not in ("domains", "tiers")}
        return dict(overall, schema_version=2, accuracy_percent=accuracy(run))
    except (ValueError, KeyError, AttributeError, TypeError, OverflowError):
        raise ValueError("Invalid SpeedBench Quality report.") from None


def markdown(run):
    g = run["summary"]
    outcome = (f'Overall accuracy **{percent(run)}** · {score(g)} correct' if complete(run)
               else f'**INCOMPLETE** · {g["graded"]}/{g["planned"]} graded · {g["correct"]} correct')
    lines = [f'# Quality v{run["pack_version"]} · {NAMES[run["settings"]["difficulty"]]}',
             "", run["model"], "", outcome, "", parameters(run), "",
             f'Elapsed {duration(run)} · {run["started_at"]} · Pack {run["pack_sha256"][:12]}']
    if run["errors"]:
        lines.append("Unavailable · " + " · ".join(f"{k} × {v}" for k, v in run["errors"].items()))
    return "\n".join(lines) + "\n"


def write(path, run, titles):
    run = validate(run)
    path.mkdir(parents=True, exist_ok=False)
    (path / "quality-titles.txt").write_text("\n".join(titles) + "\n", encoding="utf-8")
    (path / "summary.md").write_text(markdown(run), encoding="utf-8")
    # A report only becomes visible in history after the entire JSON is on disk.
    with NamedTemporaryFile("w", encoding="utf-8", dir=path, delete=False) as tmp:
        json.dump(run, tmp, indent=2, ensure_ascii=False, allow_nan=False)
    Path(tmp.name).replace(path / "report.json")
