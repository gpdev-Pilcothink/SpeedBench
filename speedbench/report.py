"""Write machine-readable results and render comparisons."""

from __future__ import annotations

import csv
import hashlib
import json
import re
from pathlib import Path


COLUMNS = ("Model", "Workload", "Condition", "OK", "In tok", "Out tok", "Prefill ms",
           "Prefill tok/s", "TTFT ms", "Decode tok/s", "TPOT ms", "Total tok/s", "E2E ms", "Checks")
CONCURRENT_LABEL = "Concurrent Decode (tok/s)"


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
    return any(source != "server_usage:first_event_usage" for source in group["decode_sources"])


def computed_tokens(group):
    if "computed_prompt_tokens" in group:
        return group["computed_prompt_tokens"]
    # Older vLLM reports stored the exact ratio of histogram sums and the mean time.
    stats = group["stats"]
    rate, ms = stats["prefill_tps"]["mean"], stats["prefill_ms"]["mean"]
    if group.get("prefill_source") == "vllm:/metrics" and rate is not None and ms is not None:
        return rate * ms / 1000
    return None


def cache_percent(group):
    stats = group["stats"]
    total = stats["prompt_tokens"]["mean"]
    if not total or stats["prompt_tokens"]["count"] != group["success"]:
        return None
    cached = stats.get("cached_tokens", {})
    if cached.get("count") == group["success"] and cached.get("mean") is not None:
        return 100 * cached["mean"] / total if 0 <= cached["mean"] <= total else None
    computed = computed_tokens(group)
    if computed is not None and 0 <= computed <= total:
        return max(0, 100 * (1 - computed / total))
    return None


def fmt(value):
    return f"{value:.2f}" if value is not None else "N/A"


def fmt_stat(stats, name):
    stat = stats[name]
    mean = fmt(stat["mean"])
    if stat["stdev"] is not None:
        return f"{mean} ± {fmt(stat['stdev'])}"
    return mean


def condition(run, group):
    keys = ("input_tokens", "max_output_tokens", "concurrency", "warmup", "requests", "temperature")
    values = [run["settings"][key] for key in keys] + [group["workload_sha256"], group.get("warmup_sha256")]
    policy = run["settings"].get("cache_policy", "server")
    if policy != "server":
        values.append(policy)
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()[:10]


def cells(run, group):
    stats = group["stats"]
    decode = fmt_stat(stats, "decode_tps")
    if decode != "N/A" and is_estimate(group):
        decode = "≈" + decode
    validation = ", ".join(f"{name.removesuffix('_ok')} {count}/{group['success']}"
                           for name, count in group["validation"].items())
    return [model_title(run), group["workload"], condition(run, group),
            f"{group['success']}/{group['requests']}", fmt(stats["prompt_tokens"]["mean"]),
            fmt(stats["completion_tokens"]["mean"]), fmt_stat(stats, "prefill_ms"),
            fmt_stat(stats, "prefill_tps"), fmt_stat(stats, "ttft_ms"),
            decode, fmt_stat(stats, "tpot_ms"), fmt(group["output_tps"]), fmt_stat(stats, "e2e_ms"), validation or "—"]


def markdown(runs):
    def row(values):
        safe = [str(value).replace("\n", " ").replace("\r", " ").replace("|", r"\|") for value in values]
        return "| " + " | ".join(safe) + " |"

    concurrent = any("concurrent_decode_tps" in g["stats"] for run in runs for g in run["groups"])
    columns = list(COLUMNS)
    position = columns.index("Decode tok/s") + 1
    if concurrent:
        columns.insert(position, CONCURRENT_LABEL)
    lines = [row(columns), row(["---"] * len(columns))]
    for run in runs:
        for group in run["groups"]:
            values = cells(run, group)
            if concurrent:
                stats = group["stats"]
                value = fmt_stat(stats, "concurrent_decode_tps") if "concurrent_decode_tps" in stats else "—"
                values.insert(position, value)
            lines.append(row(values))
    return "\n".join(lines) + "\n"


def write_run(directory: Path, run, rows):
    directory.mkdir(parents=True, exist_ok=False)
    with (directory / "requests.jsonl").open("w", encoding="utf-8", newline="\n") as file:
        for row in rows:
            if run["dataset"].startswith("custom:"):
                row = {**row, "source": "custom", "sample_id": display_name(row["sample_id"])}
            file.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
    columns = ["model", "run", "workload", "condition", "success", "requests", "output_tps",
               "prefill_source", "computed_prompt_tokens", "cache_percent"]
    metrics = dict.fromkeys(name for group in run["groups"] for name in group["stats"])
    columns += [f"{name}_{field}" for name in metrics for field in ("mean", "stdev", "count")]
    with (directory / "summary.csv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=columns)
        writer.writeheader()
        for group in run["groups"]:
            flat = {k: group[k] for k in ("workload", "success", "requests", "output_tps", "prefill_source")}
            for name, stats in group["stats"].items():
                flat.update({f"{name}_{field}": value for field, value in stats.items()})
            for key, value in (("model", run["model"]), ("run", run["label"])):
                flat[key] = "'" + value if value.startswith(("=", "+", "-", "@")) else value
            writer.writerow({"condition": condition(run, group), "computed_prompt_tokens": computed_tokens(group),
                             "cache_percent": cache_percent(group), **flat})
    (directory / "summary.md").write_text(markdown([run]), encoding="utf-8")
    (directory / "report.json").write_text(json.dumps(run, ensure_ascii=False, allow_nan=False, indent=2) + "\n",
                                          encoding="utf-8")


def load_run(path):
    if path.is_dir():
        path = path / "report.json"
    with path.open(encoding="utf-8") as file:
        run = json.load(file)
    if not isinstance(run, dict) or run.get("schema_version") != 1 or not run.get("groups"):
        raise ValueError(f"Unsupported or empty SpeedBench report: {path}")
    # Older runs only contain per-request averages. They cannot reconstruct a window.
    if run["settings"]["concurrency"] >= 2:
        for group in run["groups"]:
            if group["requests"] >= 2 and "concurrent_decode_tps" not in group["stats"]:
                group["stats"]["concurrent_decode_tps"] = {"mean": None, "stdev": None, "count": 0}
    return run
