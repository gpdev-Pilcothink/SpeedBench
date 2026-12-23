import csv
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from speedbench import cli, console, data, report
from speedbench.api import api_path, server_url
from speedbench.benchmark import input_ttft_rate, thinking_usage
from speedbench.workloads import read_samples


class FakeEndpoint(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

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
        if self.path != "/gateway/v1/chat/completions":
            self.send(404, "application/json", b"{}")
            return
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.posts.append(payload)
        prompt = payload["messages"][0]["content"]
        fragments = ('{"title":"Test",', '"findings":["a","b","c"]}') if "Return one JSON object" in prompt else ("7 7", " 7 7")
        events = [b': comment\r\n\r\n', self.event({"choices": [{"delta": {"role": "assistant", "content": ""}}]})]
        first = {"choices": [{"delta": {"content": fragments[0]}}]}
        if self.server.mode != "final-only":
            first["usage"] = {"prompt_tokens": 1019, "completion_tokens": 2}
        events.append(self.event(first))
        second = {"choices": [{"delta": {"content": fragments[1]}}]}
        if self.server.mode == "continuous" and payload["stream_options"].get("continuous_usage_stats"):
            second["usage"] = {"prompt_tokens": 1019, "completion_tokens": 4}
        events.append(self.event(second))
        if self.server.mode != "broken":
            events.append(self.event({"choices": [{"delta": {}, "finish_reason": "length"}]}))
            final = {"choices": [], "usage": {"prompt_tokens": 1019, "completion_tokens": 4}}
            if self.server.mode == "thinking":
                reasoning, total = [(4, 4), (2, 4), (0, 8), (2, 4)][len(self.server.posts) - 1]
                final["usage"].update(completion_tokens=total, completion_tokens_details={"reasoning_tokens": reasoning})
            if self.server.mode == "vllm":
                final["usage"]["prompt_tokens_details"] = {"cached_tokens": 19}
            if self.server.mode == "llama.cpp":
                final["timings"] = {"prompt_n": 1000, "cache_n": 19, "prompt_ms": 20, "predicted_per_second": 80}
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
            time.sleep(0.004)

    @staticmethod
    def event(data):
        return b"data: " + json.dumps(data).encode() + b"\r\n\r\n"


class SpeedBenchCLI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(self.tmp.cleanup)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeEndpoint)
        self.server.gets, self.server.posts = [], []
        self.server.discovery, self.server.mode, self.server.owner = "ok", "vllm", "vllm"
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
        result = self.invoke("run", "--url", self.base, "--dataset", "demo", "--out", output, *args)
        return result, output

    def test_default_discovery_warmup_and_prefill(self):
        result, output = self.run_cli("default")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Discovered model: mock-model", result.stderr)
        self.assertEqual(self.server.gets, ["/gateway/v1/models"])
        self.assertEqual(len(self.server.posts), 4)
        self.assertTrue(all(p["stream_options"]["continuous_usage_stats"] for p in self.server.posts))
        self.assertTrue(all(p["return_token_ids"] for p in self.server.posts))
        self.assertTrue(all(p["model"] == "mock-model" and p["max_tokens"] == 128 for p in self.server.posts))
        self.assertEqual(len({p["cache_salt"] for p in self.server.posts}), 4)
        digest = json.loads((output / "report.json").read_text(encoding="utf-8"))
        group = digest["groups"][0]
        stats = group["stats"]
        self.assertEqual(digest["settings"]["input_tokens"], 1024)
        self.assertEqual(stats["prompt_tokens"]["mean"], 1019)
        self.assertEqual(stats["completion_tokens"]["mean"], 4)
        self.assertNotIn("server_decode_tps", stats)
        self.assertNotIn("accepted_tokens_per_draft", group)
        self.assertNotIn("Server decode", result.stdout)
        self.assertNotIn("prefill_ms", stats)
        self.assertNotIn("prefill_tps", stats)
        self.assertEqual(stats["input_ttft_tps"]["count"], 3)
        self.assertIn("INPUT/TTFT", result.stdout.upper())
        self.assertAlmostEqual(report.cache_percent(group), 100 * 19 / 1019)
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
        self.assertEqual([row["phase"] for row in rows], ["warmup", "measure", "measure", "measure"])
        self.assertNotIn(rows[0]["prompt_sha256"], {row["prompt_sha256"] for row in rows[1:]})
        measured = [1019 * 1000 / row["ttft_ms"] for row in rows[1:]]
        self.assertAlmostEqual(stats["input_ttft_tps"]["mean"], sum(measured) / 3)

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
        self.assertEqual(len(self.server.posts), 4)
        for body in self.server.posts:
            self.assertEqual(set(body), {"model", "messages", "stream", "stream_options", "max_tokens", "temperature"})
            self.assertEqual(body["stream_options"], {"include_usage": True})
        group = report.load_run(output)["groups"][0]
        self.assertIsNone(group["stats"]["decode_tps"]["mean"])
        with (output / "summary.csv").open(encoding="utf-8") as csv_file:
            self.assertEqual(next(csv.DictReader(csv_file))["decode_is_estimate"], "")
        self.assertIsNone(report.cache_percent(group))
        self.assertGreater(group["stats"]["input_ttft_tps"]["mean"], 0)
        self.assertGreater(group["output_tps"], 0)

    def test_manual_model_never_probes_the_engine(self):
        result, output = self.run_cli("manual", "--model", "my-model")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.server.gets, [])
        self.assertEqual(report.load_run(output)["settings"]["engine"], "openai")
        self.assertTrue(all(p["stream_options"] == {"include_usage": True} for p in self.server.posts))

    def test_openai_mode_can_disable_detected_extensions(self):
        result, output = self.run_cli("standard", "--engine", "openai")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.server.gets, ["/gateway/v1/models"])
        self.assertEqual(report.load_run(output)["settings"]["cache_policy"], "server")
        for body in self.server.posts:
            self.assertNotIn("return_token_ids", body)
            self.assertNotIn("cache_salt", body)
            self.assertEqual(body["stream_options"], {"include_usage": True})

    def test_fixed_output_with_server_sampling(self):
        result, output = self.run_cli("matched", "--temperature", "server", "--max-output-tokens", 256, "--exact-tg")
        self.assertEqual(result.returncode, 0, result.stderr)
        for body in self.server.posts:
            self.assertNotIn("temperature", body)
            self.assertEqual(body["min_tokens"], 256)
            self.assertEqual(body["max_tokens"], 256)
            self.assertTrue(body["ignore_eos"])
        run = report.load_run(output)
        self.assertIsNone(run["settings"]["temperature"])
        self.assertTrue(run["settings"]["exact_tg"])

    def test_manual_choice_and_all_workloads(self):
        self.server.discovery, self.server.mode = "unavailable", "llama.cpp"
        result, output = self.run_cli("all", "--model", "manual-model", "--workload", "all", "--engine", "llama.cpp")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.server.posts), 32)
        self.assertEqual(self.server.gets, [])
        self.assertTrue(all(p["model"] == "manual-model" for p in self.server.posts))
        groups = json.loads((output / "report.json").read_text(encoding="utf-8"))["groups"]
        self.assertEqual([group["workload"] for group in groups],
                         ["prose", "code", "json", "random", "literature", "pattern", "math", "reasoning"])
        self.assertTrue(all(group["success"] == 3 for group in groups))
        pattern = next(item for item in groups if item["workload"] == "pattern")
        self.assertEqual(pattern["validation"]["pattern_ok"], 3)
        self.assertNotIn("server_decode_tps", pattern["stats"])
        self.assertNotIn("prefill_ms", pattern["stats"])
        self.assertIsNone(report.cache_percent(pattern))
        duplicate, second = self.run_cli("repeat", "--model", "manual-model", "--workload", "all", "--engine", "llama.cpp")
        self.assertEqual(duplicate.returncode, 0, duplicate.stderr)
        compare = self.invoke("compare", output, second)
        self.assertEqual(compare.returncode, 0, compare.stderr)
        self.assertEqual(compare.stdout.count("PATTERN"), 2)
        self.assertEqual(compare.stdout.count("MATH"), 2)
        self.assertEqual(compare.stdout.count("REASONING"), 2)
        self.assertNotIn("different", compare.stderr)

    def test_offline_history_and_server_cache(self):
        result, output = self.run_cli("server", "--cache-mode", "server", "--format", "markdown")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("| Model |"))
        self.assertTrue(all("cache_salt" not in p for p in self.server.posts))
        path = output / "report.json"
        run = json.loads(path.read_text(encoding="utf-8"))
        run.update(label=self.base, url=self.base, model="org/saved-model")
        stats = run["groups"][0]["stats"]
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
             patch.object(cli, "prepare_pack", side_effect=AssertionError("offline viewer fetched data")), \
             patch("sys.stdout", new_callable=io.StringIO) as captured:
            self.assertEqual(cli.main([]), 0)
            self.assertIn("org/saved-model", captured.getvalue())
            self.assertNotIn(self.base, captured.getvalue())
        self.assertEqual(len(self.server.posts), 4)
        self.assertEqual(report.load_run(output)["groups"][0]["stats"]["input_ttft_tps"], expected)
        standalone = output / "standalone.json"
        standalone.write_text(json.dumps(run), encoding="utf-8")
        old = report.load_run(standalone)
        self.assertIsNone(old["groups"][0]["stats"]["input_ttft_tps"]["mean"])
        self.assertNotIn("Server decode", console.console_report([old], 80))
        self.assertNotIn("50000.00", report.markdown([old]))

    def test_terminal_navigation(self):
        result, output = self.run_cli("terminal", "--workload", "all", "--warmup", 0, "--requests", 1)
        self.assertEqual(result.returncode, 0, result.stderr)
        run = report.load_run(output)
        for width in (40, 60, 78, 104):
            frame = console.Screen(width).render(run, selected=1, metric=1, position="1/2", height=24)
            self.assertIn("CODE", frame)
            self.assertIn("Prefill", frame)
            self.assertNotIn(self.base, frame)
            self.assertLessEqual(max(map(len, frame.splitlines())), width)
        with patch.object(console, "terminal") as term, patch.object(console, "read_key", side_effect=["2", "down", "left", "q"]), \
             patch("sys.stdout", new_callable=io.StringIO) as captured:
            term.return_value.__enter__.return_value = False
            self.assertFalse(console.browse([output, output]))
            self.assertIn("› CODE", captured.getvalue())
            self.assertIn("2/2", captured.getvalue())

    def test_short_server_argument(self):
        address = self.base.removeprefix("http://")
        result = self.invoke(address, "--dataset", "demo", "--out", Path(self.tmp.name) / "short")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.server.posts), 4)

    def test_individual_problem_workloads(self):
        for workload, instruction in (("math", "math problem"), ("reasoning", "logic puzzle")):
            with self.subTest(workload=workload):
                self.server.posts.clear()
                result, output = self.run_cli(workload, "--workload", workload)
                self.assertEqual(result.returncode, 0, result.stderr)
                prompts = [post["messages"][0]["content"] for post in self.server.posts]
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

    def test_no_warmup_and_interrupted_stream(self):
        self.server.mode = "broken"
        result, output = self.run_cli("broken", "--warmup", 0, "--requests", 3, "--concurrency", 2)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len(self.server.posts), 3)
        report = json.loads((output / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["groups"][0]["success"], 0)
        self.assertIn("without [DONE]", result.stderr)
        self.assertIn("Concurrent Decode (tok/s)  N/A", result.stdout)

    def test_concurrent_reports_and_single_request_visibility(self):
        self.server.mode = "continuous"
        self.server.first_outputs = threading.Barrier(2)
        result, output = self.run_cli("multi", "--warmup", 0, "--requests", 4, "--concurrency", 2)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Concurrent Decode (tok/s)", result.stdout)
        group = report.load_run(output)["groups"][0]
        rounds = group["concurrent_decode_rounds"]
        self.assertEqual(group["stats"]["concurrent_decode_tps"]["count"], 2)
        self.assertEqual(len(rounds), 2)
        rows = [json.loads(line) for line in (output / "requests.jsonl").read_text(encoding="utf-8").splitlines()]
        for item in rounds:
            streams = [row["output_events"] for row in rows if row["round"] == item["round"]]
            self.assertEqual(len(streams), 2)
            start = max(s[0]["received_s"] for s in streams)
            end = min(s[-1]["received_s"] for s in streams)
            total = sum(e["tokens"] for s in streams for e in s if start < e["received_s"] <= end)
            self.assertAlmostEqual(item["tps"], total / (end - start))
        self.server.mode = "vllm"
        result, single = self.run_cli("one", "--requests", 1, "--concurrency", 2)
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
        self.assertEqual(group["stats"]["decode_tps"]["count"], 2)
        self.assertTrue(console.metric_text(group, "decode_tps").startswith("~"))
        self.assertTrue(console.metric_text(group, "tpot_ms").startswith("~"))
        self.assertEqual((output / "summary.md").read_text(encoding="utf-8").count("≈"), 2)
        with (output / "summary.csv").open(encoding="utf-8") as csv_file:
            self.assertEqual(next(csv.DictReader(csv_file))["decode_is_estimate"], "True")
        self.assertGreater(group["output_tps"], 0)
        self.assertIsNone(group["stats"]["concurrent_decode_tps"]["mean"])
        self.assertIn("Concurrent Decode (tok/s)  N/A", result.stdout)


class SourceAndMetricsTests(unittest.TestCase):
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

    def test_first_run_downloads_once_and_demo_works_offline(self):
        args = cli.parser().parse_args(["run", "--url", "http://localhost"])
        def create_pack(path):
            path.write_text('{"id":"item","workload":"prose","prompt":"Explain this."}\n', encoding="utf-8")

        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            path = Path(directory) / "pack.jsonl"
            with patch.object(cli, "PACK_PATH", path), patch.object(cli, "prepare_pack", side_effect=create_pack) as prepare:
                args.dataset = "demo"
                cli.get_samples(args)
                prepare.assert_not_called()
                args.dataset = "auto"
                samples, dataset = cli.get_samples(args)
                self.assertEqual(samples[0].id, "item")
                self.assertTrue(dataset.startswith("nvidia:"))
                args.dataset = "nvidia"
                self.assertEqual(cli.get_samples(args), (samples, dataset))
                prepare.assert_called_once_with(path)

    def test_missing_workload_in_older_pack(self):
        args = cli.parser().parse_args(["run", "--url", "http://localhost", "--workload", "reasoning"])
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            path = Path(directory) / "nvidia.jsonl"
            path.write_text('{"id":"old","workload":"prose","prompt":"Explain this."}\n', encoding="utf-8")
            with patch.object(cli, "PACK_PATH", path), patch("sys.stderr") as stderr:
                samples, dataset = cli.get_samples(args)
                self.assertIn("offline-demo-v1:reasoning", dataset)
                self.assertIn("prepare-data", str(stderr.write.call_args_list))
                self.assertEqual({s.workload for s in samples}, {"prose", "reasoning"})
                args.dataset = "nvidia"
                with self.assertRaisesRegex(ValueError, "prepare-data"):
                    cli.get_samples(args)

    def test_effective_input_rate_requires_both_inputs(self):
        self.assertEqual(input_ttft_rate(1024, 250), 4096)
        for tokens, ms in [(None, 250), (1024, None), (1024, 0), (0, 250)]:
            self.assertIsNone(input_ttft_rate(tokens, ms))

    def test_nvidia_pack_preparation_with_format_fixtures(self):
        def fixture(url, _limit, **kwargs):
            if "nv_pp_random" in url:
                return b"A document paragraph. A second sentence. " * 300
            if "shakespeare.txt" in url:
                return b"Dialogue line.\n" * 6000
            if "infinibyte" in url:
                return b"".join(json.dumps({"messages": [{"role": "user", "content": f"Task {i}: " + "requirement " * 50}]}).encode() + b"\n"
                                for i in range(10))
            if data.MATH in url or data.REASONING in url:
                records = [{"question": f"Problem {i}", "metadata": {"source_dataset": "syllogism"},
                            "answer": "hidden-answer", "expected_answer": "hidden-answer"} for i in range(6)]
                records.extend([records[0], {"question": "Compute a sum", "metadata": {"source_dataset": "basic_arithmetic"}}])
                return b"".join(json.dumps(record).encode() + b"\n" for record in records) + b'{"partial":'
            offset = 100 if "offset=100" in url else 0
            return json.dumps({"rows": [{"row_idx": offset + i, "row": {
                "schema_type": "json", "schema_str": '{"type":"object"}',
                "responses_create_params": {"input": [{"role": "user", "content": "Write JSON."}]},
                "agent_ref": {"name": "structured_outputs_simple_agent"},
            }} for i in range(6)]}).encode()

        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory, patch.object(data, "fetch", fixture):
            path = Path(directory) / "nvidia.jsonl"
            counts = data.prepare_pack(path)
            self.assertEqual(counts["code"], 10)
            self.assertEqual(counts["json"], 12)
            self.assertEqual(counts["math"], 7)
            self.assertEqual(counts["reasoning"], 6)
            samples = read_samples(path)
            self.assertEqual(set(counts), {sample.workload for sample in samples})
            self.assertFalse(any("hidden-answer" in sample.prompt for sample in samples))
