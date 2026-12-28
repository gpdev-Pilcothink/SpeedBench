"""A local failure-path contract test. Fixtures never use a live model."""

import io
import json
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from speedbench.cli import main
from speedbench.report import load_run


class LocalAPI(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, code, media_type, data):
        self.send_response(code)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.server.gets.append(self.path)
        self.send(200, "application/json", b'{"data":[{"id":"qa-only"}]}')

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.posts.append((self.path, req["model"], req.get("temperature"),
                                  "tools" in req, self.headers.get("Authorization")))
        i = len(self.server.posts)
        if i == 1:
            self.send(400, "application/json", b'{"error":"qa-private-server-text"}')
            return
        if i == 2:
            self.send(200, "text/event-stream", b'data: {"choices":[{"delta":{"content":"broken"}}]}\n\n')
            return
        if i == 3:
            self.send(200, "application/json", b'{"choices":[{"message":{"content":"qa-wrong"}}]}')
            return
        self.send(200, "text/event-stream",
                  b'data: {"choices":[{"delta":{"reasoning_content":"qa-private-thought"}}]}\n\n'
                  b'data: {"choices":[{"delta":{"content":"qa-wrong"},"finish_reason":"stop"}]}\n\n'
                  b'data: [DONE]\n\n')


class QualityEndpoint(unittest.TestCase):
    def test_parallel_streams_hit_the_endpoint_together(self):
        first_four = threading.Barrier(4, timeout=10)
        arrivals = []
        seen = threading.Lock()

        class ParallelAPI(LocalAPI):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                with seen:
                    arrivals.append(self.path)
                    number = len(arrivals)
                if number <= 4:
                    first_four.wait()
                self.send(200, "text/event-stream",
                          b'data: {"choices":[{"delta":{"content":"no answer"},"finish_reason":"stop"}]}\n\n'
                          b'data: [DONE]\n\n')

        with (tempfile.TemporaryDirectory(dir=Path.cwd()) as root,
              ThreadingHTTPServer(("127.0.0.1", 0), ParallelAPI) as http):
            worker = threading.Thread(target=http.serve_forever, daemon=True)
            worker.start()
            out = Path(root, "parallel")
            progress = io.StringIO()
            try:
                with patch.dict(os.environ, SPEEDBENCH_API_KEY="qa-only"), redirect_stdout(io.StringIO()), redirect_stderr(progress):
                    rc = main(["quality", f"http://127.0.0.1:{http.server_port}", "--model", "QA",
                               "--concurrency", "4", "--out", str(out), "--format", "json", "--timeout", "15"])
            finally:
                http.shutdown()
                worker.join(3)
            self.assertEqual(rc, 0, progress.getvalue())
            self.assertEqual(arrivals, ["/v1/chat/completions"] * 100)
            self.assertIn("Completed 0/100   Active 4", progress.getvalue())
            self.assertIn("Completed 100/100   Active 0", progress.getvalue())
            result = load_run(out)
            self.assertEqual(result["settings"]["concurrency"], 4)
            self.assertEqual(result["summary"]["graded"], 100)
            self.assertEqual(result["summary"]["unavailable"], 0)

    def test_real_http_failures_are_not_incorrect_or_leaked(self):
        with (tempfile.TemporaryDirectory(dir=Path.cwd()) as root,
              HTTPServer(("127.0.0.1", 0), LocalAPI) as http):
            http.posts, http.gets = [], []
            worker = threading.Thread(target=http.serve_forever, daemon=True)
            worker.start()
            out = Path(root, "run")
            stream, progress = io.StringIO(), io.StringIO()
            try:
                with (patch.dict(os.environ, SPEEDBENCH_API_KEY="qa-secret"),
                      redirect_stdout(stream), redirect_stderr(progress)):
                    rc = main(["quality", f"http://127.0.0.1:{http.server_port}/proxy",
                               "--out", str(out), "--temperature", "0", "--format", "json", "--png"])
            finally:
                http.shutdown()
                worker.join(3)
            self.assertEqual(rc, 1)
            self.assertEqual(http.gets, ["/proxy/v1/models"])
            self.assertEqual(len(http.posts), 100)
            for i, row in enumerate(http.posts):
                self.assertEqual(row, ("/proxy/v1/chat/completions", "qa-only", 0, i % 10 >= 7, "Bearer qa-secret"))
            run = load_run(out)
            self.assertEqual(json.loads(stream.getvalue()), run)
            self.assertEqual(run["summary"], dict(correct=0, graded=98, unavailable=2, planned=100))
            self.assertIsNone(run["accuracy_percent"])
            self.assertNotIn("domains", run)
            self.assertNotIn("tiers", run)
            self.assertEqual(run["errors"], {"HTTP 400": 1, "response": 1})
            artifacts = b"".join(p.read_bytes() for p in out.iterdir()) + progress.getvalue().encode()
            for secret in (b"127.0.0.1", b"qa-private-", b"qa-secret", b"qa-wrong", b"broken"):
                self.assertNotIn(secret, artifacts)
