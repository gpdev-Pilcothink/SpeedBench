import csv
import io
import json
import math
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from speedbench import api, benchmark, cli, console, report
from speedbench.workloads import Sample, TokenCounter


def stream(*points, error=None):
    events = [{"received_s": time, "tokens": tokens} for time, tokens in points]
    return {"round": 1, "error": error, "output_events": events}


class SharedWindowTests(unittest.TestCase):
    def test_open_start_closed_end_and_multi_token_events(self):
        a = stream((1, 9), (3, 7), (4, 3), (9, 2), (11, 10))
        b = stream((3, 5), (6, 1), (9, 6))
        result = benchmark.concurrent_round([a, b])
        self.assertEqual((result["start_s"], result["end_s"]), (3, 9))
        self.assertEqual(result["tokens"], 12)
        self.assertEqual(result["tps"], 2)

    def test_intersection_of_all_streams_and_tied_timestamps(self):
        a = stream((1, None), (4, 5), (5, 2), (5, 3), (9, 7))
        b = stream((2, 6), (6, 1), (10, None))
        c = stream((4, 1), (7, 3))
        result = benchmark.concurrent_round([a, b, c])
        self.assertEqual(result["tokens"], 9)
        self.assertEqual(result["tps"], 3)

    def test_invalid_rounds(self):
        good = stream((1, 2), (4, 3))
        cases = (
            (stream((4, 3), (6, 1)), "no_overlap"),
            (stream((5, 1), (8, 2)), "no_overlap"),
            (stream((2, 1)), "no_overlap"),
            (stream((2, 1), (3, None)), "unknown_token_count"),
            (stream((2, 1), (3, 1), error="interrupted"), "request_failed"),
            (stream(), "missing_output"),
        )
        for other, reason in cases:
            with self.subTest(reason=reason):
                result = benchmark.concurrent_round([good, other])
                self.assertIsNone(result["tps"])
                self.assertEqual(result["reason"], reason)


class ConcurrentPrefillTests(unittest.TestCase):
    def row(self, start, end, count=1024):
        return {"round": 1, "error": None, "request_start_s": start, "first_response_s": end,
                "ttfr_ms": (end - start) * 1000, "prompt_tokens": count, "input_token_source": "server_usage",
                "input_ttfr_tps": count / (end - start), "prefill_issue": None, "prefill_estimate_tps": None}

    def test_staggered_starts_subtract_one_time_baseline_and_two_input_baselines(self):
        rows = [self.row(10, 10.6), self.row(10.2, 10.7)]
        base = {"target": 3, "ttfr_ms": 100, "prompt_tokens": 24, "mad_ms": 2,
                "input_token_source": "server_usage"}
        for row in rows:
            benchmark.calibrated_prefill(row, base)
        self.assertAlmostEqual(rows[0]["prefill_estimate_tps"], 2000)
        self.assertAlmostEqual(rows[1]["prefill_estimate_tps"], 2500)
        result = benchmark.concurrent_prefill_round(rows, base)
        self.assertEqual((result["start_s"], result["end_s"], result["tokens"]), (10, 10.7, 2000))
        self.assertAlmostEqual(result["duration_ms"], 600)
        self.assertAlmostEqual(result["tps"], 2000 / .6)
        rows[0]["prefill_estimate_tps"] = None
        rows[0]["prefill_issue"] = "unstable_time"
        self.assertEqual(benchmark.concurrent_prefill_round(rows, base)["reason"], "unstable_time")

    def test_raw_mixed_lengths_and_invalid_inputs(self):
        rows = [self.row(1, 3, 1600), self.row(1.5, 2, 400)]
        base = {"target": 0}
        for row in rows:
            benchmark.calibrated_prefill(row, base)
        self.assertEqual(benchmark.concurrent_prefill_round(rows, base)["tps"], 1000)
        for change in ({"error": "failed"}, {"input_token_source": "local"}, {"request_start_s": None},
                       {"first_response_s": None}, {"prompt_tokens": None}):
            bad = [rows[0], {**rows[1], **change}]
            self.assertIsNone(benchmark.concurrent_prefill_round(bad, base)["tps"])
        self.assertIsNone(benchmark.concurrent_prefill_round(rows[:1], base)["tps"])


class EventAccountingTests(unittest.TestCase):
    def simulate(self, frames, start=10, origin=8, send_time=0, warmup=False):
        endpoint = api.Endpoint("http://localhost", 120)
        payloads = []

        @contextmanager
        def response(method, path, body, **kwargs):
            payloads.append(json.loads(body))
            kwargs["on_sent"](start + send_time)
            yield io.BytesIO()

        # Inject receipts at known times on the same monotonic clock as the workload.
        events = [(time, json.dumps(event).encode()) for time, event in frames]
        events.append((frames[-1][0] + 1, b"[DONE]"))
        times = [start, frames[-1][0] + 2]
        with patch.object(endpoint, "open", response), patch.object(api, "sse_events", return_value=events), \
                patch.object(api, "perf_counter", side_effect=times):
            completion = api.complete(endpoint, "/v1", "test", "question", 128, 0,
                                      event_origin=origin, warmup=warmup)
        self.assertIsNone(completion.error)
        return completion, payloads[0]

    def test_ttfr_ignores_metadata_and_allows_role_only_warmup(self):
        result, _ = self.simulate([
            (10.1, {"choices": [], "usage": {"prompt_tokens": 32}}),
            (10.2, {"choices": [{"delta": {}}]}),
            (10.5, {"choices": [{"delta": {"role": "assistant", "content": ""}}]}),
            (10.7, {"choices": [{"delta": {}, "finish_reason": "length"}]}),
            (11, {"choices": [], "usage": {"prompt_tokens": 32, "completion_tokens": 1}}),
        ], warmup=True)
        self.assertEqual(result.ttfr_ms, 500)
        self.assertEqual((result.request_start_s, result.first_response_s), (2, 2.5))
        self.assertIsNone(result.ttft_ms)
        self.assertEqual(result.output_events, [])

    def test_one_read_one_timestamp_even_with_split_lines_and_mixed_newlines(self):
        class Body:
            blocks = iter([b": heartbeat\r\ndata: fir", b"st\r\n\r\ndata: second\n\ndata: th",
                           b"ird\ndata: line\n\n", b"data: [DONE]", b""])

            def read1(self, size):
                return next(self.blocks)

        with patch.object(api, "perf_counter", side_effect=[11, 12, 13, 14]):
            self.assertEqual(list(api.sse_events(Body())), [
                (12, b"first"), (12, b"second"), (13, b"third\nline"), (14, b"[DONE]")])

    def test_all_output_in_one_read_has_no_decode_window(self):
        result, _ = self.simulate([
            (11, {"choices": [{"delta": {"content": "first"}}], "usage": {"completion_tokens": 5}}),
            (11, {"choices": [{"delta": {"content": "second"}}], "usage": {"completion_tokens": 25}}),
            (12, {"choices": [], "usage": {"completion_tokens": 26}}),
        ])
        row = benchmark.request_record(Sample("a", "code", "test", "demo"), "test", result,
                                       TokenCounter(None), "measure", 1)
        self.assertIsNone(row["decode_tps"])
        self.assertIsNone(row["decode_window_tokens"])
        self.assertIsNone(row["max_gap_ms"])
        self.assertEqual(row["first_batch_tokens"], 25)
        self.assertEqual(row["completion_tokens"], 26)

    def test_send_stream_and_decode_intervals_are_disjoint(self):
        result, _ = self.simulate([
            (10.5, {"choices": [{"delta": {"role": "assistant"}}]}),
            (11.25, {"choices": [{"delta": {"reasoning": "a"}}], "usage": {"completion_tokens": 3}}),
            (11.5, {"choices": [{"delta": {"content": "b"}}], "usage": {"completion_tokens": 8}}),
            (12.5, {"choices": [{"delta": {"content": "c"}}], "usage": {"completion_tokens": 13}}),
            (14, {"choices": [], "usage": {"prompt_tokens": 1000, "completion_tokens": 13}}),
        ], send_time=0.25)
        row = benchmark.request_record(Sample("a", "code", "test", "demo"), "test", result,
                                       TokenCounter(None), "measure", 1)
        self.assertEqual((row["send_ms"], row["stream_wait_ms"], row["first_output_wait_ms"]),
                         (250, 250, 750))
        self.assertEqual(row["ttft_ms"], 1250)
        self.assertEqual(row["ttfr_ms"], 500)
        self.assertEqual(row["input_ttfr_tps"], 2000)
        self.assertEqual(row["input_ttft_tps"], 800)
        self.assertEqual(row["input_after_send_tps"], 1000)
        self.assertEqual(row["decode_ms"], 1250)
        self.assertEqual(row["max_gap_ms"], 1000)
        self.assertEqual(row["decode_tps"], 8)
        self.assertEqual(row["tail_ms"], 3500)

    def test_cumulative_usage_and_shared_clock_include_reasoning_only_once(self):
        frames = [
            (11, {"choices": [{"delta": {"role": "assistant", "content": ""}}]}),
            (12, {"choices": [{"delta": {"reasoning": "abc"}}], "usage": {"completion_tokens": 2}}),
            (14, {"choices": [{"delta": {"reasoning_content": "x", "content": "a"}}],
                  "usage": {"completion_tokens": 7}}),
            (15, {"choices": [{"delta": {"content": "b"}}], "usage": {"completion_tokens": 9}}),
            (16, {"choices": [{"delta": {}, "finish_reason": "length"}]}),
            (18, {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 9}}),
        ]
        result, payload = self.simulate(frames)
        self.assertEqual(payload["stream_options"], {"include_usage": True})
        self.assertEqual(result.output_events, stream((4, 2), (6, 5), (7, 2))["output_events"])
        self.assertEqual((result.ttft_ms, result.e2e_ms), (2000, 5000))
        self.assertEqual(result.completion_tokens, 9)
        single, request = self.simulate(frames, origin=None)
        self.assertEqual(request, payload)
        self.assertEqual(single.output_events, stream((2, 2), (4, 5), (5, 2))["output_events"])

    def test_decode_excludes_entire_first_timestamp_and_late_usage(self):
        result, _ = self.simulate([
            (11, {"choices": [{"delta": {"role": "assistant"}}], "usage": {"completion_tokens": 1}}),
            (12, {"choices": [{"delta": {"reasoning": "a"}}], "usage": {"completion_tokens": 6}}),
            (12, {"choices": [{"delta": {"reasoning": "b"}}], "usage": {"completion_tokens": 10}}),
            (13, {"choices": [{"delta": {"content": "c"}}], "usage": {"completion_tokens": 90}}),
            (14, {"choices": [], "usage": {"completion_tokens": 128}}),
        ], origin=None)
        row = benchmark.request_record(Sample("a", "code", "test", "demo"), "test", result,
                                       TokenCounter(None), "measure", 1)
        self.assertEqual(row["decode_tps"], 80)
        self.assertEqual(row["decode_window_tokens"], 80)
        self.assertEqual(row["tpot_ms"], 12.5)
        self.assertEqual(row["completion_tokens"], 128)

    def test_only_arrival_times_and_token_counts_affect_rates(self):
        frames = [
            (11, {"choices": [{"delta": {"reasoning": "first batch"}}],
                  "usage": {"completion_tokens": 5}}),
            (11.25, {"choices": [{"delta": {"content": "next batch"}}],
                     "usage": {"completion_tokens": 25}}),
            (13, {"choices": [], "usage": {"prompt_tokens": 1024, "completion_tokens": 25,
                                           "prompt_time": 0.01, "completion_time": 0.1},
                  "timings": {"prompt_n": 1024, "prompt_ms": 2, "predicted_n": 25, "predicted_ms": 13},
                  "metrics": {"time_to_first_token_ms": 5, "generation_time_ms": 8}}),
        ]
        result, _ = self.simulate(frames)
        row = benchmark.request_record(Sample("a", "code", "test", "demo"), "test", result,
                                       TokenCounter(None), "measure", 1)
        self.assertEqual(row["decode_source"], "stream_token_counts")
        self.assertEqual(row["decode_tps"], 80)
        self.assertEqual(row["tpot_ms"], 12.5)
        self.assertEqual(row["ttft_ms"], 1000)
        self.assertEqual(row["input_ttft_tps"], 1024)
        self.assertFalse(any(k.startswith("engine_") for k in row))

    def test_decode_without_server_counts_never_assumes_a_single_first_token(self):
        result, _ = self.simulate([
            (12, {"choices": [{"delta": {"content": "first"}}]}),
            (13, {"choices": [{"delta": {"content": "second"}}]}),
            (14, {"choices": [], "usage": {"completion_tokens": 128}}),
        ], origin=None)
        count, source = benchmark.decode_tokens(result, 128, "server_usage", TokenCounter(None))
        self.assertIsNone(count)
        self.assertIsNone(source)

    def test_final_usage_and_local_estimates_are_never_assigned_to_events(self):
        result, _ = self.simulate([
            (12, {"choices": [{"delta": {"content": "hello"}}]}),
            (13, {"choices": [{"delta": {"content": "world"}}]}),
            (14, {"choices": [], "usage": {"completion_tokens": 8}}),
        ])
        self.assertEqual(result.output_events, stream((4, None), (5, None))["output_events"])
        self.assertEqual(result.completion_tokens, 8)

    def test_final_usage_estimate_excludes_the_entire_first_read_and_never_enters_overlap(self):
        result, _ = self.simulate([
            (11, {"choices": [{"delta": {"reasoning": "abc"}}]}),
            (11, {"choices": [{"delta": {"reasoning": "한"}}]}),
            (13, {"choices": [{"delta": {"content": "defghi"}}]}),
            (14, {"choices": [], "usage": {"completion_tokens": 8}}),
        ])
        row = benchmark.request_record(Sample("a", "code", "test", "demo"), "test", result,
                                       TokenCounter(None), "measure", 1)
        self.assertIsNone(row["decode_window_tokens"])
        self.assertIsNone(row["first_batch_tokens"])
        self.assertEqual(row["estimated_decode_window_tokens"], 4)
        self.assertEqual(row["decode_tps"], 2)
        self.assertEqual(row["tpot_ms"], 500)
        self.assertEqual(row["completion_tokens"], 8)
        self.assertTrue(all(e["tokens"] is None for e in result.output_events))
        pair = [dict(row, round=1, output_events=result.output_events), stream((3, 3), (5, 8))]
        self.assertEqual(benchmark.concurrent_round(pair)["reason"], "unknown_token_count")

    def test_unstreamed_reasoning_never_inflates_estimated_decode(self):
        result, _ = self.simulate([
            (11, {"choices": [{"delta": {"content": "hello"}}]}),
            (12, {"choices": [{"delta": {"content": " world"}}]}),
            (13, {"choices": [], "usage": {"completion_tokens": 10,
                                           "completion_tokens_details": {"reasoning_tokens": 6}}}),
        ])
        self.assertEqual(benchmark.decode_tokens(result, 10, "server_usage", TokenCounter(None)), (None, None))

    def test_local_estimate_counts_only_streamed_text_after_first_arrival(self):
        result, _ = self.simulate([
            (11, {"choices": [{"delta": {"content": "first batch"}}]}),
            (12, {"choices": [{"delta": {"content": " two tokens"}}]}),
            (13, {"choices": [], "usage": {"completion_tokens": 104,
                                          "completion_tokens_details": {"reasoning_tokens": 100}}}),
        ])
        class WordCounter:
            tokenizer = True

            def count(self, text):
                return len(text.split())

        row = benchmark.request_record(Sample("a", "code", "test", "demo"), "test", result,
                                       WordCounter(), "measure", 1)
        self.assertEqual(row["completion_tokens"], 104)
        self.assertEqual(row["decode_tps"], 2)
        self.assertIn("retokenized", row["decode_source"])
        self.assertEqual([event["tokens"] for event in result.output_events], [None, None])

    def test_partial_usage_is_never_a_final_total(self):
        for ids, expected in (([2, 3, 4], 5), (None, None)):
            result, _ = self.simulate([
                (11, {"choices": [{"delta": {"content": "a"}}], "usage": {"completion_tokens": 2}}),
                (12, {"choices": [{"delta": {"content": "b"}, "token_ids": ids}]}),
            ])
            row = benchmark.request_record(Sample("a", "code", "test", "demo"), "test", result,
                                           TokenCounter(None), "measure", 1)
            self.assertEqual(row["completion_tokens"], expected)
            self.assertEqual(row["decode_tps"], 3 if ids else None)

    def test_metadata_only_does_not_create_or_inflate_output(self):
        result, _ = self.simulate([
            (11, {"choices": [{"delta": {"content": "a"}}], "usage": {"completion_tokens": 1}}),
            (12, {"choices": [{"delta": {"content": ""}}], "usage": {"completion_tokens": 3}}),
            (14, {"choices": [{"delta": {"content": "b"}}], "usage": {"completion_tokens": 5}}),
            (15, {"choices": [], "usage": {"completion_tokens": 6}}),
        ])
        self.assertEqual(result.output_events, stream((3, 1), (6, 2))["output_events"])
        self.assertEqual(result.completion_tokens, 6)

    def test_optional_token_ids_and_unrelated_timing_fields(self):
        result, payload = self.simulate([
            (11, {"choices": [{"delta": {"content": "a"}}], "timings": {"predicted_n": 2}}),
            (12, {"choices": [{"delta": {"content": "b"}}], "timings": {"predicted_n": 6}}),
        ])
        self.assertNotIn("timings_per_token", payload)
        self.assertEqual(result.output_events, stream((3, None), (4, None))["output_events"])
        direct, _ = self.simulate([
            (11, {"choices": [{"delta": {"content": "a"}, "token_ids": [11, 12]}]}),
            (12, {"choices": [{"delta": {"content": "b", "token_ids": [13, 14, 15]}}]}),
        ])
        self.assertEqual(direct.output_events, stream((3, 2), (4, 3))["output_events"])

    def test_gaps_or_invalid_counters_do_not_create_token_bursts(self):
        result, _ = self.simulate([
            (i + 11, {"choices": [{"delta": {"content": "x"}}], "usage": {"completion_tokens": value}})
            for i, value in enumerate((2, None, 7, 12, 10))
        ])
        self.assertEqual([e["tokens"] for e in result.output_events], [2, None, None, 5, None])


class RoundAggregationTests(unittest.TestCase):
    def test_each_full_batch_finishes_before_the_next_is_submitted(self):
        args = cli.parser().parse_args(["run", "--requests", "2", "--concurrency", "3", "--warmup", "0"])
        items = [(Sample(str(i), "prose", str(i), "demo"), str(i)) for i in range(6)]
        actions = []

        class Pending:
            def __init__(self, item):
                self.name = item[1]

            def result(self):
                actions.append("finish " + self.name)
                return api.Completion(error="failed")  # Failure still closes the round.

        def submit(trial, item, origin):
            actions.append("submit " + item[1])
            return Pending(item)

        with patch.object(benchmark, "RequestPool") as pool:
            pool.return_value.__enter__.return_value.submit.side_effect = submit
            rows, result = benchmark.execute_group(None, "/v1", "test", items, TokenCounter(None), args,
                                                   ([], {"target": 0}))
        self.assertEqual(actions, [
            "submit 0", "submit 1", "submit 2", "finish 0", "finish 1", "finish 2",
            "submit 3", "submit 4", "submit 5", "finish 3", "finish 4", "finish 5",
        ])
        self.assertEqual([row["round"] for row in rows], [1, 1, 1, 2, 2, 2])
        self.assertEqual(result["stats"]["concurrent_decode_tps"]["count"], 0)
        with self.assertRaisesRegex(ValueError, "round"):
            benchmark.execute_group(None, "/v1", "test", items[:-1], TokenCounter(None), args,
                                    ([], {"target": 0}))

    def test_random_warmup_skips_duplicate_draws(self):
        with patch.object(benchmark.secrets, "choice", side_effect="aZ902aZ902Yx1L3"):
            prompts = benchmark.warmup_prompts()
            self.assertEqual([next(prompts), next(prompts)], ["aZ902", "Yx1L3"])

    def test_random_warmup_keeps_the_template_and_ttfr_counts_paired(self):
        class Counter:
            tokenizer = True

            def count(self, text):
                return {"aaa01": 2, "bb003": 4, "Xy123": 3}[text]

        args = cli.parser().parse_args(["run"])
        replies = [api.Completion(ttfr_ms=ms, prompt_tokens=count, completion_tokens=1)
                   for ms, count in [(90, 32), (75, 34), (70, 33)]]
        counter = Counter()
        with patch.object(benchmark, "complete", side_effect=replies):
            _, base = benchmark.generation_warmups(None, "/v1", "m", "prose", counter, args, None,
                                                   prompts=iter(["aaa01", "bb003", "Xy123"]))
        self.assertEqual((base["attempt"], base["ttfr_ms"], base["prompt_tokens"]), (2, 75, 34))
        sizer = benchmark.StandardSizer(None, "/v1", "m", counter, args, None)
        sizer.begin(base)
        self.assertEqual(sizer.overhead, 30)
        row = {"prompt_tokens": 1024, "input_token_source": "server_usage", "ttfr_ms": 575}
        benchmark.calibrated_prefill(row, base)
        self.assertEqual(row["prefill_estimate_tps"], (1024 - 34) / .5)

    def test_round_means_failure_exclusion_and_existing_rates(self):
        # Durations differ to distinguish the mean of round rates from a pooled rate.
        points = [
            [(1, 2), (4, 3), (9, 2), (11, 3)], [(3, 1), (6, 1), (9, 6)],
            [(12, 1), (14, 3)], [(12, 1), (15, 4)],
            [(20, 2), (22, 4), (24, 1)], [(21, 1), (23, 6)],
        ]
        args = cli.parser().parse_args(["run", "--input-tokens", "1024", "--requests", "3", "--concurrency", "2", "--warmup", "1"])
        items = [(Sample(str(i), "prose", str(i), "demo"), str(i)) for i in range(8)]
        load_finished = set()

        def fake_request(endpoint, api_path, model, prompt, *args, event_origin=None, warmup=False):
            if warmup:
                self.assertRegex(prompt, r"^[A-Za-z0-9]{5}$")
                self.assertEqual(args[0], 1)
                return api.Completion(prompt_tokens=3, ttfr_ms=100, completion_tokens=1)
            if prompt in ("6", "7"):
                self.assertIsNone(event_origin)
                self.assertEqual(args[0], 128)
                load_finished.add(prompt)
                return api.Completion(prompt_tokens=1024, ttfr_ms=9999, completion_tokens=128, elapsed_ms=99999)
            self.assertEqual(load_finished, {"6", "7"})
            self.assertEqual(event_origin, 100)
            times = points[int(prompt)]
            return api.Completion(chunks=len(times), ttfr_ms=400, ttft_ms=500, prompt_tokens=1024,
                                  request_start_s=times[0][0] - .5, first_response_s=times[0][0] - .1,
                                  e2e_ms=500 + (times[-1][0] - times[0][0]) * 1000,
                                  first_usage_tokens=times[0][1], completion_tokens=sum(n for _, n in times),
                                  error="failed" if prompt == "3" else None,
                                  output_events=stream(*times)["output_events"])

        with patch.object(benchmark, "complete", side_effect=fake_request), \
                patch.object(benchmark, "perf_counter", side_effect=[100, 125]):
            counter = TokenCounter(None)
            warmups = benchmark.generation_warmups(None, "/v1", "test", "prose", counter, args, None)
            rows, summary = benchmark.execute_group(None, "/v1", "test", items, counter, args, warmups)
        self.assertEqual([row["phase"] for row in rows[:3]], ["warmup", "load_warmup", "load_warmup"])
        self.assertTrue(all("round" not in row for row in rows[:3]))
        self.assertEqual([row["round"] for row in rows[3:]], [1, 1, 2, 2, 3, 3])
        self.assertEqual(summary["duration_s"], 25)
        self.assertEqual(summary["stats"]["ttfr_ms"]["mean"], 400)
        prefill = summary["stats"]["concurrent_prefill_tps"]
        self.assertEqual(prefill["count"], 2)
        self.assertIsNone(summary["concurrent_prefill_rounds"][1]["tps"])
        self.assertAlmostEqual(prefill["mean"], (2042 / 2.3 + 2042 / 1.3) / 2)
        self.assertAlmostEqual(prefill["stdev"], (2042 / 1.3 - 2042 / 2.3) / math.sqrt(2))
        self.assertEqual([r["tps"] for r in summary["concurrent_decode_rounds"]], [2, None, 5])
        stats = summary["stats"]["concurrent_decode_tps"]
        self.assertEqual((stats["mean"], stats["count"]), (3.5, 2))
        self.assertAlmostEqual(stats["stdev"], 3 / math.sqrt(2))
        self.assertEqual(summary["output_tps"], (10 + 8 + 4 + 7 + 7) / 25)
        self.assertEqual(summary["stats"]["decode_tps"]["count"], 5)
        self.assertAlmostEqual(summary["stats"]["prefill_estimate_tps"]["mean"], 1021 * 1000 / 300)
        self.assertAlmostEqual(summary["stats"]["decode_tps"]["mean"], (8/10 + 7/6 + 3/2 + 5/4 + 6/2) / 5)
        run = {"schema_version": 1, "model": "mock", "label": "", "dataset": "demo",
               "started_at": "2026-01-01T00:00:00+00:00", "settings": vars(args), "groups": [summary]}
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
            destination = Path(tmp) / "run"
            report.write_run(destination, run, rows)
            saved = report.load_run(destination)
            self.assertEqual(saved["groups"][0]["stats"]["concurrent_decode_tps"], stats)
            self.assertIn("3.50 ± 2.12", report.markdown([saved]))
            with (destination / "summary.csv").open(encoding="utf-8") as file:
                record = next(csv.DictReader(file))
                self.assertEqual((record["rounds"], record["concurrency"], record["requests"]), ("3", "2", "6"))
                self.assertEqual(record["load_warmup_success"], "2")
                self.assertEqual(record["concurrent_decode_tps_count"], "2")
                self.assertEqual(record["concurrent_decode_tps_mean"], "3.5")
            self.assertIn("Concurrent Decode (tok/s)", console.console_report([saved], 80))
            for width in (40, 60, 78, 104):
                frame = console.Screen(width).render(saved, metric=4)
                self.assertIn("3.50 ± 2.12", frame)
                self.assertLessEqual(max(map(len, frame.splitlines())), width)
            # Saved runs made before per-event recording cannot supply this statistic.
            del summary["concurrent_decode_rounds"]
            del summary["stats"]["concurrent_decode_tps"]
            del summary["stats"]["concurrent_prefill_tps"]
            del summary["concurrent_prefill_rounds"]
            del summary["rounds"]
            run["settings"]["requests"] = 6
            (destination / "report.json").write_text(json.dumps(run), encoding="utf-8")
            legacy = report.load_run(destination)
            output = console.console_report([legacy], 80)
            self.assertIn("Concurrent Decode (tok/s)  N/A", output)
            self.assertIn("6 requests · C2", output)
            self.assertNotIn("6 rounds", output)
