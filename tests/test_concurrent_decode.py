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


class EventAccountingTests(unittest.TestCase):
    def simulate(self, engine, frames, start=10, origin=8):
        endpoint = api.Endpoint("http://localhost", 120)
        payloads = []

        @contextmanager
        def response(method, path, body, **kwargs):
            payloads.append(json.loads(body))
            yield io.BytesIO()

        # Inject receipts at known times on the same monotonic clock as the workload.
        events = [json.dumps(event).encode() for _, event in frames] + [b"[DONE]"]
        times = [start, *(time for time, _ in frames), frames[-1][0] + 1, frames[-1][0] + 2]
        with patch.object(endpoint, "open", response), patch.object(api, "sse_events", return_value=events), \
                patch.object(api, "perf_counter", side_effect=times):
            completion = api.complete(endpoint, "/v1", "test", "question", 128, 0,
                                      event_origin=origin, engine=engine)
        self.assertIsNone(completion.error)
        return completion, payloads[0]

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
        for engine in ("vllm", "sglang"):
            with self.subTest(engine=engine):
                result, payload = self.simulate(engine, frames)
                self.assertTrue(payload["stream_options"]["continuous_usage_stats"])
                self.assertEqual(result.output_events, stream((4, 2), (6, 5), (7, 2))["output_events"])
                self.assertEqual((result.ttft_ms, result.e2e_ms), (2000, 5000))
                self.assertEqual(result.completion_tokens, 9)
        single, payload = self.simulate("vllm", frames, origin=None)
        self.assertEqual(payload["stream_options"], {"include_usage": True, "continuous_usage_stats": True})
        self.assertTrue(payload["return_token_ids"])
        self.assertEqual(single.output_events, stream((2, 2), (4, 5), (5, 2))["output_events"])

    def test_decode_excludes_entire_first_timestamp_and_late_usage(self):
        result, _ = self.simulate("vllm", [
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

    def test_client_rates_match_across_request_modes_despite_engine_timings(self):
        frames = [
            (11, {"choices": [{"delta": {"reasoning": "first batch"}}],
                  "usage": {"completion_tokens": 5}}),
            (11.25, {"choices": [{"delta": {"content": "next batch"}}],
                     "usage": {"completion_tokens": 25}}),
            (13, {"choices": [], "usage": {"prompt_tokens": 1024, "completion_tokens": 25},
                  "timings": {"prompt_ms": 2, "predicted_per_second": 200}}),
        ]
        for engine in ("openai", "vllm", "sglang", "llama.cpp"):
            with self.subTest(engine=engine):
                result, _ = self.simulate(engine, frames)
                row = benchmark.request_record(Sample("a", "code", "test", "demo"), "test", result,
                                               TokenCounter(None), "measure", 1)
                self.assertEqual(row["decode_source"], "stream_token_counts")
                self.assertEqual(row["decode_tps"], 80)
                self.assertEqual(row["tpot_ms"], 12.5)
                self.assertEqual(row["ttft_ms"], 1000)
                self.assertEqual(row["input_ttft_tps"], 1024)

    def test_decode_without_server_counts_never_assumes_a_single_first_token(self):
        result, _ = self.simulate("auto", [
            (12, {"choices": [{"delta": {"content": "first"}}]}),
            (13, {"choices": [{"delta": {"content": "second"}}]}),
            (14, {"choices": [], "usage": {"completion_tokens": 128}}),
        ], origin=None)
        count, source = benchmark.decode_tokens(result, 128, "server_usage", TokenCounter(None))
        self.assertIsNone(count)
        self.assertIsNone(source)

    def test_final_usage_and_local_estimates_are_never_assigned_to_events(self):
        result, _ = self.simulate("auto", [
            (12, {"choices": [{"delta": {"content": "hello"}}]}),
            (13, {"choices": [{"delta": {"content": "world"}}]}),
            (14, {"choices": [], "usage": {"completion_tokens": 8}}),
        ])
        self.assertEqual(result.output_events, stream((4, None), (5, None))["output_events"])
        self.assertEqual(result.completion_tokens, 8)

    def test_local_estimate_counts_only_streamed_text_after_first_arrival(self):
        result, _ = self.simulate("openai", [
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
            result, _ = self.simulate("openai", [
                (11, {"choices": [{"delta": {"content": "a"}}], "usage": {"completion_tokens": 2}}),
                (12, {"choices": [{"delta": {"content": "b"}, "token_ids": ids}]}),
            ])
            row = benchmark.request_record(Sample("a", "code", "test", "demo"), "test", result,
                                           TokenCounter(None), "measure", 1)
            self.assertEqual(row["completion_tokens"], expected)
            self.assertEqual(row["decode_tps"], 3 if ids else None)

    def test_metadata_only_does_not_create_or_inflate_output(self):
        result, _ = self.simulate("vllm", [
            (11, {"choices": [{"delta": {"content": "a"}}], "usage": {"completion_tokens": 1}}),
            (12, {"choices": [{"delta": {"content": ""}}], "usage": {"completion_tokens": 3}}),
            (14, {"choices": [{"delta": {"content": "b"}}], "usage": {"completion_tokens": 5}}),
            (15, {"choices": [], "usage": {"completion_tokens": 6}}),
        ])
        self.assertEqual(result.output_events, stream((3, 1), (6, 2))["output_events"])
        self.assertEqual(result.completion_tokens, 6)

    def test_native_counters_and_ids(self):
        result, payload = self.simulate("llama.cpp", [
            (11, {"choices": [{"delta": {"content": "a"}}], "timings": {"predicted_n": 2}}),
            (12, {"choices": [{"delta": {"content": "b"}}], "timings": {"predicted_n": 6}}),
        ])
        self.assertTrue(payload["timings_per_token"])
        self.assertEqual(result.output_events, stream((3, 2), (4, 4))["output_events"])
        direct, _ = self.simulate("auto", [
            (11, {"choices": [{"delta": {"content": "a"}, "token_ids": [11, 12]}]}),
            (12, {"choices": [{"delta": {"content": "b", "token_ids": [13, 14, 15]}}]}),
        ])
        self.assertEqual(direct.output_events, stream((3, 2), (4, 3))["output_events"])

    def test_gaps_or_invalid_counters_do_not_create_token_bursts(self):
        result, _ = self.simulate("vllm", [
            (i + 11, {"choices": [{"delta": {"content": "x"}}], "usage": {"completion_tokens": value}})
            for i, value in enumerate((2, None, 7, 12, 10))
        ])
        self.assertEqual([e["tokens"] for e in result.output_events], [2, None, None, 5, None])


class RoundAggregationTests(unittest.TestCase):
    def test_round_means_failure_exclusion_and_existing_rates(self):
        # Durations differ to distinguish the mean of round rates from a pooled rate.
        points = [
            [(1, 2), (4, 3), (9, 2), (11, 3)], [(3, 1), (6, 1), (9, 6)],
            [(12, 1), (14, 3)], [(12, 1), (15, 4)],
            [(20, 2), (22, 4), (24, 1)], [(21, 1), (23, 6)],
        ]
        args = cli.parser().parse_args(["run", "--requests", "6", "--concurrency", "2"])
        items = [(Sample(str(i), "prose", str(i), "demo"), str(i)) for i in range(6)]

        def fake_request(endpoint, api_path, model, prompt, *args, event_origin, engine, exact_tg):
            if event_origin is None:
                return api.Completion(completion_tokens=999)
            self.assertEqual(event_origin, 100)
            times = points[int(prompt)]
            return api.Completion(chunks=len(times), ttft_ms=500,
                                  e2e_ms=500 + (times[-1][0] - times[0][0]) * 1000,
                                  first_usage_tokens=times[0][1], completion_tokens=sum(n for _, n in times),
                                  error="failed" if prompt == "3" else None,
                                  output_events=stream(*times)["output_events"])

        with patch.object(benchmark, "complete", side_effect=fake_request), \
                patch.object(benchmark, "perf_counter", side_effect=[100, 125]):
            rows, summary = benchmark.execute_group(None, "/v1", "test", items[:1], items,
                                                    TokenCounter(None), args, "server")
        self.assertNotIn("round", rows[0])
        self.assertEqual([row["round"] for row in rows[1:]], [1, 1, 2, 2, 3, 3])
        self.assertEqual([r["tps"] for r in summary["concurrent_decode_rounds"]], [2, None, 5])
        stats = summary["stats"]["concurrent_decode_tps"]
        self.assertEqual((stats["mean"], stats["count"]), (3.5, 2))
        self.assertAlmostEqual(stats["stdev"], 3 / math.sqrt(2))
        self.assertEqual(summary["output_tps"], (10 + 8 + 4 + 7 + 7) / 25)
        self.assertEqual(summary["stats"]["decode_tps"]["count"], 5)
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
            (destination / "report.json").write_text(json.dumps(run), encoding="utf-8")
            legacy = report.load_run(destination)
            self.assertIn("Concurrent Decode (tok/s)  N/A", console.console_report([legacy], 80))
