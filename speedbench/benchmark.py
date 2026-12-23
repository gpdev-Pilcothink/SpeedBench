"""Measure requests and collect optional engine-side prefill metrics."""

from __future__ import annotations

import hashlib
import json
import re
import statistics
from concurrent.futures import ThreadPoolExecutor, as_completed
from time import perf_counter

from .api import EndpointError, complete


STATS = (
    "prompt_tokens", "completion_tokens", "ttft_ms", "ttfo_ms", "e2e_ms", "decode_tps",
    "tpot_ms", "prefill_ms", "prefill_tps", "server_decode_tps", "cached_tokens",
)


def reject_json_constant(value):
    raise ValueError(f"Invalid JSON constant: {value}")


def validate(sample, text):
    if sample.workload == "pattern":
        return {"pattern_ok": bool(re.fullmatch(r"7(?: 7)*", text.strip()))}
    if sample.workload == "json":
        try:
            parsed = json.loads(text, parse_constant=reject_json_constant)
        except ValueError:
            return {"json_ok": False, "schema_ok": False if sample.schema is not None else None}
        if sample.schema is None:
            return {"json_ok": True, "schema_ok": None}
        try:
            import jsonschema
            from referencing import Registry
            from referencing.exceptions import Unresolvable
        except ImportError:
            return {"json_ok": True, "schema_ok": None, "schema_status": "jsonschema_extra_not_installed"}
        try:
            # Use an empty registry so sample schemas cannot fetch remote references.
            jsonschema.validate(parsed, sample.schema, registry=Registry())
        except jsonschema.ValidationError:
            return {"json_ok": True, "schema_ok": False}
        except jsonschema.SchemaError:
            return {"json_ok": True, "schema_ok": None, "schema_status": "invalid_sample_schema"}
        except Unresolvable:
            return {"json_ok": True, "schema_ok": None, "schema_status": "unresolved_schema_reference"}
        return {"json_ok": True, "schema_ok": True}
    return {}


def request_record(sample, prompt, result, counter, phase, index):
    output = result.reasoning + result.text
    input_tokens, output_tokens = result.prompt_tokens, result.completion_tokens
    input_source = "server_usage" if input_tokens is not None else None
    output_source = "server_usage" if output_tokens is not None else None
    if counter.tokenizer is not None:
        if input_tokens is None:
            input_tokens, input_source = counter.count(prompt), "retokenized_prompt_without_chat_template"
        if output_tokens is None and output:
            output_tokens, output_source = counter.count(output), "retokenized_stream_text"

    rate, tpot, decode_source = None, None, None
    if result.chunks > 1 and output_tokens is not None:
        elapsed = (result.e2e_ms - result.ttft_ms) / 1000
        if result.first_usage_tokens is not None and result.first_usage_tokens > 0:
            first_tokens, method = result.first_usage_tokens, "first_event_usage"
        elif counter.tokenizer is not None:
            first_tokens, method = max(1, counter.count(result.first_chunk)), "retokenized_first_event"
        else:
            first_tokens, method = 1, "first_event_assumed_one"
        remaining = output_tokens - first_tokens
        if elapsed > 0 and remaining > 0:
            rate, tpot = remaining / elapsed, 1000 * elapsed / remaining
            decode_source = f"{output_source}:{method}"
    return {
        "phase": phase, "index": index, "workload": sample.workload, "sample_id": sample.id,
        "source": sample.source, "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
        "prompt_chars": len(prompt), "output_chars": len(result.text), "prompt_tokens": input_tokens,
        "completion_tokens": output_tokens, "input_token_source": input_source,
        "output_token_source": output_source, "cached_tokens": result.cached_tokens,
        "reasoning_tokens": result.reasoning_tokens, "stream_events": result.chunks,
        "ttft_ms": result.ttft_ms, "ttfo_ms": result.ttfo_ms, "e2e_ms": result.e2e_ms,
        "elapsed_ms": result.elapsed_ms, "decode_tps": rate, "tpot_ms": tpot,
        "decode_source": decode_source, "prefill_ms": result.prefill_ms,
        "prefill_tokens": result.prefill_tokens,
        "prefill_tps": (1000 * result.prefill_tokens / result.prefill_ms
                        if result.prefill_ms and result.prefill_tokens else None),
        "server_decode_tps": result.server_decode_tps, "finish_reason": result.finish_reason,
        "error": result.error, "validation": {} if result.error else validate(sample, result.text),
    }


# Only read sums and counts of the relevant Prometheus histograms.
METRIC_LINE = re.compile(r'^(\S+?)(\{(?:[^"}]|"(?:[^"\\]|\\.)*")*\})?\s+(\S+)(?:\s+\S+)?$')
LABEL = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*"((?:[^"\\]|\\.)*)"')
VLLM_TIME = "vllm:request_prefill_time_seconds"
VLLM_TOKENS = "vllm:request_prefill_kv_computed_tokens"
SGLANG_TIME = "sglang:per_stage_req_latency_seconds"
METRICS = tuple(f"{name}_{field}" for name in (VLLM_TIME, VLLM_TOKENS, SGLANG_TIME) for field in ("count", "sum"))


def metric_snapshot(endpoint, path, model):
    try:
        with endpoint.open("GET", path, accept="text/plain") as response:
            body = response.read(8 * 1024 * 1024 + 1)
        if len(body) > 8 * 1024 * 1024:
            return None
    except EndpointError:
        return None
    values = {}
    for line in body.decode("utf-8", errors="replace").splitlines():
        if not line.startswith(("vllm:", "sglang:")):
            continue
        match = METRIC_LINE.fullmatch(line)
        if not match or match[1] not in METRICS:
            continue
        labels = {k: v.replace(r'\"', '"').replace(r'\\', '\\') for k, v in LABEL.findall(match[2] or "")}
        name = labels.get("model_name", labels.get("model"))
        if name is not None and name != model:
            continue
        try:
            value = float(match[3])
        except ValueError:
            continue
        if 0 <= value < float("inf"):
            values[match[1], tuple(sorted(labels.items()))] = value
    return values


def metric_delta(before, after, name, stage=None):
    earlier = {key: val for key, val in before.items() if key[0] == name
               and (stage is None or ("stage", stage) in key[1])}
    later = {key: val for key, val in after.items() if key[0] == name
             and (stage is None or ("stage", stage) in key[1])}
    if not later or earlier.keys() - later.keys():
        return None
    changes = [value - earlier.get(key, 0) for key, value in later.items()]
    return sum(changes) if all(change >= 0 for change in changes) else None


def engine_prefill(before, after, succeeded, engine):
    if before is None or not after or not succeeded:
        return None
    if engine in ("vllm", "auto"):
        count = metric_delta(before, after, VLLM_TIME + "_count")
        seconds = metric_delta(before, after, VLLM_TIME + "_sum")
        if count == succeeded and seconds is not None:
            tokens = metric_delta(before, after, VLLM_TOKENS + "_sum")
            token_samples = metric_delta(before, after, VLLM_TOKENS + "_count")
            if token_samples != count:
                tokens = None
            return {"source": "vllm:/metrics", "mean_ms": seconds * 1000 / count, "count": succeeded,
                    "computed_tokens": tokens / count if tokens is not None else None,
                    "tps": tokens / seconds if seconds and tokens else None}
    if engine in ("sglang", "auto"):
        count = metric_delta(before, after, SGLANG_TIME + "_count", "prefill_forward")
        seconds = metric_delta(before, after, SGLANG_TIME + "_sum", "prefill_forward")
        chunked = metric_delta(before, after, SGLANG_TIME + "_count", "chunked_prefill")
        if count == succeeded and seconds is not None and not chunked:
            return {"source": "sglang:/metrics prefill_forward", "mean_ms": seconds * 1000 / count,
                    "count": succeeded, "tps": None}
    return None


def summarize_values(values):
    return {"mean": statistics.mean(values) if values else None,
            "stdev": statistics.stdev(values) if len(values) >= 2 else None, "count": len(values)}


def concurrent_round(rows):
    """Count token arrivals in (latest first output, earliest last output]."""
    result = {"round": rows[0]["round"], "requests": len(rows), "start_s": None,
              "end_s": None, "tokens": None, "tps": None}
    if any(row["error"] is not None for row in rows):
        return {**result, "reason": "request_failed"}
    if len(rows) < 2:
        return {**result, "reason": "single_request"}
    streams = [row["output_events"] for row in rows]
    if not all(streams):
        return {**result, "reason": "missing_output"}

    start = max(events[0]["received_s"] for events in streams)
    end = min(events[-1]["received_s"] for events in streams)
    result.update(start_s=start, end_s=end)
    if end <= start:
        return {**result, "reason": "no_overlap"}

    total = 0
    for events in streams:
        for event in events:
            if start < event["received_s"] <= end:
                if event["tokens"] is None:
                    return {**result, "reason": "unknown_token_count"}
                total += event["tokens"]
    return {**result, "tokens": total, "tps": total / (end - start)}


def summarize(rows, duration, prefill):
    successful = [row for row in rows if row["error"] is None]
    stats = {}
    for name in STATS:
        values = [row[name] for row in successful if row[name] is not None]
        stats[name] = summarize_values(values)
    computed = [row["prefill_tokens"] for row in successful if row["prefill_tokens"] is not None]
    computed_mean = statistics.mean(computed) if computed and len(computed) == len(successful) else None
    if prefill and not stats["prefill_ms"]["count"]:
        computed_mean = prefill.get("computed_tokens")
        stats["prefill_ms"] = {"mean": prefill["mean_ms"], "stdev": None, "count": prefill["count"]}
        stats["prefill_tps"] = {"mean": prefill["tps"], "stdev": None,
                                "count": prefill["count"] if prefill["tps"] is not None else 0}
    measured_tokens = [row["completion_tokens"] for row in successful if row["completion_tokens"] is not None]
    checks = {key: sum(row["validation"].get(key) is True for row in successful)
              for key in ("json_ok", "schema_ok", "pattern_ok")
              if any(row["validation"].get(key) is not None for row in successful)}
    identity = [(row["sample_id"], row["prompt_sha256"]) for row in rows]
    return {"workload": rows[0]["workload"], "success": len(successful), "requests": len(rows),
            "computed_prompt_tokens": computed_mean,
            "duration_s": duration, "output_tps": sum(measured_tokens) / duration
            if successful and len(measured_tokens) == len(successful) else None,
            "prefill_source": "response timings" if any(row["prefill_ms"] is not None for row in successful)
            else prefill["source"] if prefill else None,
            "decode_sources": sorted({row["decode_source"] for row in successful if row["decode_source"]}),
            "stats": stats, "validation": checks,
            "workload_sha256": hashlib.sha256(json.dumps(identity).encode()).hexdigest()}


def execute_group(endpoint, api, metrics_endpoint, metrics_path, model, warm, measured, counter, args,
                  cache_policy, progress=None, *, engine=None):
    def trial(item, origin=None):
        return complete(endpoint, api, model, item[1], args.max_output_tokens, args.temperature, cache_policy,
                        event_origin=origin, engine=engine or args.engine)

    warm_rows = []
    for index, item in enumerate(warm, 1):
        if progress:
            progress("Warmup", index - 1, len(warm))
        warm_rows.append(request_record(*item, trial(item), counter, "warmup", index))
    if progress:
        progress("Measure", 0, len(measured))
    before = metric_snapshot(metrics_endpoint, metrics_path, model) if metrics_endpoint else None
    width = min(args.concurrency, len(measured))
    concurrent = width >= 2
    with ThreadPoolExecutor(max_workers=width) as pool:
        started = perf_counter()
        # Keep the pool continuously filled for Total. Rounds follow submission
        # order, and only a real overlap of every stream qualifies for a rate.
        origin = started if concurrent else None
        futures = [pool.submit(trial, item, origin) for item in measured]
        if progress:
            for done, _ in enumerate(as_completed(futures), 1):
                if done < len(futures):
                    progress("Measure", done, len(futures))
        completions = [future.result() for future in futures]
        duration = perf_counter() - started
    after = metric_snapshot(metrics_endpoint, metrics_path, model) if before is not None else None
    rows = [request_record(*item, completion, counter, "measure", index)
            for index, (item, completion) in enumerate(zip(measured, completions), 1)]
    prefill = engine_prefill(before, after, sum(row["error"] is None for row in rows), args.engine)
    summary = summarize(rows, duration, prefill)
    if concurrent:
        for index, (row, completion) in enumerate(zip(rows, completions)):
            row["round"] = index // width + 1
            row["output_events"] = completion.output_events
        rounds = [concurrent_round(rows[i:i + width]) for i in range(0, len(rows), width)]
        summary["concurrent_decode_rounds"] = rounds
        rates = [item["tps"] for item in rounds if item["tps"] is not None]
        summary["stats"]["concurrent_decode_tps"] = summarize_values(rates)
    summary["warmup_sha256"] = hashlib.sha256(json.dumps([row["prompt_sha256"] for row in warm_rows]).encode()).hexdigest()
    return warm_rows + rows, summary
