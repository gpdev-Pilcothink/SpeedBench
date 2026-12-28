"""Write machine-readable results and render comparisons."""

from __future__ import annotations

import csv
import hashlib
import json
import re
from math import fsum
from pathlib import Path

from .benchmark import input_rate, output_gap_ms, summarize_values, thinking_usage
from .checks import check_band, score_text


CONCURRENT_LABEL = "Concurrent Decode (tok/s)"
CONCURRENT_PREFILL_LABEL = "Concurrent Prefill (Estimated, tok/s)"


def rate_label(name, key, groups):
    available = [g for g in groups if g["stats"].get(key, {}).get("count")]
    if available and (key == "prefill_estimate_tps" or any(is_estimate(g) for g in available)):
        return f"{name} (Estimated)"
    return name


def display_name(value):
    """Keep model aliases, including organization/model, while hiding local locations."""
    text = "".join(c for c in str(value) if c.isprintable()).strip()
    if "://" in text or re.search(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", text):
        return ""
    if text.startswith(("/", "\\", "~", "./", "../")) or "\\" in text or re.match(r"^[A-Za-z]:/", text):
        text = text.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    return text


def model_title(run):
    model = display_name(run["model"]) or "Model"
    label = display_name(run.get("label") or "")
    return f"{model}  ·  {label}" if label and label != model else model


def is_estimate(group):
    return any(source != "stream_token_counts" for source in group["decode_sources"])


def cache_percent(group):
    stats = group["stats"]
    total = stats["prompt_tokens"]["mean"]
    if not total or stats["prompt_tokens"]["count"] != group["success"]:
        return None
    cached = stats.get("cached_tokens", {})
    if cached.get("count") == group["success"] and cached.get("mean") is not None:
        return 100 * cached["mean"] / total if 0 <= cached["mean"] <= total else None
    return None


def fmt(value):
    return f"{value:.2f}" if value is not None else "N/A"


def fmt_stat(stats, name):
    stat = stats[name]
    mean = fmt(stat["mean"])
    if stat["stdev"] is not None:
        return f"{mean} ± {fmt(stat['stdev'])}"
    return mean


def group_concurrency(run, group):
    return group.get("concurrency", run["settings"]["concurrency"])


def metric_average(groups, key):
    """Pool valid requests or rounds using the saved sample counts."""
    values = [g["stats"].get(key, {}) for g in groups]
    valid = [s for s in values if s.get("mean") is not None and s.get("count", 0) > 0]
    count = sum(s["count"] for s in valid)
    return (fsum(s["mean"] * s["count"] for s in valid) / count if count else None), count


def overall_output_tps(groups):
    """Combine workload totals using their measured wall times."""
    valid = [(g["output_tps"], g["duration_s"]) for g in groups
             if g.get("output_tps") is not None and (g.get("duration_s") or 0) > 0]
    duration = fsum(seconds for _, seconds in valid)
    return fsum(rate * seconds for rate, seconds in valid) / duration if duration else None


def condition(run, group):
    settings = run["settings"]
    width = group_concurrency(run, group)
    # Compare randomized warmups by policy, preserving previous reports' hash scheme.
    warmup = group.get("warmup_policy", group.get("warmup_sha256"))
    values = [settings["input_tokens"], settings["max_output_tokens"], width, settings["warmup"],
              settings["requests"], settings["temperature"], group["workload_sha256"], warmup]
    load = group.get("load_warmup")
    if load and load["requests"]:
        values.extend(("load_warmup", load["requests"], load["success"]))
    if "rounds" in group and width > 1:
        values.append("fixed_rounds")
    policy = run["settings"].get("cache_policy", "server")
    if policy != "server":
        values.append(policy)
    if run["settings"].get("exact_tg"):
        values.append("exact_tg")
    if run["settings"].get("prefill_method"):
        values.append(run["settings"]["prefill_method"])
    if run["settings"].get("mode") == "hard":
        values.append("hard")
    if policy := settings.get("decode_policy"):
        values.extend((policy, run.get("prompt_sizing")))
    if policy := run["settings"].get("input_policy"):
        values.extend((policy, group.get("input_sizing", {}).get("method")))
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()[:10]


def cells(run, group):
    stats = group["stats"]
    prefill = fmt_stat(stats, "prefill_estimate_tps")
    if prefill != "N/A":
        prefill = "≈" + prefill
    decode = fmt_stat(stats, "decode_tps")
    tpot = fmt_stat(stats, "tpot_ms")
    if is_estimate(group):
        if decode != "N/A":
            decode = "≈" + decode
        if tpot != "N/A":
            tpot = "≈" + tpot
    valid = group.get("validation_counts", {})
    validation = ", ".join(f"{name.removesuffix('_ok')} {count}/{valid.get(name, group['success'])}"
                           for name, count in group["validation"].items())
    baseline = group.get("prefill_baseline", {})
    method = run["settings"].get("prefill_method", "raw_ttft")
    ttfr = fmt_stat(stats, "ttfr_ms") if "ttfr_ms" in stats else "N/A"
    baseline_ms = baseline.get("ttfr_ms", baseline.get("ttft_ms"))
    return [model_title(run), group["workload"], condition(run, group),
            group.get("rounds", "—"), group_concurrency(run, group),
            "Insufficient Data" if group.get("data_error") else f"{group['success']}/{group['requests']}",
            fmt(stats["prompt_tokens"]["mean"]),
            fmt(stats["completion_tokens"]["mean"]), prefill, method, fmt(baseline_ms),
            fmt_stat(stats, "input_ttft_tps"), ttfr, fmt_stat(stats, "ttft_ms"),
            decode, tpot, fmt(group["output_tps"]), fmt_stat(stats, "e2e_ms"), validation or "—"]


def markdown(runs):
    def row(values):
        safe = [str(value).replace("\n", " ").replace("\r", " ").replace("|", r"\|") for value in values]
        return "| " + " | ".join(safe) + " |"

    groups = [g for run in runs for g in run["groups"]]
    decode_label = rate_label("Decode", "decode_tps", groups)
    prefill_label = rate_label("Prefill", "prefill_estimate_tps", groups)
    concurrent = any("concurrent_decode_tps" in g["stats"] for g in groups)
    columns = ["Model", "Workload", "Condition", "Rounds", "Concurrency", "OK", "In tok", "Out tok",
               f"{prefill_label} tok/s", "Prefill method", "Baseline ms", "Raw TTFT tok/s",
               "TTFR ms", "TTFT ms", f"{decode_label} tok/s",
               "TPOT ms", "Total tok/s", "E2E ms", "Output format"]
    position = columns.index("TPOT ms")
    if concurrent:
        columns.insert(position, CONCURRENT_LABEL)
    has_prefill = any("concurrent_prefill_tps" in g["stats"] for g in groups)
    prefill_position = columns.index("Prefill method")
    if has_prefill:
        columns.insert(prefill_position, CONCURRENT_PREFILL_LABEL)
    lines = [row(columns), row(["---"] * len(columns))] if groups else []
    if any(run.get("interrupted") for run in runs):
        lines = ["> PARTIAL · includes interrupted runs. Only completed results are shown.", "", *lines]
    for run in runs:
        for group in run["groups"]:
            values = cells(run, group)
            if concurrent:
                stats = group["stats"]
                value = fmt_stat(stats, "concurrent_decode_tps") if "concurrent_decode_tps" in stats else "—"
                values.insert(position, value)
            if has_prefill:
                stats = group["stats"]
                value = fmt_stat(stats, "concurrent_prefill_tps") if "concurrent_prefill_tps" in stats else "—"
                values.insert(prefill_position, value)
            lines.append(row(values))
    checked = [run for run in runs if run.get("checks")]
    if checked:
        names = list(dict.fromkeys(t["name"] for run in checked for t in run["checks"]["tasks"]))
        columns = ["Model", "Fixed checks", *names, "Total", "Status", "Invalid", "Unavailable"]
        lines.extend(["", "### Fixed answer checks", "", row(columns), row(["---"] * len(columns))])
        for run in checked:
            checks = run["checks"]
            scores = {task["name"]: score_text(task) for task in checks["tasks"]}
            lines.append(row([model_title(run), checks["version"], *(scores.get(n, "—") for n in names),
                              score_text(checks), check_band(checks).label, checks["invalid"], checks["unavailable"]]))
    return "\n".join(lines) + "\n"


def write_run(directory: Path, run, rows):
    directory.mkdir(parents=True, exist_ok=False)
    with (directory / "requests.jsonl").open("w", encoding="utf-8", newline="\n") as file:
        for row in rows:
            if run["dataset"].startswith("custom:"):
                row = {**row, "source": "custom", "sample_id": display_name(row["sample_id"])}
            file.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
    baseline_fields = ("target", "valid", "attempts", "ttfr_ms", "prompt_tokens", "mad_ms", "attempt")
    columns = ["model", "run", "mode", "workload", "condition", "rounds", "concurrency",
               "success", "requests", "output_tps", "load_warmup_requests", "load_warmup_success",
               "cache_percent", "decode_is_estimate", "max_gap_ms", "prefill_method", "prefill_issues"]
    columns += [f"baseline_{name}" for name in baseline_fields]
    metrics = dict.fromkeys(name for group in run["groups"] for name in group["stats"])
    columns += [f"{name}_{field}" for name in metrics for field in ("mean", "stdev", "count")]
    with (directory / "summary.csv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=columns)
        writer.writeheader()
        for group in run["groups"]:
            flat = {k: group[k] for k in ("workload", "success", "requests", "output_tps")}
            flat["rounds"] = group.get("rounds")
            flat["concurrency"] = group_concurrency(run, group)
            flat["load_warmup_requests"] = group.get("load_warmup", {}).get("requests")
            flat["load_warmup_success"] = group.get("load_warmup", {}).get("success")
            flat["mode"] = run["settings"].get("mode", "standard")
            flat["max_gap_ms"] = group.get("max_gap_ms")
            flat["prefill_method"] = run["settings"].get("prefill_method", "raw_ttft")
            flat["prefill_issues"] = ", ".join(group.get("prefill_issues", []))
            baseline = group.get("prefill_baseline", {})
            flat.update({f"baseline_{key}": baseline.get(key) for key in baseline_fields})
            if group["stats"]["decode_tps"]["count"]:
                flat["decode_is_estimate"] = is_estimate(group)
            for name, stats in group["stats"].items():
                flat.update({f"{name}_{field}": value for field, value in stats.items()})
            for key, value in (("model", run["model"]), ("run", run["label"])):
                flat[key] = "'" + value if value.startswith(("=", "+", "-", "@")) else value
            writer.writerow({"condition": condition(run, group), "cache_percent": cache_percent(group), **flat})
    if checks := run.get("checks"):
        # Run-wide counts stay separate from per-workload speed rows.
        with (directory / "checks.csv").open("w", encoding="utf-8", newline="") as file:
            fields = ("passed", "total", "invalid", "unavailable")
            writer = csv.writer(file)
            writer.writerow(("version", "task", *fields, "rating"))
            for task in [*checks["tasks"], checks]:
                writer.writerow((checks["version"], task.get("name", "Total"), *(task[k] for k in fields),
                                 check_band(checks).key if task is checks else ""))
    (directory / "summary.md").write_text(markdown([run]), encoding="utf-8")
    (directory / "report.json").write_text(json.dumps(run, ensure_ascii=False, allow_nan=False, indent=2) + "\n",
                                          encoding="utf-8")


def restore_client_stats(groups, path):
    """Read older runs' measured token counts without rewriting the saved files."""
    samples = {}
    identities = {}
    try:
        with path.open(encoding="utf-8") as source:
            for line in source:
                row = json.loads(line)
                if row["phase"] != "measure":
                    continue
                name = (row["workload"], row.get("concurrency"))
                identities.setdefault(name, []).append((row["sample_id"], row["prompt_sha256"]))
                if row["error"] is None:
                    events = row.pop("output_events", None)
                    if events and "max_gap_ms" not in row:
                        row["max_gap_ms"] = output_gap_ms(events)
                    samples.setdefault(name, []).append(row)
    except (OSError, ValueError, TypeError, KeyError):
        return
    for group in groups:
        name = (group["workload"], group.get("concurrency"))
        rows = samples.get(name, [])
        identity = hashlib.sha256(json.dumps(identities.get(name, [])).encode()).hexdigest()
        if len(rows) != group["success"] or identity != group.get("workload_sha256"):
            continue
        if "thinking" not in group:
            group["thinking"] = thinking_usage(rows)
        if "max_gap_ms" not in group:
            gaps = [r["max_gap_ms"] for r in rows if r.get("max_gap_ms") is not None]
            group["max_gap_ms"] = max(gaps, default=None)
        if "input_ttft_tps" not in group["stats"]:
            rates = [input_rate(r.get("prompt_tokens"), r.get("ttft_ms")) for r in rows]
            group["stats"]["input_ttft_tps"] = summarize_values([v for v in rates if v is not None])


def load_run(path):
    if path.is_dir():
        path = path / "report.json"
    with path.open(encoding="utf-8") as file:
        run = json.load(file)
    if isinstance(run, dict) and run.get("kind") == "quality":
        from .quality.results import validate
        return validate(run)
    if (not isinstance(run, dict) or run.get("schema_version") != 1 or not isinstance(run.get("groups"), list)
            or not run["groups"] and not (run.get("interrupted") and isinstance(run.get("checks"), dict)
                                          and run["checks"].get("total"))):
        raise ValueError(f"Unsupported or empty SpeedBench report: {path}")
    if path.name == "report.json" and any(
        "thinking" not in g or "max_gap_ms" not in g or "input_ttft_tps" not in g["stats"]
        for g in run["groups"]
    ):
        restore_client_stats(run["groups"], path.with_name("requests.jsonl"))
    for group in run["groups"]:
        # A historical engine prefill rate is not comparable to input / TTFT.
        group["stats"].setdefault("input_ttft_tps", summarize_values([]))
        # Historical warmups used workload prompts and cannot calibrate new rates.
        if "prefill_baseline" not in group:
            group["stats"]["prefill_estimate_tps"] = group["stats"]["input_ttft_tps"]
    # Older runs only contain per-request averages. They cannot reconstruct a window.
    for group in run["groups"]:
        if (group_concurrency(run, group) >= 2 and group["requests"] >= 2
                and "concurrent_decode_tps" not in group["stats"]):
            group["stats"]["concurrent_decode_tps"] = {"mean": None, "stdev": None, "count": 0}
    return run
