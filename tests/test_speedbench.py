import csv
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import weakref
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from speedbench import checks, cli, console, corpus, data, png, report
from speedbench.api import api_path, server_url
from speedbench.benchmark import input_rate, thinking_usage
from speedbench.workloads import Sample, TokenCounter, read_samples, select_samples


class FakeEndpoint(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True  # These fixtures require separate delivery of small SSE writes.

    def log_message(self, *_):
        pass

    def send(self, status, mime, content):
        self.send_response(status)
        if status >= 400:
            self.send_header("Connection", "close")
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        self.server.gets.append(self.path)
        if self.path == "/gateway/v1/models" and self.server.discovery == "ok":
            content = json.dumps({"data": [{"id": "mock-model", "owned_by": self.server.owner},
                                           {"id": "alternative"}]}).encode()
            self.send(200, "application/json", content)
        elif self.path == "/gateway/v1/models" and self.server.discovery == "empty":
            self.send(200, "application/json", b'{"data":[]}')
        else:
            self.send(404, "application/json", b"{}")

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        prompt = payload["messages"][0]["content"]
        prompt_count = 18 + len(re.findall(r"[^\W_]+|_|[^\w\s]", prompt))
        if self.path == "/gateway/tokenize":
            self.server.sizing.append(payload)
            if self.server.mode.startswith("chat-only"):
                self.send(404, "application/json", b"{}")
                return
            self.send(200, "application/json", json.dumps({"count": prompt_count}).encode())
            return
        if self.path != "/gateway/v1/chat/completions":
            self.send(404, "application/json", b"{}")
            return
        self.server.posts.append(payload)
        if self.server.mode == "fixed-size":
            prompt_count = 2048
        if self.server.mode == "check-heartbeat":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                for _ in range(60):
                    self.wfile.write(b": heartbeat\n\n")
                    self.wfile.flush()
                    time.sleep(.025)
            except OSError:
                pass
            return
        if self.server.mode == "answers" and prompt.startswith("fixed prompt "):
            answer = prompt.split()[-1]
            event = self.event({"choices": [{"delta": {"content": answer, "reasoning_content": "secret thought"},
                                              "finish_reason": "stop"}]})
            self.send(200, "text/event-stream", event + b"data: [DONE]\r\n\r\n")
            return
        if self.server.mode == "bad-load" and len(self.server.posts) == 4:
            prompt_count += 1
        if self.server.mode == "hard-overflow":
            prompt_count = 1_048_449
        if self.server.mode == "off-by-one":
            prompt_count += (0, -1, 1)[len(self.server.posts) - 1]
        if self.server.mode == "stalled":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(self.event({"choices": [{"delta": {"role": "assistant"}}]}))
            self.wfile.flush()
            time.sleep(0.8)
            return
        if payload["max_tokens"] == 1 and (re.fullmatch("[a-zA-Z0-9]{5}", prompt)
                                           or self.server.mode.startswith("chat-only")):
            # The token can be hidden. A normal role chunk is still a TTFR.
            events = [self.event({"choices": [], "usage": {"prompt_tokens": prompt_count, "completion_tokens": 1}})]
            if self.server.mode == "retry" and len(self.server.posts) == 1:
                self.send(503, "application/json", b"{}")
                return
            if self.server.mode != "invalid-warmup":
                events.insert(0, self.event({"choices": [{"delta": {"role": "assistant", "content": ""}}]}))
                events.insert(1, self.event({"choices": [{"delta": {}, "finish_reason": "length"}]}))
            self.send(200, "text/event-stream", b"".join(events) + b"data: [DONE]\r\n\r\n")
            return
        time.sleep(0.025)
        fragments = ('{"title":"Test",', '"findings":["a","b","c"]}') if "Return one JSON object" in prompt else ("7 7", " 7 7")
        events = [b': comment\r\n\r\n', self.event({"choices": [{"delta": {"role": "assistant", "content": ""}}]})]
        if self.server.mode == "long-stream":
            events = [b": keep-alive\r\n\r\n"] * 8 + events
        first = {"choices": [{"delta": {"content": fragments[0]}}]}
        if self.server.mode not in {"final-only", "no-input-count"}:
            first["usage"] = {"prompt_tokens": prompt_count, "completion_tokens": 2}
        events.append(self.event(first))
        second = {"choices": [{"delta": {"content": fragments[1]}}]}
        if self.server.mode == "continuous":
            second["usage"] = {"prompt_tokens": prompt_count, "completion_tokens": 4}
        events.append(self.event(second))
        if self.server.mode != "broken":
            events.append(self.event({"choices": [{"delta": {}, "finish_reason": "length"}]}))
            final = {"choices": [], "usage": {"prompt_tokens": prompt_count, "completion_tokens": 4}}
            if self.server.mode == "no-input-count":
                del final["usage"]["prompt_tokens"]
            if self.server.mode == "thinking":
                reasoning, total = [(4, 4), (2, 4), (0, 8), (2, 4)][len(self.server.posts) - 4]
                final["usage"].update(completion_tokens=total, completion_tokens_details={"reasoning_tokens": reasoning})
            if self.server.mode == "cached":
                final["usage"]["prompt_tokens_details"] = {"cached_tokens": 19}
            if self.server.mode == "timed":
                final["timings"] = {"prompt_n": 1000, "cache_n": 19, "prompt_ms": 20, "predicted_n": 4,
                                    "predicted_ms": 30, "predicted_per_second": 800}
                final["metrics"] = {"time_to_first_token_ms": 500, "generation_time_ms": 60,
                                    "queue_time_ms": 700, "tokens_per_second": 900}
            events.extend((self.event(final), b"data: [DONE]\r\n\r\n"))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(sum(map(len, events))))
        self.end_headers()
        for index, event in enumerate(events):
            self.wfile.write(event)
            self.wfile.flush()
            if self.server.mode == "continuous" and index == 2:
                self.server.first_outputs.wait(timeout=3)
            time.sleep(0.08 if self.server.mode == "long-stream" else 0.004)

    @staticmethod
    def event(data):
        return b"data: " + json.dumps(data).encode() + b"\r\n\r\n"


class SpeedBenchCLI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(self.tmp.cleanup)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeEndpoint)
        self.server.gets, self.server.posts, self.server.sizing = [], [], []
        self.server.discovery, self.server.mode, self.server.owner = "ok", "cached", "vllm"
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}/gateway/v1"

    def invoke(self, *args):
        return subprocess.run([sys.executable, "-m", "speedbench", *map(str, args)], capture_output=True,
                              text=True, encoding="utf-8", timeout=20,
                              env={**os.environ, "PYTHONIOENCODING": "utf-8"})

    def run_cli(self, name, *args):
        output = Path(self.tmp.name) / name
        result = self.invoke("run", "--url", self.base, "--dataset", "demo", "--skip-checks", "--out", output, *args)
        return result, output

    def test_default_discovery_warmup_and_prefill(self):
        result, output = self.run_cli("default")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Discovered model: mock-model", result.stderr)
        self.assertEqual(self.server.gets, ["/gateway/v1/models"])
        self.assertEqual(len(self.server.posts), 7)
        for payload in self.server.posts:
            self.assertEqual(set(payload), {"model", "messages", "stream", "stream_options", "max_tokens"})
            self.assertEqual(payload["stream_options"], {"include_usage": True})
        self.assertTrue(all(p["model"] == "mock-model" for p in self.server.posts))
        self.assertEqual([p["max_tokens"] for p in self.server.posts], [1] * 3 + [256] * 4)
        for p in self.server.posts[:3]:
            self.assertEqual(p["messages"][0]["role"], "user")
            self.assertRegex(p["messages"][0]["content"], r"^[A-Za-z0-9]{5}$")
        self.assertTrue(all("temperature" not in p for p in self.server.posts))
        self.assertEqual(len({p["messages"][0]["content"] for p in self.server.posts}), 7)
        digest = json.loads((output / "report.json").read_text(encoding="utf-8"))
        group = digest["groups"][0]
        stats = group["stats"]
        self.assertEqual(digest["settings"]["input_tokens"], 2048)
        self.assertEqual(digest["settings"]["max_output_tokens"], 256)
        self.assertEqual(digest["settings"]["warmup"], 3)
        self.assertEqual(digest["settings"]["timeout"], 3600)
        self.assertIsInstance(digest["settings"]["seed"], int)
        self.assertIn(f"seed {digest['settings']['seed']}", result.stderr)
        self.assertEqual(digest["settings"]["prefill_method"], "generation_ttfr_v1")
        self.assertIsNone(digest["settings"]["temperature"])
        self.assertIn("T server", result.stdout)
        self.assertEqual(stats["prompt_tokens"]["mean"], 2048)
        self.assertEqual(stats["completion_tokens"]["mean"], 4)
        self.assertNotIn("server_decode_tps", stats)
        self.assertNotIn("accepted_tokens_per_draft", group)
        self.assertNotIn("Server decode", result.stdout)
        self.assertNotIn("prefill_ms", stats)
        self.assertNotIn("prefill_tps", stats)
        self.assertEqual(stats["input_ttft_tps"]["count"], 3)
        self.assertIn("Prefill (Estimated)", result.stdout)
        self.assertIn("Decode (Estimated)", result.stdout)
        self.assertNotIn("--enable-per-request-metrics", result.stdout)
        self.assertNotIn("engine", digest["settings"])
        self.assertNotIn("engine_timing_sources", group)
        self.assertNotIn("INPUT/TTFT", result.stdout.upper())
        self.assertAlmostEqual(report.cache_percent(group), 100 * 19 / 2048)
        self.assertEqual({path.name for path in output.iterdir()},
                         {"report.json", "requests.jsonl", "summary.csv", "summary.md"})
        self.assertNotIn("url", digest)
        self.assertNotIn("concurrent_decode_tps", stats)
        self.assertNotIn("Concurrent Decode", result.stdout)
        self.assertIn("Thinking N/A", result.stdout)
        self.assertNotIn("|", result.stdout)
        self.assertIn("mock-model", result.stdout)
        for path in output.iterdir():
            self.assertNotIn(self.base, path.read_text(encoding="utf-8"))
        self.assertEqual(stats["ttft_ms"]["count"], 3)
        self.assertNotIn("≈", result.stdout)
        rows = [json.loads(line) for line in (output / "requests.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([row["phase"] for row in rows], ["warmup"] * 3 + ["load_warmup"] + ["measure"] * 3)
        warm, load, rows = rows[:3], rows[3], rows[4:]
        self.assertEqual(group["load_warmup"], {"requests": 1, "success": 1})
        self.assertEqual(load["prompt_tokens"], 2048)
        self.assertNotIn("round", load)
        self.assertIsNone(load["prefill_estimate_tps"])
        self.assertEqual(load["validation"], {})
        self.assertEqual(digest["settings"]["load_warmup_rounds"], 1)
        self.assertIn("3 probes + 1 load", result.stdout)
        self.assertEqual([row["round"] for row in rows], [1, 2, 3])
        self.assertTrue(all("round" not in row for row in warm))
        self.assertTrue(all(r["ttft_ms"] is None and r["ttfr_ms"] > 0 for r in warm))
        self.assertNotIn(warm[0]["prompt_sha256"], {row["prompt_sha256"] for row in rows})
        baseline = sorted(r["ttfr_ms"] for r in warm)[1]
        self.assertEqual(group["prefill_baseline"]["ttfr_ms"], baseline)
        self.assertEqual(stats["prefill_estimate_tps"]["count"], 3)
        measured = [2048 * 1000 / row["ttft_ms"] for row in rows]
        self.assertAlmostEqual(stats["input_ttft_tps"]["mean"], sum(measured) / 3)
        for row in rows:
            self.assertLessEqual(row["ttfr_ms"], row["ttft_ms"])
            self.assertAlmostEqual(row["prefill_estimate_tps"], 2_029_000 / (row["ttfr_ms"] - baseline))
            self.assertAlmostEqual(row["send_ms"] + row["stream_wait_ms"] + row["first_output_wait_ms"],
                                   row["ttft_ms"])
            self.assertAlmostEqual(row["input_after_send_tps"],
                                   2048 * 1000 / (row["ttft_ms"] - row["send_ms"]))
            self.assertAlmostEqual(row["ttft_ms"] + row["decode_ms"] + row["tail_ms"], row["elapsed_ms"])
        self.assertEqual(group["max_gap_ms"], max(r["max_gap_ms"] for r in rows if r["max_gap_ms"] is not None))
        self.assertIn("Max output gap", console.Screen(80).render(digest, metric=0))
        self.assertIn("Input after send", console.Screen(80).render(digest, metric=2))
        frame = console.Screen(80).render(digest, metric=1)
        self.assertIn("[2 Prefill]", frame)
        self.assertIn("TTFR baseline", frame)
        self.assertIn(f"~{stats['prefill_estimate_tps']['mean']:,.2f}", frame)
        self.assertNotIn("Input/TTFT", frame)
        self.assertIn("wait for stream", console.Screen(80).render(digest, metric=2))
        with (output / "summary.csv").open(encoding="utf-8") as file:
            exported = next(csv.DictReader(file))
            self.assertEqual(float(exported["max_gap_ms"]), group["max_gap_ms"])
            self.assertEqual(exported["input_after_send_tps_count"], "3")
            self.assertEqual(float(exported["baseline_ttfr_ms"]), baseline)
            self.assertEqual(exported["prefill_estimate_tps_count"], "3")

    def test_load_warmup_toggle_keeps_the_measured_inputs_and_probe_baseline(self):
        runs = []
        for name, options, count in (("load", [], 7), ("probes", ["--no-load-warmup"], 6),
                                     ("none", ["--warmup", "0"], 3)):
            self.server.posts.clear()
            result, output = self.run_cli(name, "--seed", 7, *options)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(len(self.server.posts), count)
            run = report.load_run(output)
            group = run["groups"][0]
            self.assertEqual(group["prefill_baseline"]["valid"], 0 if name == "none" else 3)
            self.assertEqual(group["load_warmup"]["requests"], int(name == "load"))
            runs.append((group["workload_sha256"], report.condition(run, group)))
        self.assertEqual(len({r[0] for r in runs}), 1)
        self.assertEqual(len({r[1] for r in runs}), 3)

    def test_wrong_load_length_is_warned_but_never_counted_as_measurement(self):
        self.server.mode = "bad-load"
        result, output = self.run_cli("bad-load")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Load warmup incomplete", result.stdout)
        self.assertIn("load_warmup #1", result.stderr)
        group = report.load_run(output)["groups"][0]
        self.assertEqual(group["load_warmup"], {"requests": 1, "success": 0})
        self.assertEqual((group["input_rejections"], group["success"]), (0, 3))
        self.assertEqual(group["stats"]["prompt_tokens"]["count"], 3)

    def test_warmup_retry_budget_and_missing_calibration(self):
        self.server.mode = "retry"
        result, output = self.run_cli("retry")
        self.assertEqual(result.returncode, 0, result.stderr)
        baseline = report.load_run(output)["groups"][0]["prefill_baseline"]
        self.assertEqual((baseline["attempts"], baseline["valid"]), (4, 3))
        self.assertEqual(len(self.server.posts), 8)
        self.assertEqual(len({p["messages"][0]["content"] for p in self.server.posts[:4]}), 4)
        self.server.posts.clear()
        self.server.mode = "invalid-warmup"
        result, output = self.run_cli("invalid")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.server.posts), 10)
        group = report.load_run(output)["groups"][0]
        self.assertEqual(group["prefill_issues"], ["warmup_incomplete"])
        self.assertIsNone(group["stats"]["prefill_estimate_tps"]["mean"])
        self.assertEqual(group["stats"]["input_ttft_tps"]["count"], 3)
        self.assertEqual(group["success"], 3)
        self.assertIn("Too few valid warmups", result.stdout)

    def test_thinking_share_excludes_warmup_and_uses_total_tokens(self):
        self.server.mode = "thinking"
        result, output = self.run_cli("thinking")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Thinking 25.0%  (4/16 tok)", result.stdout)
        path = output / "report.json"
        run = json.loads(path.read_text(encoding="utf-8"))
        usage = run["groups"][0].pop("thinking")
        self.assertEqual(usage["percent"], 25)
        path.write_text(json.dumps(run), encoding="utf-8")
        saved = report.load_run(output)
        self.assertEqual(saved["groups"][0]["thinking"], usage)
        self.assertIn("Thinking 25.0%", console.Screen(40).render(saved))
        self.assertNotIn("thinking", json.loads(path.read_text(encoding="utf-8"))["groups"][0])
        run["groups"][0]["workload_sha256"] = "different-run"
        path.write_text(json.dumps(run), encoding="utf-8")
        self.assertIn("Thinking N/A", console.Screen(78).render(report.load_run(output)))

    def test_unknown_engine_uses_standard_chat_only_after_discovery(self):
        self.server.owner, self.server.mode = "custom", "final-only"
        result, output = self.run_cli("generic")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.server.gets, ["/gateway/v1/models"])
        self.assertEqual(len(self.server.posts), 7)
        for body in self.server.posts:
            self.assertEqual(set(body), {"model", "messages", "stream", "stream_options", "max_tokens"})
            self.assertEqual(body["stream_options"], {"include_usage": True})
        group = report.load_run(output)["groups"][0]
        self.assertGreater(group["stats"]["decode_tps"]["mean"], 0)
        self.assertIn("Decode (Estimated)", result.stdout)
        self.assertIn("server_usage:first_batch_o200k_share", group["decode_sources"])
        self.assertIn("o200k_base", result.stdout)
        self.assertIn("Prefill (Estimated)", result.stdout)
        with (output / "summary.csv").open(encoding="utf-8") as csv_file:
            self.assertEqual(next(csv.DictReader(csv_file))["decode_is_estimate"], "True")
        self.assertIsNone(report.cache_percent(group))
        self.assertGreater(group["stats"]["input_ttft_tps"]["mean"], 0)
        self.assertGreater(group["output_tps"], 0)

    def test_identical_payloads_and_client_timing_for_every_model_owner(self):
        requests = []
        for owner in ("vllm", "sglang", "llama.cpp", "unknown"):
            with self.subTest(owner=owner):
                self.server.owner = owner
                self.server.mode = "timed"
                result, path = self.run_cli(owner, "--warmup", 0, "--requests", 1, "--seed", 0)
                self.assertEqual(result.returncode, 0, result.stderr)
                requests.append(self.server.posts[-1])
                self.assertEqual(requests[-1], requests[0])
                self.assertNotIn("(Engine)", result.stdout)
                self.assertNotIn("--enable-", result.stdout)
                row = json.loads((path / "requests.jsonl").read_text(encoding="utf-8"))
                self.assertAlmostEqual(row["input_ttft_tps"], 1000 * 2048 / row["ttft_ms"])
                self.assertFalse(any(key.startswith("engine_") for key in row))
                self.assertNotIn("(Engine)", (path / "summary.md").read_text(encoding="utf-8"))
                self.assertNotIn("engine_", (path / "summary.csv").read_text(encoding="utf-8"))
        self.assertEqual(self.server.gets, ["/gateway/v1/models"] * 4)
        self.assertEqual(len(self.server.posts), 4)

    def test_manual_model_never_probes_the_engine(self):
        result, output = self.run_cli("manual", "--model", "my-model")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.server.gets, [])
        self.assertNotIn("engine", report.load_run(output)["settings"])
        self.assertTrue(all(p["stream_options"] == {"include_usage": True} for p in self.server.posts))

    def test_run_help_exposes_no_backend_specific_settings(self):
        help_text = self.invoke("run", "--help").stdout
        for option in ("--engine", "--metrics-url", "--cache-mode", "--exact-tg"):
            self.assertNotIn(option, help_text)

    def test_temperature_override_includes_zero_and_changes_condition(self):
        for value in (0, 0.7):
            with self.subTest(value=value):
                self.server.posts.clear()
                result, output = self.run_cli(f"temperature-{value}", "--temperature", value)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual([p["temperature"] for p in self.server.posts], [value] * 7)
                run = report.load_run(output)
                self.assertEqual(run["settings"]["temperature"], value)
                self.assertIn(f"T {value}", result.stdout)
                group = run["groups"][0]
                condition = report.condition(run, group)
                run["settings"]["temperature"] = None
                self.assertNotEqual(report.condition(run, group), condition)

    def test_random_seed_saved_and_replayable_without_model_overrides(self):
        result, output = self.run_cli("draw", "--workload", "random", "--warmup", 0)
        self.assertEqual(result.returncode, 0, result.stderr)
        run = report.load_run(output)
        seed = run["settings"]["seed"]
        self.assertEqual(len({p["messages"][0]["content"] for p in self.server.posts}), 3)
        self.assertTrue(all("seed" not in p for p in self.server.posts))
        replay, path = self.run_cli("replay", "--workload", "random", "--warmup", 0, "--seed", seed)
        self.assertEqual(replay.returncode, 0, replay.stderr)
        self.assertEqual(self.server.posts[:3], self.server.posts[3:])
        self.assertEqual(report.load_run(path)["settings"]["seed"], seed)
        self.assertIn("prefix", replay.stderr.lower())

    def test_standard_rejects_even_one_token_of_error(self):
        self.server.mode = "off-by-one"
        result, path = self.run_cli("mismatch", "--warmup", 0)
        self.assertEqual(result.returncode, 1)
        self.assertIn("received 2047", result.stderr)
        self.assertIn("received 2049", result.stderr)
        self.assertIn("Excluded 2", result.stdout)
        group = report.load_run(path)["groups"][0]
        self.assertEqual((group["success"], group["input_rejections"]), (1, 2))
        for field in ("prompt_tokens", "ttft_ms", "prefill_estimate_tps", "decode_tps"):
            self.assertEqual(group["stats"][field]["count"], 1)
        self.assertEqual(group["stats"]["prompt_tokens"]["mean"], 2048)
        self.assertAlmostEqual(group["output_tps"], 4 / group["duration_s"])
        rows = [json.loads(s) for s in (path / "requests.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([row["prompt_tokens"] for row in rows], [2048, 2047, 2049])
        self.assertTrue(all(row["error"] and row["prefill_estimate_tps"] is None for row in rows[1:]))

    def test_unreported_length_invalidates_the_round(self):
        self.server.mode = "no-input-count"
        result, path = self.run_cli("missing", "--requests", 2, "--concurrency", 2)
        self.assertEqual(result.returncode, 1)
        self.assertIn("usage.prompt_tokens=2048, received unavailable", result.stderr)
        group = report.load_run(path)["groups"][0]
        self.assertEqual((group["success"], group["input_rejections"]), (0, 4))
        self.assertIsNone(group["output_tps"])
        self.assertTrue(all(v["count"] == 0 for v in group["stats"].values()))
        self.assertEqual([r["reason"] for r in group["concurrent_decode_rounds"]], ["request_failed"] * 2)

    def test_chat_only_sizing_uses_a_separate_prefix_and_is_not_measured(self):
        self.server.mode = "chat-only"
        result, path = self.run_cli("chat", "--seed", 0, "--warmup", 0)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("may be billed", result.stderr)
        self.assertEqual(len(self.server.sizing), 1)
        group = report.load_run(path)["groups"][0]
        self.assertEqual(group["input_sizing"]["method"], "chat_usage")
        probes = [p["messages"][0]["content"] for p in self.server.posts if p["max_tokens"] == 1]
        measured = [p["messages"][0]["content"] for p in self.server.posts if p["max_tokens"] == 256]
        self.assertEqual(len(probes), group["input_sizing"]["chat_probes"])
        self.assertTrue(probes and all(p.startswith("[0-") for p in probes))
        self.assertTrue(all(not p.startswith("[0-") and "[0" + p[2:] in probes for p in measured))
        self.assertEqual(len(measured), 3)
        self.assertEqual(group["success"], 3)
        self.assertEqual(len((path / "requests.jsonl").read_text(encoding="utf-8").splitlines()), 3)
        self.assertEqual(group["stats"]["prompt_tokens"]["mean"], 2048)

    def test_local_tokenizer_accounts_for_chat_template_but_cannot_replace_usage(self):
        try:
            from tokenizers import Tokenizer, models, pre_tokenizers
        except ImportError:
            self.skipTest("Optional tokenizer extra unavailable")
        tokenizer = Tokenizer(models.WordLevel({"?": 0}, unk_token="?"))
        tokenizer.pre_tokenizer = pre_tokenizers.BertPreTokenizer()
        path = Path(self.tmp.name) / "tokenizer.json"
        tokenizer.save(str(path))
        for mode in ("cached", "no-input-count"):
            self.server.mode = mode
            result, output = self.run_cli(f"local-{mode}", "--tokenizer", path, "--seed", 12)
            group = report.load_run(output)["groups"][0]
            self.assertEqual(group["input_sizing"]["template_estimate"], 18)
            self.assertEqual(group["input_sizing"]["chat_probes"], 0)
            self.assertEqual(self.server.sizing, [])
            if mode == "cached":
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(group["stats"]["prompt_tokens"]["mean"], 2048)
            else:
                self.assertEqual(result.returncode, 1)
                self.assertEqual(group["success"], 0)
                self.assertEqual(group["input_rejections"], 3)
                rows = [json.loads(s) for s in (output / "requests.jsonl").read_text(encoding="utf-8").splitlines()]
                self.assertTrue(all(row["prompt_tokens"] is None for row in rows if row["phase"] == "measure"))

    def test_32_token_cap_allows_early_stop_and_one_token_probes(self):
        result, path = self.run_cli("floor", "--hard", "--max-output-tokens", 32)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([p["max_tokens"] for p in self.server.posts], [1] * 3 + [32] * 4)
        self.assertTrue(all("min_tokens" not in p for p in self.server.posts))
        self.assertEqual(report.load_run(path)["groups"][0]["stats"]["completion_tokens"]["mean"], 4)

    def test_output_cap_with_server_sampling(self):
        result, output = self.run_cli("cap", "--hard", "--temperature", "server", "--max-output-tokens", 128)
        self.assertEqual(result.returncode, 0, result.stderr)
        for body in self.server.posts:
            self.assertNotIn("temperature", body)
            self.assertNotIn("min_tokens", body)
            self.assertNotIn("ignore_eos", body)
        self.assertEqual([p["max_tokens"] for p in self.server.posts], [1] * 3 + [128] * 4)
        run = report.load_run(output)
        self.assertIsNone(run["settings"]["temperature"])
        self.assertEqual(run["groups"][0]["stats"]["completion_tokens"]["mean"], 4)

    def test_standard_rejects_excessive_context_before_contacting_the_server(self):
        for name, args in (("in", ("--input-tokens", 1048321)),
                           ("hard-max", ("--hard", "--input-tokens", 947553, "--max-output-tokens", 100000))):
            result, dest = self.run_cli(name, *args)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("1,048,576", result.stderr)
            self.assertIn("exceeded by 1", result.stderr)
            self.assertFalse(dest.exists())
        for name, args in (("out", ("--max-output-tokens", 128)),
                           ("single", ("--hard", "--workload", "code"))):
            result, dest = self.run_cli(name, *args)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("--hard", result.stderr)
            self.assertFalse(dest.exists())
        self.assertEqual((self.server.gets, self.server.posts), ([], []))

    def test_hard_actual_overflow_is_excluded(self):
        self.server.mode = "hard-overflow"
        result, dest = self.run_cli("overflow", "--hard", "--warmup", 0, "--requests", 1)
        self.assertEqual(result.returncode, 1, result.stderr)
        run = report.load_run(dest)
        self.assertEqual(run["settings"]["template_reserve"], 1024)
        self.assertEqual(run["groups"][0]["input_rejections"], 1)
        self.assertEqual(run["groups"][0]["success"], 0)
        self.assertIn("1,048,576", result.stderr)

    def test_hard_mixed_length_and_concurrent_cli(self):
        from speedbench.workloads import approximate_tokens
        result, dest = self.run_cli("long", "--hard", "--input-tokens", 200000, "--max-output-tokens", 333,
                                    "--requests", 2, "--concurrency", 2, "--warmup", 0, "--temperature", 0,
                                    "--seed", 0, "--png")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.server.posts), 4)
        self.assertEqual(self.server.sizing, [])
        prompts = [p["messages"][0]["content"] for p in self.server.posts]
        self.assertEqual(len({p.partition("\n\n")[2] for p in prompts}), 4)
        self.assertEqual([approximate_tokens(s) for s in prompts], [200000] * 4)
        self.assertTrue(all(p["temperature"] == 0 and p["max_tokens"] == 333 for p in self.server.posts))
        run = report.load_run(dest)
        self.assertEqual(run["settings"]["mode"], "hard")
        self.assertEqual([g["workload"] for g in run["groups"]], ["hard"])
        self.assertEqual([r["requests"] for r in run["groups"][0]["concurrent_decode_rounds"]], [2, 2])
        self.assertIn("concurrent_decode_tps", run["groups"][0]["stats"])
        self.assertIn("HARD", console.Screen(80).render(run))
        self.assertTrue((dest / "summary.png").read_bytes().startswith(b"\x89PNG"))
        self.assertNotIn(prompts[0][:80], (dest / "requests.jsonl").read_text(encoding="utf-8"))

    def test_hard_rounds_and_warmup_are_independent(self):
        from speedbench.workloads import approximate_tokens
        result, dest = self.run_cli("hard-rounds", "--hard", "--requests", 5, "--concurrency", 4,
                                    "--input-tokens", 4096, "--max-output-tokens", 333, "--temperature", 0.7)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([p["max_tokens"] for p in self.server.posts], [1] * 3 + [333] * 24)
        prompts = [p["messages"][0]["content"] for p in self.server.posts[3:]]
        self.assertTrue(all(approximate_tokens(t) == 4096 for t in prompts))
        self.assertTrue(all(p["temperature"] == 0.7 for p in self.server.posts))
        self.assertEqual(len({t.partition("\n\n")[2] for t in prompts}), 24)
        run = report.load_run(dest)
        group = run["groups"][0]
        self.assertEqual(group["load_warmup"], {"requests": 4, "success": 4})
        self.assertEqual((group["rounds"], group["requests"], group["success"]), (5, 20, 20))
        self.assertEqual([r["requests"] for r in group["concurrent_decode_rounds"]], [4] * 5)
        self.assertEqual(group["stats"]["ttft_ms"]["count"], 20)

    def test_standard_closes_each_field_before_opening_the_next_and_keeps_averages(self):
        self.server.mode = "fixed-size"
        output = Path(self.tmp.name) / "eight-fields"
        opened, released, references = [], [], []

        class Tracked(corpus.Corpus):
            def close(source):
                released.append(source.name)
                super().close()

        def fixture(name, seed, counter, notify):
            self.assertEqual(opened, released)
            self.assertTrue(all(ref() is None for ref in references))
            opened.append(name)
            texts = [json.dumps({"title": f"{name} item {j}", "type": "object"}) for j in range(200)]
            src = Tracked(name, texts, list(map(counter.count, texts)), 50)
            references.append(weakref.ref(src))
            return src

        with patch.object(corpus, "download_group", side_effect=fixture), \
                patch.object(cli.StandardSizer, "count", return_value=2048), \
                patch.object(cli, "interactive", return_value=True), patch.object(cli, "view_reports", return_value=0), \
                patch("sys.stdout", new_callable=io.StringIO) as out, patch("sys.stderr", io.StringIO()):
            status = cli.main(["run", self.base, "--workload", "all", "--warmup", "0", "--requests", "1",
                               "--seed", "14", "--concurrency", "1", "2", "--skip-checks", "--out", str(output)])
        self.assertEqual(status, 0)
        self.assertEqual(opened, list(cli.WORKLOADS))
        self.assertEqual(released, opened)
        self.assertTrue(all(ref() is None for ref in references))
        self.assertIn("OVERALL AVG", out.getvalue())
        self.assertEqual(len(self.server.posts), 24)
        run = report.load_run(output)
        self.assertEqual(list(run["sampling"]["sources"]), opened)
        self.assertEqual(run["sampling"]["download_bytes"], 400)
        self.assertEqual(len(run["groups"]), 16)
        self.assertTrue(all(0 < group["max_window_tokens"] <= 2995 for group in run["groups"]))
        for height in (10, 12, 15, 18, 25):
            for width in (32, 48, 78, 104):
                for metric in (0, 1, 4, 5):
                    frame = console.Screen(width).render(run, selected=10, metric=metric, height=height)
                    self.assertIn("OVERALL AVG", frame)
                    self.assertEqual(len(frame.splitlines()), height)
                    self.assertLessEqual(max(map(len, frame.splitlines())), width)

    def test_tty_sampler_plan_and_single_source(self):
        output = Path(self.tmp.name) / "standard-ram"
        stream = io.StringIO()
        stream.isatty = lambda: True
        texts = [f"Opening {i} chosen from an original record of several words." for i in range(60)]
        source = corpus.Corpus("literature", texts, [TokenCounter(None).count(t) for t in texts], 456, 7)
        with patch.object(corpus, "download_group", return_value=source) as get, \
                patch.object(cli, "interactive", return_value=False), patch("sys.stderr", stream), \
                patch("sys.stdout", io.StringIO()), patch.object(cli, "run_checks") as check:
            status = cli.main(["run", self.base, "--workload", "literature", "--skip-checks", "--seed", "22",
                               "--concurrency", "1", "2", "--requests", "1", "--png", "--out", str(output)])
        self.assertEqual(status, 0, stream.getvalue())
        get.assert_called_once()
        self.assertEqual(get.call_args.args[:2], ("literature", 22))
        self.assertIn("C1 / C2", stream.getvalue())
        check.assert_not_called()
        run = report.load_run(output)
        self.assertNotIn("checks", run)
        self.assertEqual(run["sampling"]["target_tokens"], 2995)
        self.assertEqual([g["success"] for g in run["groups"]], [1, 2])
        self.assertNotIn("FIXED CHECKS", console.Screen(100).render(run))
        self.assertNotIn("Fixed answer checks", (output / "summary.md").read_text(encoding="utf-8"))
        self.assertFalse((output / "checks.csv").exists())

    def test_check_deadline_stops_active_stream_and_leaves_endpoint_usable(self):
        self.server.mode = "check-heartbeat"
        with cli.Endpoint(self.base, 10) as endpoint, patch.object(checks, "QUESTION_TIMEOUT_S", 0.2):
            started = time.monotonic()
            status = checks.check_one(endpoint, endpoint.path, "test", checks.MMLU, "prompt", "A", None)
            self.assertLess(time.monotonic() - started, 1.25)
            self.assertEqual(status, "timeout")
            self.server.mode = "answers"
            status = checks.check_one(endpoint, endpoint.path, "test", checks.MMLU, "fixed prompt A", "A", None)
            self.assertEqual(status, "pass")
            self.assertEqual(endpoint.timeout, 10)

    def test_default_fixed_checks_run_once_before_all_timed_work(self):
        self.server.mode = "answers"
        def questions(source):
            answer = "25" if source.task == checks.GSM else "A"
            wrong = "26" if source.task == checks.GSM else "B"
            prefix = "fixed prompt " + ("unchanged " * 1300)
            return [(f"{prefix} {source.config}/{i} {wrong if i == 1 else answer}", answer)
                    for i in range(source.count)]
        for name, options in (("standard", []), ("hard", ["--hard", "--concurrency", "1", "2"])):
            output = Path(self.tmp.name) / name
            self.server.posts.clear()
            with patch.object(checks, "load_questions", side_effect=questions) as load, \
                    patch.object(cli, "interactive", return_value=False), patch("sys.stdout", io.StringIO()) as out, \
                    patch("sys.stderr", io.StringIO()) as err:
                status = cli.main(["run", self.base, "--dataset", "demo", "--warmup", "0", "--requests", "1",
                                   "--png", "--out", str(output), *options])
            self.assertEqual(status, 0, err.getvalue())
            self.assertEqual(load.call_count, 5)
            run = report.load_run(output)
            result = run["checks"]
            self.assertEqual((result["passed"], result["total"]), (10, 12))
            self.assertEqual([t["passed"] for t in result["tasks"]], [3, 2, 5])
            self.assertEqual([t["total"] for t in result["tasks"]], [3, 3, 6])
            self.assertEqual((result["rating"], result["timeout_s"]), ("pass", 120))
            self.assertEqual(len(self.server.posts), run["settings"]["requests_per_workload"] + 12)
            prompts = [p["messages"][0]["content"] for p in self.server.posts[:12]]
            self.assertEqual(prompts, [p for source in checks.SOURCES for p, _ in questions(source)])
            self.assertTrue(all(p["max_tokens"] == 8192 and set(p) == {
                                "messages", "stream", "stream_options", "max_tokens", "model"}
                                for p in self.server.posts[:12]))
            self.assertIn("FIXED CHECKS  10/12", out.getvalue())
            self.assertIn("ARC-Challenge 2/3", out.getvalue())
            self.assertIn("GSM8K 5/6", out.getvalue())
            self.assertIn("10/12", (output / "summary.md").read_text(encoding="utf-8"))
            self.assertEqual(len((output / "checks.csv").read_text().splitlines()), 5)
            self.assertNotIn("fixed prompt", (output / "report.json").read_text(encoding="utf-8"))
            self.assertNotIn("secret thought", (output / "requests.jsonl").read_text(encoding="utf-8"))
            self.assertEqual(len((output / "requests.jsonl").read_text(encoding="utf-8").splitlines()),
                             run["settings"]["requests_per_workload"])
            for i in range(len(console.run_metrics(run))):
                screen = console.Screen(83).render(run, metric=i, height=30)
                self.assertIn("MMLU-Redux 2.0 3/3", screen)
                self.assertIn("ARC-Challenge 2/3", screen)
                self.assertEqual(len(screen.splitlines()), 30)
                for height in (12, 15, 18):
                    short = console.Screen(40).render(run, metric=i, height=height)
                    self.assertIn("OVERALL AVG", short)
                    self.assertEqual(len(short.splitlines()), height)
            saved = (output / "summary.png").read_bytes()
            self.assertEqual(png.export_png(report.load_run(output), output).read_bytes(), saved)
            with png.require_pillow()[0].open(output / "summary.png") as checked:
                run.pop("checks")
                plain = png._render(run)
                self.assertEqual(checked.height, plain.height + 128)

    def test_png_saves_and_opens_the_same_interactive_chart_with_fixed_footer(self):
        self.server.mode = "answers"
        output = Path(self.tmp.name) / "interactive-png"
        err = io.StringIO()
        err.isatty = lambda: True

        def fixtures(source):
            answer = "7" if source.task == checks.GSM else "A"
            return [(f"fixed prompt {answer}", answer)] * source.count

        with patch.object(cli, "interactive", return_value=True), \
                patch.object(checks, "load_questions", side_effect=fixtures), \
                patch.object(console, "terminal") as terminal, \
                patch.object(console, "read_key", side_effect=["2", "3", "4", "1", "q"]), \
                patch.object(console.shutil, "get_terminal_size", return_value=os.terminal_size((80, 25))), \
                patch("sys.stdout", new_callable=io.StringIO) as captured, patch("sys.stderr", err):
            terminal.return_value.__enter__.return_value = False
            status = cli.main(["run", self.base, "--dataset", "demo", "--workload", "all", "--seed", "17",
                               "--requests", "1", "--warmup", "0", "--png", "--out", str(output)])
        self.assertEqual(status, 0, err.getvalue())
        self.assertTrue((output / "summary.png").is_file())
        self.assertLess(err.getvalue().index("FIXED CHECKS  12/12"), err.getvalue().index("required input"))
        self.assertEqual([p["max_tokens"] for p in self.server.posts], [8192] * 12 + [256] * 8)
        frames = captured.getvalue().split("/// SPEEDBENCH")[1:]
        self.assertEqual(len(frames), 5)
        for frame, tab in zip(frames, ("1 Decode", "2 Prefill", "3 TTFT", "4 Total", "1 Decode")):
            self.assertIn(f"[{tab}]", frame)
            self.assertIn("█", frame)
            for name in cli.WORKLOADS:
                self.assertIn(name.upper(), frame)
            self.assertEqual(frame.count("FIXED CHECKS  12/12"), 1)
            self.assertEqual(frame.count("OVERALL AVG"), 1)
            self.assertLess(frame.index("REASONING"), frame.index("FIXED CHECKS"))
            self.assertLess(frame.index("FIXED CHECKS"), frame.index("OVERALL AVG"))
            self.assertEqual(len(frame.splitlines()), 25)

    def test_public_hard_draw_is_shared_by_all_levels_and_discarded(self):
        output = Path(self.tmp.name) / "hard-ram"
        def window(name, seed, counter, notify):
            texts = [f"{name} example {i} with enough text for a test." for i in range(90)]
            return corpus.Corpus(name, texts, [counter.count(t) for t in texts], 456, 19)
        with patch.object(corpus, "download_group", side_effect=window) as get, \
                patch.object(cli, "interactive", return_value=False), \
                patch("sys.stdout", io.StringIO()), patch("sys.stderr", io.StringIO()):
            status = cli.main(["run", self.base, "--hard", "--skip-checks", "--seed", "42", "--concurrency", "1", "2", "4",
                               "--out", str(output)])
        self.assertEqual(status, 0)
        self.assertEqual(get.call_count, 12)
        run = report.load_run(output)
        self.assertEqual(run["sampling"]["download_bytes"], 12 * 456)
        self.assertEqual(set(run["sampling"]["sources"]), set(data.HARD_GROUPS))
        self.assertEqual(sum(run["sampling"]["mixture"]["source_tokens"].values()), 2995)
        self.assertEqual([g["success"] for g in run["groups"]], [3, 6, 12])
        texts = [p["messages"][0]["content"] for p in self.server.posts if p["max_tokens"] == 256]
        self.assertEqual(len({t.partition("\n\n")[2][:128] for t in texts}), 28)
        self.assertTrue(all("<task_instruction>" not in t for t in texts))
        for file in output.iterdir():
            self.assertNotIn("with enough text", file.read_text(encoding="utf-8"))

    def test_insufficient_data_does_not_send_generation_or_invent_scores(self):
        output = Path(self.tmp.name) / "short-data"
        with patch.object(corpus, "download_group", return_value=corpus.Corpus("prose", [], [], 12, 0)), \
                patch.object(cli, "interactive", return_value=False), \
                patch("sys.stdout", new_callable=io.StringIO) as out, patch("sys.stderr", io.StringIO()):
            status = cli.main(["run", self.base, "--skip-checks", "--concurrency", "1", "2", "--png", "--out", str(output)])
        self.assertEqual(status, 1)
        self.assertIn("Insufficient Data", out.getvalue())
        self.assertEqual(self.server.posts, [])
        self.assertTrue((output / "summary.png").is_file())
        for group in report.load_run(output)["groups"]:
            self.assertEqual(group["requests"], 0)
            self.assertIsNone(group["stats"]["decode_tps"]["mean"])

    def test_hard_multiple_levels_with_offline_png(self):
        from PIL import Image
        from speedbench.workloads import approximate_tokens
        result, path = self.run_cli("hard-levels", "--hard", "--input-tokens", 4096, "--max-output-tokens", 256,
                                    "--requests", 2, "--concurrency", 4, 1, 2, "--png", "--seed", 7)
        self.assertEqual(result.returncode, 0, result.stderr)
        run = report.load_run(path)
        self.assertEqual(run["settings"]["requests_per_workload"], 14)
        self.assertEqual([g["concurrency"] for g in run["groups"]], [4, 1, 2])
        self.assertEqual([g["success"] for g in run["groups"]], [8, 2, 4])
        self.assertEqual([g["load_warmup"]["success"] for g in run["groups"]], [4, 1, 2])
        prompts = [p["messages"][0]["content"] for p in self.server.posts if p["max_tokens"] == 256]
        self.assertEqual(len({p.partition("\n\n")[2] for p in prompts}), 21)
        self.assertTrue(all(approximate_tokens(p) == 4096 for p in prompts))
        self.assertEqual(len(self.server.posts), 30)
        png = path / "summary.png"
        original = png.read_bytes()
        with Image.open(png) as output:
            self.assertEqual(output.mode, "L")
            self.assertEqual(output.width, 1640)
            for left in (315, 740, 1170):
                self.assertGreater(output.crop((left, 198, left + 320, 280)).getextrema()[1], 200)
        restored = self.invoke("report", path, "--png")
        self.assertEqual(restored.returncode, 0, restored.stderr)
        self.assertEqual(original, png.read_bytes())
        self.assertEqual(len(self.server.posts), 30)

    def test_hard_uses_fresh_warmups_and_reproducible_measured_inputs(self):
        runs = []
        for name in ("first-hard", "second-hard"):
            self.server.posts.clear()
            result, dest = self.run_cli(name, "--hard", "--seed", 4, "--input-tokens", 240)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual([p["max_tokens"] for p in self.server.posts], [1] * 3 + [256] * 4)
            prompts = [p["messages"][0]["content"] for p in self.server.posts]
            self.assertTrue(all(re.fullmatch("[a-zA-Z0-9]{5}", p) for p in prompts[:3]))
            self.assertEqual(len(set(prompts[:3])), 3)
            self.assertEqual(len({p.partition("\n\n")[2] for p in prompts[3:]}), 4)
            run = report.load_run(dest)
            group = run["groups"][0]
            self.assertEqual(group["warmup_policy"], "random_alphanumeric_5_v1")
            runs.append((prompts, group["warmup_sha256"], report.condition(run, group)))
        self.assertEqual(runs[0][0][4:], runs[1][0][4:])
        self.assertNotEqual(runs[0][0][3], runs[1][0][3])
        self.assertNotEqual(runs[0][1], runs[1][1])
        self.assertEqual(runs[0][2], runs[1][2])

    def test_report_png_is_offline_and_matches_new_run(self):
        from PIL import Image
        result, dest = self.run_cli("image", "--workload", "all", "--warmup", 0, "--requests", 1, "--png")
        self.assertEqual(result.returncode, 0, result.stderr)
        png = dest / "summary.png"
        original = png.read_bytes()
        with Image.open(png) as img:
            self.assertEqual(img.format, "PNG")
            self.assertEqual(img.mode, "L")
            self.assertGreater(img.width, 1200)
            self.assertGreater(img.height, 900)
            img.verify()
        with Image.open(png) as img:
            self.assertEqual(img.getpixel((0, 0)), 0)
            self.assertGreater(img.histogram()[0], img.width * img.height // 2)
            self.assertEqual(img.crop((0, 0, img.width, 170)).getextrema(), (0, 255))
            self.assertEqual(img.crop((0, img.height - 210, img.width, img.height)).getextrema(), (0, 255))
        with patch.object(cli, "Endpoint", side_effect=AssertionError("unexpected connection")), \
                patch.object(cli, "get_samples", side_effect=AssertionError("unexpected data access")), \
                patch.object(cli, "history", return_value=[dest / "report.json"]), \
                patch.object(cli, "interactive", return_value=True), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(cli.main(["report", str(dest), "--png"]), 0)
            self.assertEqual(cli.main(["report", "--png"]), 0)
            self.assertEqual(cli.main(["report", "--all", "--png"]), 0)
        self.assertEqual(png.read_bytes(), original)
        self.assertEqual(len(self.server.posts), 8)

    def test_manual_choice_and_all_workloads(self):
        self.server.discovery, self.server.mode = "unavailable", "timed"
        result, output = self.run_cli("all", "--model", "manual-model", "--workload", "all", "--seed", 0)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.server.posts), 56)
        warmups = [p["messages"][0]["content"] for p in self.server.posts if p["max_tokens"] == 1]
        self.assertEqual(len(set(warmups)), 24)
        self.assertEqual([p["max_tokens"] for p in self.server.posts], ([1] * 3 + [256] * 4) * 8)
        self.assertEqual(self.server.gets, [])
        self.assertTrue(all(p["model"] == "manual-model" for p in self.server.posts))
        groups = json.loads((output / "report.json").read_text(encoding="utf-8"))["groups"]
        self.assertEqual([group["workload"] for group in groups],
                         ["prose", "code", "json", "random", "literature", "pattern", "math", "reasoning"])
        self.assertTrue(all(group["success"] == 3 for group in groups))
        self.assertTrue(all(group["stats"]["prompt_tokens"]["mean"] == 2048 for group in groups))
        self.assertTrue(all(group["input_sizing"]["method"] == "chat_tokenize" for group in groups))
        self.assertTrue(all(p["add_generation_prompt"] for p in self.server.sizing))
        pattern = next(item for item in groups if item["workload"] == "pattern")
        self.assertEqual(pattern["validation"]["pattern_ok"], 3)
        self.assertNotIn("server_decode_tps", pattern["stats"])
        self.assertNotIn("prefill_ms", pattern["stats"])
        self.assertIn("Prefill (Estimated)", result.stdout)
        self.assertNotIn("(Engine)", result.stdout)
        self.assertFalse(any(k.startswith("engine_") for k in pattern["stats"]))
        self.assertIsNone(report.cache_percent(pattern))
        duplicate, second = self.run_cli("repeat", "--model", "manual-model", "--workload", "all", "--seed", 0)
        self.assertEqual(duplicate.returncode, 0, duplicate.stderr)
        repeat = self.server.posts[56:]
        self.assertNotEqual(warmups, [p["messages"][0]["content"] for p in repeat if p["max_tokens"] == 1])
        for i in range(0, 56, 7):
            self.assertEqual(self.server.posts[i+4:i+7], repeat[i+4:i+7])
        self.assertNotEqual(self.server.posts[3:56:7], repeat[3::7])
        compare = self.invoke("compare", output, second)
        self.assertEqual(compare.returncode, 0, compare.stderr)
        self.assertEqual(compare.stdout.count("PATTERN"), 2)
        self.assertEqual(compare.stdout.count("MATH"), 2)
        self.assertEqual(compare.stdout.count("REASONING"), 2)
        self.assertNotIn("different", compare.stderr)

    def test_offline_history_and_server_cache(self):
        result, output = self.run_cli("server", "--format", "markdown")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("| Model |"))
        self.assertTrue(all("cache_salt" not in p for p in self.server.posts))
        path = output / "report.json"
        run = json.loads(path.read_text(encoding="utf-8"))
        run.update(label=self.base, url=self.base, model="org/saved-model")
        run["settings"].pop("prefill_method")
        run["groups"][0].pop("prefill_baseline")
        stats = run["groups"][0]["stats"]
        stats.pop("prefill_estimate_tps")
        expected = stats.pop("input_ttft_tps")
        stats["prefill_tps"] = {"mean": 50000, "count": 3, "stdev": None}
        stats["server_decode_tps"] = {"mean": 80, "count": 3, "stdev": None}
        path.write_text(json.dumps(run), encoding="utf-8")
        result = self.invoke("report", output, "--open")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(self.base, result.stdout)
        self.assertFalse(list(output.glob("*.html")))
        self.assertIn("org/saved-model", result.stdout)
        with patch.object(cli, "history", return_value=[path]), patch.object(cli, "interactive", return_value=False), \
             patch.object(cli, "Endpoint", side_effect=AssertionError("offline viewer contacted server")), \
             patch.object(cli, "collect_sources", side_effect=AssertionError("offline viewer fetched data")), \
             patch("sys.stdout", new_callable=io.StringIO) as captured:
            self.assertEqual(cli.main([]), 0)
            self.assertIn("org/saved-model", captured.getvalue())
            self.assertNotIn(self.base, captured.getvalue())
        self.assertEqual(len(self.server.posts), 7)
        self.assertEqual(report.load_run(output)["groups"][0]["stats"]["input_ttft_tps"], expected)
        self.assertEqual(report.load_run(output)["groups"][0]["stats"]["prefill_estimate_tps"], expected)
        standalone = output / "standalone.json"
        standalone.write_text(json.dumps(run), encoding="utf-8")
        old = report.load_run(standalone)
        self.assertIsNone(old["groups"][0]["stats"]["input_ttft_tps"]["mean"])
        self.assertEqual(console.metric_text(old["groups"][0], "input_ttft_tps"), "N/A")
        self.assertNotIn("≈N/A", report.markdown([old]))
        self.assertNotIn("Server decode", console.console_report([old], 80))
        self.assertNotIn("50000.00", report.markdown([old]))

    def test_terminal_navigation(self):
        result, output = self.run_cli("terminal", "--workload", "all", "--warmup", 0, "--requests", 1)
        self.assertEqual(result.returncode, 0, result.stderr)
        run = report.load_run(output)
        self.assertEqual(run["settings"]["prefill_method"], "raw_ttfr")
        self.assertEqual(len(self.server.posts), 8)
        for group in run["groups"]:
            self.assertEqual(group["stats"]["prefill_estimate_tps"], group["stats"]["input_ttfr_tps"])
        self.assertIn("OVERALL AVG", result.stdout)
        for width in (32, 40, 60, 78, 104):
            frame = console.Screen(width).render(run, selected=1, metric=1, position="1/2", height=24)
            self.assertIn("CODE", frame)
            self.assertIn("Prefill", frame)
            self.assertNotIn(self.base, frame)
            self.assertLessEqual(max(map(len, frame.splitlines())), width)
            footer = frame.splitlines()[-len(console.Screen(width).overall(run))-2:-2]
            self.assertIn("OVERALL AVG", footer[0])
            for tab, selected in enumerate((0, 3, 5, 7)):
                view = console.Screen(width).render(run, selected=selected, metric=tab, height=24).splitlines()
                self.assertEqual(len(view), 24)
                self.assertEqual(view[-len(footer)-2:-2], footer)
        with patch.object(console, "terminal") as term, patch.object(console, "read_key", side_effect=["2", "down", "left", "q"]), \
             patch("sys.stdout", new_callable=io.StringIO) as captured:
            term.return_value.__enter__.return_value = False
            self.assertFalse(console.browse([output, output]))
            self.assertIn("› CODE", captured.getvalue())
            self.assertIn("2/2", captured.getvalue())

    def test_short_server_argument(self):
        address = self.base.removeprefix("http://")
        result = self.invoke(address, "--dataset", "demo", "--skip-checks", "--out", Path(self.tmp.name) / "short")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.server.posts), 7)

    def test_individual_problem_workloads(self):
        for workload, instruction in (("math", "math problem"), ("reasoning", "logic puzzle")):
            with self.subTest(workload=workload):
                self.server.posts.clear()
                result, output = self.run_cli(workload, "--workload", workload)
                self.assertEqual(result.returncode, 0, result.stderr)
                prompts = [post["messages"][0]["content"] for post in self.server.posts[3:]]
                self.assertEqual(len(set(prompts)), 4)
                self.assertTrue(all(instruction in prompt for prompt in prompts))
                groups = json.loads((output / "report.json").read_text(encoding="utf-8"))["groups"]
                self.assertEqual([group["workload"] for group in groups], [workload])
                self.assertEqual(groups[0]["stats"]["ttft_ms"]["count"], 3)

    def test_discovery_failure_issues_no_inference_requests(self):
        for mode in ("empty", "unavailable"):
            with self.subTest(mode=mode):
                self.server.discovery = mode
                result, output = self.run_cli(mode)
                self.assertEqual(result.returncode, 1)
                self.assertIn("Model discovery failed via GET /gateway/v1/models", result.stderr)
                self.assertIn("Supply --model", result.stderr)
                self.assertEqual(self.server.posts, [])
                self.assertFalse(output.exists())

    def test_active_stream_can_outlast_the_configured_timeout(self):
        self.server.mode = "long-stream"
        result, output = self.run_cli("long-stream", "--timeout", 0.5, "--requests", 1, "--warmup", 0)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report.load_run(output)["settings"]["timeout"], 0.5)
        row = json.loads((output / "requests.jsonl").read_text(encoding="utf-8"))
        self.assertGreater(row["ttfr_ms"], 500)
        self.assertGreater(row["elapsed_ms"], 1000)
        self.assertEqual(row["stream_events"], 2)
        self.assertIsNone(row["error"])

    def test_stalled_stream_hits_the_configured_idle_timeout(self):
        self.server.mode = "stalled"
        result, output = self.run_cli("stalled", "--timeout", 0.25, "--requests", 1, "--warmup", 0)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Network timeout after 0.25s without progress", result.stderr)
        row = json.loads((output / "requests.jsonl").read_text(encoding="utf-8"))
        self.assertIsNotNone(row["ttfr_ms"])
        self.assertIsNone(row["ttft_ms"])
        self.assertEqual(report.load_run(output)["groups"][0]["success"], 0)

    def test_no_warmup_and_interrupted_stream(self):
        self.server.mode = "broken"
        result, output = self.run_cli("broken", "--warmup", 0, "--requests", 3, "--concurrency", 2)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len(self.server.posts), 6)
        report = json.loads((output / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["groups"][0]["success"], 0)
        self.assertIn("without [DONE]", result.stderr)
        self.assertIn("Concurrent Decode (tok/s)  N/A", result.stdout)

    def test_standard_concurrency_levels_keep_separate_results(self):
        result, path = self.run_cli("levels", "--concurrency", 1, 2, 4, "--seed", 12, "--png")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((path / "summary.png").is_file())
        run = report.load_run(path)
        self.assertEqual(run["settings"]["concurrency"], [1, 2, 4])
        self.assertEqual(run["settings"]["requests_per_workload"], 21)
        self.assertEqual([g["requests"] for g in run["groups"]], [3, 6, 12])
        self.assertEqual([g["load_warmup"]["requests"] for g in run["groups"]], [1, 2, 4])
        self.assertEqual([g["prefill_baseline"]["valid"] for g in run["groups"]], [3] * 3)
        self.assertEqual(len(self.server.posts), 37)
        self.assertEqual(len({p["messages"][0]["content"] for p in self.server.posts}), 37)
        self.assertEqual(len(console.run_metrics(run)), 6)
        self.assertNotIn("concurrent_decode_tps", run["groups"][0]["stats"])
        self.assertNotIn("concurrent_prefill_tps", run["groups"][0]["stats"])
        self.assertIn("Concurrent Prefill", console.Screen(106).render(run, selected=1, metric=5))
        screen = console.Screen(106).render(run, metric=4)
        for width in (32, 40, 60, 80, 106):
            terminal = console.Screen(width)
            footer = terminal.overall(run)
            self.assertTrue(all(f"C{c}" in " ".join(footer) for c in (1, 2, 4)))
            for tab in range(6):
                view = terminal.render(run, selected=tab % 3, metric=tab, height=24).splitlines()
                self.assertEqual(len(view), 24)
                self.assertEqual(view[-len(footer)-2:-2], footer)
                self.assertLessEqual(max(map(len, view)), width)
        for c in [1, 2, 4]:
            self.assertIn(f"C{c} PROSE", screen)
            self.assertIn(f"C{c} PROSE", result.stdout)
        rows = [json.loads(s) for s in (path / "requests.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([sum(r["phase"] == "measure" and r["concurrency"] == c for r in rows)
                          for c in (1, 2, 4)], [3, 6, 12])
        with (path / "summary.csv").open(encoding="utf-8") as csv_file:
            records = list(csv.DictReader(csv_file))
        self.assertEqual([r["concurrency"] for r in records], ["1", "2", "4"])
        self.assertEqual(len({r["condition"] for r in records}), 3)
        self.assertIn("| 3 | 4 | 12/12 |", report.markdown([run]))
        comparison = self.invoke("compare", path, path, "--format", "markdown")
        self.assertEqual(comparison.returncode, 0)
        self.assertNotIn("different settings", comparison.stderr)
        self.assertIn("Concurrent Prefill (Estimated", comparison.stdout)
        self.assertEqual(len({line.count("|") for line in comparison.stdout.splitlines()}), 1)
        for group in run["groups"]:
            group.pop("max_gap_ms")
        (path / "report.json").write_text(json.dumps(run), encoding="utf-8")
        restored = report.load_run(path)
        self.assertTrue(all(g["max_gap_ms"] is not None for g in restored["groups"]))

    def test_invalid_levels_stop_before_contacting_server(self):
        for levels in [(0, 1), (2, 2), (1, -1)]:
            result = self.invoke("run", self.base, "--dataset", "demo", "--concurrency", *levels)
            self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.server.gets or self.server.posts)
        with patch("builtins.input", side_effect=["", "4 1 2", "q"]):
            self.assertEqual(cli.choose_concurrency(), 1)
            self.assertEqual(cli.choose_concurrency(), [4, 1, 2])
            self.assertIsNone(cli.choose_concurrency())

    def test_default_three_rounds_at_concurrency_two(self):
        result, path = self.run_cli("default-rounds", "--concurrency", 2)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([p["max_tokens"] for p in self.server.posts], [1] * 3 + [256] * 8)
        run = report.load_run(path)
        self.assertEqual(run["settings"]["requests"], 3)
        self.assertEqual(run["settings"]["requests_per_workload"], 6)
        group = run["groups"][0]
        self.assertEqual((group["rounds"], group["requests"], group["success"]), (3, 6, 6))
        self.assertEqual(len(group["concurrent_decode_rounds"]), 3)
        self.assertIn("3 rounds x C2", result.stdout)
        self.assertIn("6/6 OK", result.stdout)
        self.assertEqual(len({p["messages"][0]["content"] for p in self.server.posts[3:]}), 8)
        self.assertEqual(group["load_warmup"], {"requests": 2, "success": 2})

    def test_round_count_applies_to_each_workload(self):
        result, path = self.run_cli("all-rounds", "--workload", "all", "--requests", 1, "--concurrency", 2)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([p["max_tokens"] for p in self.server.posts], ([1] * 3 + [256] * 4) * 8)
        groups = report.load_run(path)["groups"]
        self.assertEqual([(g["rounds"], g["requests"]) for g in groups], [(1, 2)] * 8)
        self.assertIn("16/16 OK", result.stdout)

    def test_concurrent_reports_and_single_request_visibility(self):
        self.server.mode = "continuous"
        self.server.first_outputs = threading.Barrier(2)
        result, output = self.run_cli("multi", "--warmup", 0, "--requests", 5, "--concurrency", 2)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Concurrent Decode (tok/s)", result.stdout)
        group = report.load_run(output)["groups"][0]
        rounds = group["concurrent_decode_rounds"]
        self.assertEqual(group["stats"]["concurrent_decode_tps"]["count"], 5)
        self.assertEqual(group["stats"]["concurrent_prefill_tps"]["count"], 5)
        self.assertEqual(len(rounds), 5)
        self.assertEqual(group["stats"]["decode_tps"]["count"], 10)
        rows = [json.loads(line) for line in (output / "requests.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([row["round"] for row in rows], [1, 1, 2, 2, 3, 3, 4, 4, 5, 5])
        for item in group["concurrent_prefill_rounds"]:
            batch = [r for r in rows if r["round"] == item["round"]]
            elapsed = max(r["first_response_s"] for r in batch) - min(r["request_start_s"] for r in batch)
            self.assertAlmostEqual(item["tps"], 4096 / elapsed)
        previous_last = 0
        for item in rounds:
            streams = [row["output_events"] for row in rows if row["round"] == item["round"]]
            self.assertEqual(len(streams), 2)
            self.assertGreater(min(s[0]["received_s"] for s in streams), previous_last)
            previous_last = max(s[-1]["received_s"] for s in streams)
            start = max(s[0]["received_s"] for s in streams)
            end = min(s[-1]["received_s"] for s in streams)
            total = sum(e["tokens"] for s in streams for e in s if start < e["received_s"] <= end)
            self.assertAlmostEqual(item["tps"], total / (end - start))
        result, pair = self.run_cli("pair", "--requests", 1, "--concurrency", 2)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Concurrent Decode", result.stdout)
        self.assertEqual(report.load_run(pair)["groups"][0]["requests"], 2)
        self.server.mode = "cached"
        result, single = self.run_cli("one", "--requests", 1)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Concurrent Decode", result.stdout)
        comparison = self.invoke("compare", single, output, "--format", "markdown")
        self.assertEqual(comparison.returncode, 0, comparison.stderr)
        self.assertIn("Concurrent Decode (tok/s)", comparison.stdout)
        self.assertEqual(len({line.count("|") for line in comparison.stdout.splitlines()}), 1)

    def test_missing_event_counts_preserve_decode_and_total(self):
        result, output = self.run_cli("partial", "--requests", 2, "--concurrency", 2)
        self.assertEqual(result.returncode, 0, result.stderr)
        group = report.load_run(output)["groups"][0]
        self.assertEqual(group["stats"]["decode_tps"]["count"], 4)
        self.assertTrue(console.metric_text(group, "decode_tps").startswith("~"))
        self.assertTrue(console.metric_text(group, "tpot_ms").startswith("~"))
        self.assertEqual((output / "summary.md").read_text(encoding="utf-8").count("≈"), 3)
        with (output / "summary.csv").open(encoding="utf-8") as csv_file:
            self.assertEqual(next(csv.DictReader(csv_file))["decode_is_estimate"], "True")
        self.assertGreater(group["output_tps"], 0)
        self.assertIsNone(group["stats"]["concurrent_decode_tps"]["mean"])
        self.assertIn("Concurrent Decode (tok/s)  N/A", result.stdout)


class SourceAndMetricsTests(unittest.TestCase):
    def test_overall_footer_keeps_levels_and_metric_denominators_separate(self):
        def group(width, mean, n, seconds, output):
            return {"concurrency": width, "decode_sources": ["stream_token_counts"],
                    "duration_s": seconds, "output_tps": output,
                    "stats": {"decode_tps": {"count": n, "mean": mean},
                              "prefill_estimate_tps": {"count": 1, "mean": mean * 10},
                              "ttft_ms": {"count": 0, "mean": None},
                              "concurrent_decode_tps": {"count": 1, "mean": mean * 2},
                              "concurrent_prefill_tps": {"count": 1, "mean": mean * 20}}}

        run = {"settings": {"concurrency": [1, 2]},
               "groups": [group(1, 40, 3, 3, 10), group(2, 99, 2, 2, 70), group(1, 80, 1, 2, 20)]}
        footer = console.Screen(106).overall(run)
        self.assertEqual(footer[1].split(), ["C1", "50.00", "tok/s", "~600.00", "tok/s", "N/A",
                                              "14.00", "tok/s", "—", "—"])
        self.assertIn("198.00", footer[2])
        self.assertIn("~1,980.00", footer[2])
        self.assertIsNone(report.overall_output_tps([{"duration_s": 5, "output_tps": None}]))

    def test_tasks_are_drawn_without_length_ranking_and_keep_complete_questions(self):
        tasks = [Sample(str(i), "math", f"Solve {i}. " + "problem " * i, "demo") for i in range(1, 10)]
        counter = TokenCounter(None)
        count = lambda text: 152 + len(text.split())
        seen = set()
        for seed in range(10):
            draw = select_samples(tasks, "math", 3, 1024, counter, seed, count=count)
            self.assertEqual(draw, select_samples(tasks, "math", 3, 1024, counter, seed, count=count))
            self.assertEqual(len({item.id for item, _ in draw}), 3)
            for task, text in draw:
                self.assertIn("<target_data>\n" + task.prompt + "\n</target_data>", text)
                self.assertTrue(text.endswith("</task_instruction>"))
                self.assertEqual(count(text), 1024)
                seen.add(task.id)
        # With length ranking the same three longest tasks always win.
        self.assertGreater(len(seen), 3)
        full = select_samples(tasks, "math", len(tasks), 1024, counter, 0, count=count)
        self.assertEqual({s.id for s, _ in full}, {s.id for s in tasks})

    def test_json_reference_is_parseable_and_schema_is_preserved(self):
        schema = {"type": "object", "properties": {"date": {"type": "string"}}}
        task = Sample("j", "json", "Return JSON. " + json.dumps(schema), "test",
                      'The "quoted" day. Next line. ' * 500, schema)
        count = lambda text: 30 + len(re.findall(r"\w+|[^\w\s]", text))
        (sample, text), = select_samples([task], "json", 1, 1024, TokenCounter(None), 12, count=count)
        self.assertEqual(sample.schema, schema)
        self.assertIn("<target_data>\n" + task.prompt + "\n</target_data>", text)
        self.assertIsInstance(json.loads(text.splitlines()[2]), list)
        self.assertEqual(count(text), 1024)

    def test_random_reorders_sentences_at_run_time(self):
        sentences = " ".join(f"Unique sentence {i}." for i in range(400))
        sample = Sample("one", "random", "Generate more sentences.", "test", sentences)
        bodies = []
        for seed in (1, 2):
            draw = select_samples([sample], "random", 3, 1024, TokenCounter(None), seed)
            bodies.extend(p.partition("\n")[2] for _, p in draw)
        self.assertEqual(len(set(bodies)), 6)

    def test_one_repeated_body_cannot_be_disguised_by_changing_only_the_label(self):
        task = Sample("a", "code", "Only one task.", "test")
        with self.assertRaisesRegex(ValueError, "distinct"):
            select_samples([task], "code", 2, 1024, TokenCounter(None), 0, count=lambda _: 1024)

    def test_random_uses_the_whole_pool_before_repeating(self):
        samples = [Sample(str(i), "random", f"Example {i}.", "demo") for i in range(1, 13)]
        samples.append(Sample("duplicate", "random", "Example 1.", "demo"))
        counter = TokenCounter(None)
        seen = set()
        for seed in range(32):
            draw = select_samples(samples, "random", 15, 100, counter, seed)
            prompts = [prompt for _, prompt in draw]
            self.assertEqual(len(set(prompts[:12])), 12)
            self.assertEqual(len(set(prompts[12:])), 3)
            self.assertEqual(draw[:3], select_samples(samples, "random", 3, 100, counter, seed))
            seen.update(task.id for task, _ in draw[:3])
            self.assertEqual(len({task.id for task, _ in draw[:12]}), 12)
            self.assertEqual(len(set(prompts)), 15)
            self.assertTrue(all(counter.count(p) == 100 for p in prompts))
        self.assertEqual(len(seen), 12)

    def test_thinking_zero_full_and_incomplete_counts(self):
        row = {"completion_tokens": 128, "reasoning_tokens": 0, "output_token_source": "server_usage"}
        self.assertEqual(thinking_usage([row])["percent"], 0)
        self.assertEqual(thinking_usage([{**row, "reasoning_tokens": 128}])["percent"], 100)
        for invalid in ({"reasoning_tokens": None}, {"reasoning_tokens": 129},
                        {"output_token_source": "retokenized_stream_text"}, {"completion_tokens": None}):
            self.assertIsNone(thinking_usage([row, {**row, **invalid}]))
        self.assertIsNone(thinking_usage([{**row, "completion_tokens": 0}]))

    def test_full_chat_endpoint_preserves_gateway_prefix(self):
        for prefix in ("", "/v1", "/gateway/v1", "/gateway/custom"):
            with self.subTest(prefix=prefix):
                self.assertEqual(api_path(prefix + "/chat/completions"), prefix)
        self.assertEqual(api_path(""), "/v1")
        self.assertEqual(api_path("/gateway"), "/gateway/v1")
        self.assertEqual(api_path("/gateway/v1"), "/gateway/v1")

    def test_server_address_prompt(self):
        self.assertEqual(server_url("127.0.0.1"), "http://127.0.0.1:8000")
        self.assertEqual(server_url("localhost:8080/v1"), "http://localhost:8080/v1")
        self.assertEqual(server_url("https://example.org/v1"), "https://example.org/v1")
        self.assertEqual(server_url("::1"), "http://[::1]:8000")
        args = cli.parser().parse_args(["run"])
        with patch("sys.stdin.isatty", return_value=True), patch("sys.stderr"), \
             patch("builtins.input", side_effect=["abc", "%SERVER_URL%", "127.0.0.1"]):
            self.assertEqual(cli.get_address(args), "http://127.0.0.1:8000")

    def test_report_on_korean_windows_console(self):
        with io.TextIOWrapper(io.BytesIO(), encoding="cp949", newline="") as console:
            with patch("sys.stdout", console), patch.object(cli, "markdown", return_value="한글 | ≈42 ± 1 | —\n"):
                cli.print_report([], "markdown")
            console.flush()
            self.assertEqual(console.buffer.getvalue().decode("cp949"), "한글 | ~42 +/- 1 | -\n")

    def test_prepare_data_keeps_originals_but_no_experiment_samples(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp, \
                patch.object(corpus, "download_group", return_value=corpus.Corpus("prose", ["word " * 4000], [5000], 10000, 13)), \
                patch("sys.stdout", new_callable=io.StringIO) as out, \
                patch("sys.stderr", new_callable=io.StringIO) as err:
            cwd = Path.cwd()
            try:
                os.chdir(tmp)
                self.assertEqual(cli.main(["prepare-data", "--workload", "prose", "--seed", "7", "--skip-checks"]), 0)
                self.assertIn("Collecting data", err.getvalue())
                self.assertIn("No experiment samples saved", out.getvalue())
                self.assertEqual(list(Path(tmp).iterdir()), [])
            finally:
                os.chdir(cwd)

    def test_custom_file_and_demo_do_not_download(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp, \
                patch.object(cli, "collect_sources", side_effect=AssertionError("network")):
            path = Path(tmp) / "pack.jsonl"
            path.write_text('{"id":"item","workload":"prose","prompt":"Explain this."}\n', encoding="utf-8")
            samples, dataset = cli.get_samples(cli.parser().parse_args(["run", "--prompt-file", str(path)]))
            self.assertEqual(samples[0].id, "item")
            self.assertTrue(dataset.startswith("custom:"))
            self.assertTrue(cli.get_samples(cli.parser().parse_args(["run", "--dataset", "demo"]))[0])

    def test_effective_input_rate_requires_both_inputs(self):
        self.assertEqual(input_rate(1024, 250), 4096)
        for tokens, ms in [(None, 250), (1024, None), (1024, 0), (0, 250)]:
            self.assertIsNone(input_rate(tokens, ms))
