"""Measure token delivery using timestamps from the benchmark client."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import statistics
import string
from dataclasses import replace
from itertools import pairwise
from threading import Barrier
from time import perf_counter

from . import control
from .api import EndpointError, complete, count_chat_input, token_count
from .control import RequestPool
from .corpus import MAX_CONTEXT
from .ring import PromptPlan
from .tokenization import reference_count
from .workloads import Sample


WARMUP_ALPHABET = string.ascii_letters + string.digits
WARMUP_POLICY = "random_alphanumeric_5_v1"
CALIBRATED_PREFILL = "generation_ttfr_v1"
RAW_PREFILL = "raw_ttfr"
STATS = (
    "prompt_tokens", "completion_tokens", "ttfr_ms", "ttft_ms", "ttfo_ms", "e2e_ms", "decode_tps",
    "tpot_ms", "input_ttft_tps", "input_ttfr_tps", "cached_tokens",
    "prefill_estimate_tps", "prefill_delta_ms", "prefill_delta_tokens",
    "send_ms", "stream_wait_ms", "first_output_wait_ms", "input_after_send_tps",
    "first_batch_tokens", "decode_ms", "decode_window_tokens", "tail_ms",
)


def requests_per_workload(args):
    """The CLI's --requests counts full rounds at the selected concurrency."""
    return args.requests * args.concurrency


def load_warmup_size(args):
    """Run one full-width load round whenever warmups are enabled."""
    return args.concurrency if args.warmup and not args.no_load_warmup else 0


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
    """Count the post-first-output window or return an explicitly sourced estimate."""
    if result.output_events:
        start = result.output_events[0]["received_s"]
        increments = [e["tokens"] for e in result.output_events if e["received_s"] > start]
        if not increments:
            return None, None
        if all(n is not None for n in increments):
            return sum(increments), "stream_token_counts"
    if output_tokens is not None and result.first_usage_tokens and output_source == "server_usage":
        first = result.first_usage_tokens
        method = "first_event_usage"
    elif counter.tokenizer is not None:
        # A final usage total can include hidden reasoning before the first
        # arrival. Keep both endpoints of a text estimate in the same units.
        output_tokens = counter.count(result.reasoning + result.text)
        output_source = "retokenized_stream_text"
        first = counter.count(result.first_chunk)
        method = "retokenized_first_event"
    elif result.output_events and all(event["tokens"] is None for event in result.output_events):
        # The reference encoding estimates a share, not the target model's token count.
        # Count the entire stream once so a server's chunk boundaries cannot change it.
        full = result.reasoning + result.text
        if not full or not result.first_chunk or (result.reasoning_tokens and not result.reasoning):
            return None, None
        if output_tokens is not None and (output_tokens <= 1 or output_tokens > len(full.encode("utf-8"))
                                          or (result.reasoning_tokens or 0) > output_tokens):
            return None, None
        size, initial = reference_count(full), reference_count(result.first_chunk)
        if not 0 < initial < size:
            return None, None
        if output_tokens is None:
            return size - initial, "o200k_base:reference_only"
        if output_source != "server_usage":
            return None, None
        first = output_tokens * initial / size
        if not 1 <= first <= output_tokens - 1:
            return None, None
        method = "first_batch_o200k_share"
    else:
        return None, None
    if not 0 < first < output_tokens:
        return None, None
    return output_tokens - first, f"{output_source}:{method}"


def input_rate(tokens, duration_ms):
    """Convert a positive count and client interval in ms to tokens per second."""
    if tokens is not None and duration_ms is not None and tokens > 0 and duration_ms > 0:
        return 1000 * tokens / duration_ms
    return None


def warmup_prompts():
    """One independent stream per run, shared by workloads and failed attempts."""
    seen = set()
    while True:
        prompt = "".join(secrets.choice(WARMUP_ALPHABET) for _ in range(5))
        if prompt not in seen:
            seen.add(prompt)
            yield prompt


def generation_warmups(endpoint, api, model, workload, counter, args, progress, *, prompts=None):
    """Collect complete short requests with an observable first response."""
    target = args.warmup
    if prompts is None:
        prompts = warmup_prompts()
    attempts, valid = [], []
    while len(valid) < target and len(attempts) < 2 * target:
        if progress:
            progress("Calibrate", len(valid), target)
        prompt = next(prompts)
        sample = Sample("generation-warmup", workload, prompt, "speedbench:" + WARMUP_POLICY)
        result = complete(endpoint, api, model, prompt, 1, args.temperature, warmup=True)
        row = request_record(sample, prompt, result, counter, "warmup", len(attempts) + 1)
        if counter.tokenizer is not None:
            row["local_prompt_tokens"] = counter.count(prompt)
        if not row["error"]:
            if result.ttfr_ms is None or result.ttfr_ms <= 0:
                row["error"] = "Warmup returned no timed response"
            elif result.completion_tokens is not None and result.completion_tokens > 1:
                row["error"] = "Warmup exceeded the one-token cap"
            elif not row["prompt_tokens"]:
                row["error"] = "Warmup input token count unavailable"
        attempts.append(row)
        if not row["error"]:
            valid.append(row)

    baseline = {"target": target, "valid": len(valid), "attempts": len(attempts),
                "ttfr_ms": None, "prompt_tokens": None, "mad_ms": None}
    if target and len(valid) == target:
        # Select an observed pair. For even counts use the lower median.
        ordered = sorted(valid, key=lambda r: r["ttfr_ms"])
        middle = ordered[(target - 1) // 2]
        ms = middle["ttfr_ms"]
        baseline.update(ttfr_ms=ms, prompt_tokens=middle["prompt_tokens"],
                        local_prompt_tokens=middle.get("local_prompt_tokens"),
                        input_token_source=middle["input_token_source"], attempt=middle["index"],
                        mad_ms=statistics.median(abs(r["ttfr_ms"] - ms) for r in valid))
    return attempts, baseline


class StandardSizer:
    """Size prompts before the measured clock starts. Final chat usage is authoritative."""

    def __init__(self, endpoint, api, model, counter, args, notify):
        self.endpoint, self.api, self.model = endpoint, api, model
        self.counter, self.args, self.notify = counter, args, notify
        self.method = None
        self.overhead = None

    def begin(self, baseline, input_count=None):
        self.probes = self.tokenizations = 0
        self.input_count = input_count or (requests_per_workload(self.args) + load_warmup_size(self.args))
        if baseline.get("local_prompt_tokens") is not None and baseline.get("input_token_source") == "server_usage":
            self.method = "local_with_template_estimate"
            self.overhead = baseline["prompt_tokens"] - baseline["local_prompt_tokens"]

    def count(self, prompt):
        if self.overhead is not None:
            return self.counter.count(prompt) + self.overhead
        if self.method != "chat_usage":
            if self.tokenizations >= max(48, 24 * self.input_count):
                raise EndpointError(f"Cannot obtain a {self.args.input_tokens:,}-token input within the tokenization limit. "
                                    "Supply the model's --tokenizer or shorter tasks.")
            self.tokenizations += 1
            count = count_chat_input(self.endpoint, self.api, self.model, prompt)
            if count is not None:
                self.method = "chat_tokenize"
                return count
            if self.method == "chat_tokenize":
                raise EndpointError("The server stopped returning chat token counts during input sizing.")
            self.method = "chat_usage"
            self.notify("Chat token counting unavailable. Sizing uses extra one-token chat requests "
                        "outside the benchmark. These requests may be billed.")

        # Use a separate leading digit for sizing. A measured reference ID always
        # starts with 1..9. The rest of the text keeps exactly the same boundaries.
        if not re.match(r"^\[[1-9]-[0-9]{6}\] Reference", prompt):
            raise ValueError("Chat-only sizing needs reference context. Supply context or a local --tokenizer.")
        if self.probes >= 12 * self.input_count:
            raise EndpointError("Input sizing reached its request limit. Supply the model's --tokenizer.")
        self.probes += 1
        probe = "[0" + prompt[2:]
        result = complete(self.endpoint, self.api, self.model, probe, 1, self.args.temperature, warmup=True)
        if result.error or not result.prompt_tokens:
            reason = result.error or "missing usage.prompt_tokens"
            raise EndpointError(f"Cannot size a Standard input ({reason}).")
        if self.counter.tokenizer is not None:
            self.overhead = result.prompt_tokens - self.counter.count(probe)
            self.method = "local_with_template_estimate"
            return self.counter.count(prompt) + self.overhead
        return result.prompt_tokens

    def report(self):
        return {"method": self.method, "tokenize_calls": self.tokenizations,
                "chat_probes": self.probes, "template_estimate": self.overhead}


def calibrated_prefill(row, baseline):
    """Estimate marginal input throughput using matching TTFR endpoints."""
    if not baseline["target"]:
        row["prefill_estimate_tps"] = row["input_ttfr_tps"]
        return
    if baseline["ttfr_ms"] is None:
        row["prefill_issue"] = "warmup_incomplete"
    elif not row["prompt_tokens"] or row["input_token_source"] != baseline["input_token_source"]:
        row["prefill_issue"] = "incompatible_counts"
    elif row["prompt_tokens"] <= baseline["prompt_tokens"]:
        row["prefill_issue"] = "input_too_short"
    elif row["ttfr_ms"] is None or row["ttfr_ms"] <= baseline["ttfr_ms"]:
        row["prefill_issue"] = "nonpositive_time"
    else:
        delta_ms = row["ttfr_ms"] - baseline["ttfr_ms"]
        # Tiny denominators can turn normal timing jitter into extreme rates.
        if delta_ms <= 3 * baseline["mad_ms"]:
            row["prefill_issue"] = "unstable_time"
            return
        delta_tokens = row["prompt_tokens"] - baseline["prompt_tokens"]
        row.update(prefill_delta_ms=delta_ms, prefill_delta_tokens=delta_tokens,
                   prefill_estimate_tps=input_rate(delta_tokens, delta_ms))


def output_gap_ms(events):
    """Longest wait between two distinct output arrivals in this stream."""
    times = (event["received_s"] for event in events)
    return max(((b - a) * 1000 for a, b in pairwise(times) if b > a), default=None)


def timing_details(result, input_tokens):
    """Only subtract intervals bounded by timestamps from this request."""
    sent, first, ttft = result.send_ms, result.ttfr_ms, result.ttft_ms
    wait_ms = ttft - sent if sent is not None and ttft is not None else None
    arrivals = result.output_events
    batch = [e["tokens"] for e in arrivals if e["received_s"] == arrivals[0]["received_s"]]
    return {
        "send_ms": sent,
        "request_start_s": result.request_start_s,
        "first_response_s": result.first_response_s,
        "ttfr_ms": first,
        "stream_wait_ms": first - sent if first is not None and sent is not None else None,
        "first_output_wait_ms": ttft - first if ttft is not None and first is not None else None,
        "input_after_send_tps": input_rate(input_tokens, wait_ms),
        "input_ttfr_tps": input_rate(input_tokens, first),
        "input_ttft_tps": input_rate(input_tokens, ttft),
        "first_batch_tokens": sum(batch) if batch and None not in batch else None,
        "max_gap_ms": output_gap_ms(arrivals),
        "tail_ms": (result.elapsed_ms - result.e2e_ms
                    if result.e2e_ms is not None and result.elapsed_ms >= result.e2e_ms else None),
    }


def request_record(sample, prompt, result, counter, phase, index):
    if phase == "measure" and not result.error and isinstance(prompt, PromptPlan) and prompt.schema_reader:
        sample = replace(sample, schema=prompt.schema_reader())
    output = result.reasoning + result.text
    input_tokens, output_tokens = result.prompt_tokens, result.completion_tokens
    input_source = "server_usage" if input_tokens is not None else None
    output_source = "server_usage" if output_tokens is not None else None
    if output_tokens is None and result.output_events:
        counts = [event["tokens"] for event in result.output_events]
        if all(count is not None for count in counts):
            output_tokens, output_source = sum(counts), "stream_token_counts"
    if counter.tokenizer is not None:
        if input_tokens is None and (phase == "warmup" or sample.workload == "hard"):
            input_tokens = prompt.local_tokens if isinstance(prompt, PromptPlan) else counter.count(prompt)
            input_source = "retokenized_prompt_without_chat_template"
        if output_tokens is None and output:
            output_tokens, output_source = counter.count(output), "retokenized_stream_text"

    rate, tpot, decode_source, remaining = None, None, None, None
    decode_ms = result.e2e_ms - result.ttft_ms if result.chunks > 1 else None
    if decode_ms is not None and decode_ms > 0:
        remaining, decode_source = decode_tokens(result, output_tokens, output_source, counter)
        if remaining:
            rate, tpot = 1000 * remaining / decode_ms, decode_ms / remaining
    return {
        "phase": phase, "index": index, "workload": sample.workload, "sample_id": sample.id,
        "source": sample.source,
        "prompt_sha256": prompt.sha256 if isinstance(prompt, PromptPlan) else hashlib.sha256(prompt.encode()).hexdigest(),
        "prompt_chars": prompt.characters if isinstance(prompt, PromptPlan) else len(prompt),
        **({"source_fit": prompt.source_fit, "fragment_chars": prompt.fragment_chars}
           if isinstance(prompt, PromptPlan) and prompt.source_fit else {}),
        "output_chars": len(result.text), "prompt_tokens": input_tokens,
        "completion_tokens": output_tokens, "input_token_source": input_source,
        "output_token_source": output_source, "cached_tokens": result.cached_tokens,
        "reasoning_tokens": result.reasoning_tokens, "stream_events": result.chunks,
        **timing_details(result, input_tokens), "decode_ms": decode_ms,
        "decode_window_tokens": remaining if decode_source == "stream_token_counts" else None,
        "estimated_decode_window_tokens": remaining if decode_source != "stream_token_counts" else None,
        "first_usage_tokens": result.first_usage_tokens,
        "ttft_ms": result.ttft_ms, "ttfo_ms": result.ttfo_ms, "e2e_ms": result.e2e_ms,
        "elapsed_ms": result.elapsed_ms, "decode_tps": rate, "tpot_ms": tpot,
        "decode_source": decode_source,
        "prefill_estimate_tps": None, "prefill_delta_tokens": None, "prefill_delta_ms": None,
        "prefill_issue": None,
        "finish_reason": result.finish_reason,
        "error": result.error, "validation": validate(sample, result.text) if phase == "measure" and not result.error else {},
    }


def summarize_values(values):
    return {"mean": statistics.mean(values) if values else None,
            "stdev": statistics.stdev(values) if len(values) >= 2 else None, "count": len(values)}


def concurrent_prefill_round(rows, baseline):
    """Estimate aggregate input rate over the round's shared wall-clock interval."""
    result = {"round": rows[0]["round"], "requests": len(rows), "start_s": None,
              "end_s": None, "tokens": None, "duration_ms": None, "tps": None}
    if len(rows) < 2:
        return {**result, "reason": "single_request"}
    if any(row["error"] for row in rows):
        return {**result, "reason": "request_failed"}
    if any(row["request_start_s"] is None or row["first_response_s"] is None
           or row["first_response_s"] <= row["request_start_s"] for row in rows):
        return {**result, "reason": "missing_timing"}
    start = min(row["request_start_s"] for row in rows)
    end = max(row["first_response_s"] for row in rows)
    result.update(start_s=start, end_s=end)
    sources = {row["input_token_source"] for row in rows}
    if None in sources or len(sources) != 1 or any(not row["prompt_tokens"] for row in rows):
        return {**result, "reason": "incompatible_counts"}
    for row in rows:
        if row["prefill_estimate_tps"] is None:
            return {**result, "reason": row["prefill_issue"] or "invalid_prefill"}
    # Reuse each request's verified numerator. The streams run concurrently,
    # so the shared elapsed time carries only one baseline subtraction.
    calibrated = baseline["target"] > 0
    key = "prefill_delta_tokens" if calibrated else "prompt_tokens"
    tokens = sum(row[key] for row in rows)
    elapsed = (end - start) * 1000 - (baseline["ttfr_ms"] if calibrated else 0)
    result.update(tokens=tokens, duration_ms=elapsed)
    if elapsed <= 0:
        return {**result, "reason": "nonpositive_time"}
    if calibrated and elapsed <= 3 * baseline["mad_ms"]:
        return {**result, "reason": "unstable_time"}
    return {**result, "tps": input_rate(tokens, elapsed)}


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


def skipped_group(workload, args, message):
    """Report a data shortage without claiming any inference attempts."""
    stats = {name: summarize_values([]) for name in STATS}
    if args.concurrency > 1:
        stats.update(concurrent_decode_tps=summarize_values([]), concurrent_prefill_tps=summarize_values([]))
    return {"workload": workload, "rounds": 0, "requests": 0,
            "planned_requests": requests_per_workload(args), "success": 0,
            "stats": stats, "duration_s": 0, "output_tps": None, "thinking": None, "max_gap_ms": None,
            "validation": {}, "decode_sources": [], "missing_decode_counts": 0,
            "prefill_baseline": {}, "prefill_issues": ["insufficient_data"],
            "workload_sha256": None, "data_error": message}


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
    validation_counts = {key: sum(row["validation"].get(key) is not None for row in successful)
                         for key in checks}
    missing_counts = sum(bool(row["decode_ms"]) and row["decode_tps"] is None for row in successful)
    gaps = [row["max_gap_ms"] for row in successful if row["max_gap_ms"] is not None]
    identity = [(row["sample_id"], row["prompt_sha256"]) for row in rows]
    return {"workload": rows[0]["workload"], "success": len(successful), "requests": len(rows),
            "thinking": thinking_usage(successful),
            "duration_s": duration, "output_tps": sum(measured_tokens) / duration
            if successful and len(measured_tokens) == len(successful) else None,
            "decode_sources": sorted({row["decode_source"] for row in successful if row["decode_source"]}),
            "missing_decode_counts": missing_counts,
            "max_gap_ms": max(gaps, default=None),
            "stats": stats, "validation": checks, "validation_counts": validation_counts,
            "workload_sha256": hashlib.sha256(json.dumps(identity).encode()).hexdigest()}


def execute_group(endpoint, api, model, prepared, counter, args, warmups, progress=None):
    total = requests_per_workload(args)
    if len(prepared) != total + load_warmup_size(args):
        raise ValueError("Each measurement round needs exactly one input per concurrent request.")
    measured, load = prepared[:total], prepared[total:]
    width = args.concurrency
    gate = Barrier(width) if width > 1 else None

    def trial(item, origin):
        if gate is not None:
            gate.wait()
        return complete(endpoint, api, model, item[1], args.max_output_tokens, args.temperature,
                        event_origin=origin)

    active = []

    def run_round(batch, origin, offset=0):
        active.clear()
        # Only the current round needs complete prompt strings. Assemble before
        # releasing workers so per-request timings never include restoration.
        ready = [(sample, prompt.render() if isinstance(prompt, PromptPlan) else prompt)
                 for sample, prompt in batch]
        for index, item in enumerate(ready, offset + 1):
            active.append((index, control.submit(pool, trial, item, origin)))
        # Drain every stream before the next round. Preserve submission order.
        return [control.result(future) for _, future in active]

    warm_rows, baseline = warmups
    completions, load_results = {}, []
    started = None
    interrupted = False
    with RequestPool(max_workers=width) as pool:
        try:
            if load:
                if progress:
                    progress("Load warmup", 0, 1)
                load_results = run_round(load, None)
                active.clear()
            if progress:
                progress("Rounds", 0, args.requests)
            started = perf_counter()
            for step in range(args.requests):
                batch = measured[step * width:(step + 1) * width]
                completed = run_round(batch, started, step * width)
                completions.update((i, result) for (i, _), result in zip(active, completed))
                active.clear()
                if progress and step + 1 < args.requests:
                    progress("Rounds", step + 1, args.requests)
            duration = perf_counter() - started
        except KeyboardInterrupt:
            control.cancel()
            if started is None:
                raise
            duration = perf_counter() - started
            # A later submitted stream can finish before the one being waited on.
            # Never count partial stream contents or cancellation errors as results.
            for index, future in active:
                if future.done() and not future.cancelled() and future.exception() is None:
                    result = future.result()
                    if not result.error:
                        completions[index] = result
                else:
                    future.cancel()
            if not completions:
                raise
            interrupted = True
        finally:
            # Release any waiting workers if submission is interrupted mid-round.
            if gate is not None:
                gate.abort()
    # Defer record building until after measurement, including for the load round.
    def record(item, completion, phase, index):
        rejected = False
        # The Hard reserve is a guard band, not an observed template count.
        # Reject actual overruns even if the endpoint accepts a larger context.
        if (not completion.error and completion.prompt_tokens is not None
                and completion.prompt_tokens + max(args.max_output_tokens, completion.completion_tokens or 0)
                > MAX_CONTEXT):
            completion.error = (f"Server input {completion.prompt_tokens:,} plus output budget or generated "
                                f"tokens exceeds the {MAX_CONTEXT:,}-token limit. Reduce --input-tokens.")
            rejected = True
        elif not args.hard and not completion.error and completion.prompt_tokens != args.input_tokens:
            actual = completion.prompt_tokens if completion.prompt_tokens is not None else "unavailable"
            completion.error = f"Standard requires usage.prompt_tokens={args.input_tokens}, received {actual}"
            rejected = True
        return request_record(*item, completion, counter, phase, index), rejected

    load_rows = [record(item, result, "load_warmup", index)[0]
                 for index, (item, result) in enumerate(zip(load, load_results), 1)]
    rows = []
    rejected = 0
    for index, completion in sorted(completions.items()):
        item = measured[index - 1]
        row, invalid = record(item, completion, "measure", index)
        rejected += invalid
        row["round"] = (index - 1) // width + 1
        row["output_events"] = completion.output_events
        if not row["error"]:
            calibrated_prefill(row, baseline)
        rows.append(row)
    summary = summarize(rows, duration)
    summary["rounds"] = len(rows) // width
    if interrupted:
        summary.update(interrupted=True, planned_requests=total, planned_rounds=args.requests)
    summary["load_warmup"] = {"requests": len(load_rows),
                              "success": sum(row["error"] is None for row in load_rows)}
    summary["input_rejections"] = rejected
    if not args.hard:
        summary["required_input"] = args.input_tokens
    summary["prefill_baseline"] = baseline
    summary["prefill_issues"] = sorted({row["prefill_issue"] for row in rows if row["prefill_issue"]})
    if width > 1:
        batches = [rows[i:i + width] for i in range(0, len(rows), width)]
        for metric, rounds in (
            ("concurrent_decode", [concurrent_round(batch) for batch in batches]),
            ("concurrent_prefill", [concurrent_prefill_round(batch, baseline) for batch in batches]),
        ):
            if len(batches[-1]) != width:
                # A partial batch cannot stand in for the planned concurrency.
                partial = rounds[-1]
                partial.update(start_s=None, end_s=None, tps=None, tokens=None, reason="interrupted")
                if "duration_ms" in partial:
                    partial["duration_ms"] = None
            summary[metric + "_rounds"] = rounds
            rates = [item["tps"] for item in rounds if item["tps"] is not None]
            summary["stats"][metric + "_tps"] = summarize_values(rates)
    # Preserve the actual attempt history, including any retries.
    hashes = [row["prompt_sha256"] for row in warm_rows]
    summary["warmup_sha256"] = hashlib.sha256(json.dumps(hashes).encode()).hexdigest()
    if args.warmup:
        summary["warmup_policy"] = WARMUP_POLICY
    return warm_rows + load_rows + rows, summary
