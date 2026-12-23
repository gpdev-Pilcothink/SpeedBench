"""Measure token delivery using timestamps from the benchmark client."""

from __future__ import annotations

import hashlib
import json
import re
import statistics
from concurrent.futures import ThreadPoolExecutor, as_completed
from time import perf_counter

from .api import complete, token_count


STATS = (
    "prompt_tokens", "completion_tokens", "ttft_ms", "ttfo_ms", "e2e_ms", "decode_tps",
    "tpot_ms", "input_ttft_tps", "cached_tokens",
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


def decode_tokens(result, output_tokens, output_source, counter):
    """Count only tokens delivered after the first output timestamp."""
    if result.output_events:
        start = result.output_events[0]["received_s"]
        increments = [e["tokens"] for e in result.output_events if e["received_s"] > start]
        if increments and all(n is not None for n in increments):
            return sum(increments), "stream_token_counts"
    if output_tokens is None:
        return None, None
    if result.first_usage_tokens and output_source == "server_usage":
        first = result.first_usage_tokens
        method = "first_event_usage"
    elif counter.tokenizer is not None:
        # A final usage total can include hidden reasoning before the first
        # arrival. Keep both endpoints of a text estimate in the same units.
        output_tokens = counter.count(result.reasoning + result.text)
        output_source = "retokenized_stream_text"
        first = counter.count(result.first_chunk)
        method = "retokenized_first_event"
    else:
        return None, None
    if not 0 < first < output_tokens:
        return None, None
    return output_tokens - first, f"{output_source}:{method}"


def input_ttft_rate(tokens, ttft_ms):
    """Effective input throughput, including network, queue and first output latency."""
    if tokens is not None and ttft_ms is not None and tokens > 0 and ttft_ms > 0:
        return 1000 * tokens / ttft_ms
    return None


def request_record(sample, prompt, result, counter, phase, index):
    output = result.reasoning + result.text
    input_tokens, output_tokens = result.prompt_tokens, result.completion_tokens
    input_source = "server_usage" if input_tokens is not None else None
    output_source = "server_usage" if output_tokens is not None else None
    if output_tokens is None and result.output_events:
        counts = [event["tokens"] for event in result.output_events]
        if all(count is not None for count in counts):
            output_tokens, output_source = sum(counts), "stream_token_counts"
    if counter.tokenizer is not None:
        if input_tokens is None:
            input_tokens, input_source = counter.count(prompt), "retokenized_prompt_without_chat_template"
        if output_tokens is None and output:
            output_tokens, output_source = counter.count(output), "retokenized_stream_text"

    rate, tpot, decode_source, remaining = None, None, None, None
    if result.chunks > 1:
        elapsed = (result.e2e_ms - result.ttft_ms) / 1000
        remaining, decode_source = decode_tokens(result, output_tokens, output_source, counter)
        if elapsed > 0 and remaining:
            rate, tpot = remaining / elapsed, 1000 * elapsed / remaining
    return {
        "phase": phase, "index": index, "workload": sample.workload, "sample_id": sample.id,
        "source": sample.source, "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
        "prompt_chars": len(prompt), "output_chars": len(result.text), "prompt_tokens": input_tokens,
        "completion_tokens": output_tokens, "input_token_source": input_source,
        "output_token_source": output_source, "cached_tokens": result.cached_tokens,
        "reasoning_tokens": result.reasoning_tokens, "stream_events": result.chunks,
        "decode_window_tokens": remaining, "first_usage_tokens": result.first_usage_tokens,
        "ttft_ms": result.ttft_ms, "ttfo_ms": result.ttfo_ms, "e2e_ms": result.e2e_ms,
        "elapsed_ms": result.elapsed_ms, "decode_tps": rate, "tpot_ms": tpot,
        "decode_source": decode_source, "input_ttft_tps": input_ttft_rate(input_tokens, result.ttft_ms),
        "finish_reason": result.finish_reason,
        "error": result.error, "validation": {} if result.error else validate(sample, result.text),
    }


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


def thinking_usage(successful):
    """Aggregate only paired server counts, weighting requests by output length."""
    reasoning = total = 0
    for row in successful:
        thought = token_count(row.get("reasoning_tokens"))
        output = token_count(row.get("completion_tokens"))
        if (row.get("output_token_source") != "server_usage" or thought is None
                or output is None or thought > output):
            return None
        reasoning += thought
        total += output
    if total == 0:
        return None
    return {"reasoning_tokens": reasoning, "completion_tokens": total, "percent": 100 * reasoning / total}


def summarize(rows, duration):
    successful = [row for row in rows if row["error"] is None]
    stats = {}
    for name in STATS:
        values = [row[name] for row in successful if row[name] is not None]
        stats[name] = summarize_values(values)
    measured_tokens = [row["completion_tokens"] for row in successful if row["completion_tokens"] is not None]
    checks = {key: sum(row["validation"].get(key) is True for row in successful)
              for key in ("json_ok", "schema_ok", "pattern_ok")
              if any(row["validation"].get(key) is not None for row in successful)}
    missing_counts = sum(row["stream_events"] > 1 and row["decode_window_tokens"] is None for row in successful)
    identity = [(row["sample_id"], row["prompt_sha256"]) for row in rows]
    return {"workload": rows[0]["workload"], "success": len(successful), "requests": len(rows),
            "thinking": thinking_usage(successful),
            "duration_s": duration, "output_tps": sum(measured_tokens) / duration
            if successful and len(measured_tokens) == len(successful) else None,
            "decode_sources": sorted({row["decode_source"] for row in successful if row["decode_source"]}),
            "missing_decode_counts": missing_counts,
            "stats": stats, "validation": checks,
            "workload_sha256": hashlib.sha256(json.dumps(identity).encode()).hexdigest()}


def execute_group(endpoint, api, model, warm, measured, counter, args,
                  cache_policy, progress=None, *, engine=None):
    engine = engine or args.engine

    def trial(item, origin=None):
        return complete(endpoint, api, model, item[1], args.max_output_tokens, args.temperature, cache_policy,
                        event_origin=origin, engine=engine, exact_tg=args.exact_tg)

    warm_rows = []
    for index, item in enumerate(warm, 1):
        if progress:
            progress("Warmup", index - 1, len(warm))
        warm_rows.append(request_record(*item, trial(item), counter, "warmup", index))
    if progress:
        progress("Measure", 0, len(measured))
    width = min(args.concurrency, len(measured))
    concurrent = width >= 2
    with ThreadPoolExecutor(max_workers=width) as pool:
        started = perf_counter()
        # Keep the pool continuously filled for Total. Rounds follow submission
        # order, and only a real overlap of every stream qualifies for a rate.
        futures = [pool.submit(trial, item, started) for item in measured]
        if progress:
            for done, _ in enumerate(as_completed(futures), 1):
                if done < len(futures):
                    progress("Measure", done, len(futures))
        completions = [future.result() for future in futures]
        duration = perf_counter() - started
    rows = [request_record(*item, completion, counter, "measure", index)
            for index, (item, completion) in enumerate(zip(measured, completions), 1)]
    summary = summarize(rows, duration)
    for index, (row, completion) in enumerate(zip(rows, completions)):
        row["output_events"] = completion.output_events
        if concurrent:
            row["round"] = index // width + 1
    if concurrent:
        rounds = [concurrent_round(rows[i:i + width]) for i in range(0, len(rows), width)]
        summary["concurrent_decode_rounds"] = rounds
        rates = [item["tps"] for item in rounds if item["tps"] is not None]
        summary["stats"]["concurrent_decode_tps"] = summarize_values(rates)
    summary["warmup_sha256"] = hashlib.sha256(json.dumps([row["prompt_sha256"] for row in warm_rows]).encode()).hexdigest()
    return warm_rows + rows, summary
