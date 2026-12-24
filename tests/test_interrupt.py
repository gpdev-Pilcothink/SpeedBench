"""Interrupts save only completed requests and dispose of per-workload text."""

import io
import json
import tempfile
import unittest
from concurrent.futures import Future
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch

from speedbench import api, benchmark, checks, cli, control, corpus, report
from speedbench.console import Screen
from speedbench.workloads import Sample, TokenCounter


def reply():
    return api.Completion(text="xy", prompt_tokens=2048, completion_tokens=2, chunks=2,
                          first_chunk="x", ttfr_ms=100, ttft_ms=100, e2e_ms=150, elapsed_ms=150,
                          request_start_s=0., first_response_s=.1, finish_reason="stop",
                          output_events=[{"received_s": .1, "tokens": 1}, {"received_s": .15, "tokens": 1}])


class PartialRuns(unittest.TestCase):
    def add_patch(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name) / "result"
        self.files = []
        self.out = io.StringIO()
        self.err = io.StringIO()
        self.add_patch(patch("sys.stdout", self.out))
        self.add_patch(patch("sys.stderr", self.err))
        self.add_patch(patch.object(cli, "interactive", return_value=True))
        self.add_patch(patch.object(cli, "view_reports", side_effect=AssertionError("must exit")))
        self.add_patch(patch.object(cli.StandardSizer, "count", return_value=2048))
        self.add_patch(patch.object(corpus, "download_group", side_effect=self.source))
        self.add_patch(patch.object(checks, "load_questions", side_effect=lambda s: [("Q", "B")] * s.count))
        original = corpus.TemporaryTexts.__init__

        def track(scratch):
            original(scratch)
            self.files.append(scratch.file)

        self.add_patch(patch.object(corpus.TemporaryTexts, "__init__", track))

    def source(self, name, seed, counter, notify, **kwargs):
        self.assertTrue(all(f.closed for f in self.files))
        texts = [json.dumps({"title": f"{name} question number {i}", "type": "object"}) for i in range(500)]
        return corpus.Corpus(name, texts, list(map(counter.count, texts)))

    def run_until_stop(self, *args):
        status = cli.main(["run", "localhost", "--model", "test-model", "--seed", "99",
                           "--warmup", "0", "--out", str(self.directory), *args])
        self.assertEqual(status, 130, self.err.getvalue())
        self.assertTrue(all(f.closed for f in self.files))

    def partial(self):
        result = report.load_run(self.directory)
        self.assertTrue(result["interrupted"])
        self.assertIn("PARTIAL", self.out.getvalue())
        self.assertIn("PARTIAL", Screen(80).render(result))
        self.assertIn("PARTIAL", report.markdown([result]))
        return result

    def test_only_completed_check_can_be_exported(self):
        with patch.object(checks, "check_one", side_effect=["pass", KeyboardInterrupt]):
            self.run_until_stop("--png", "--concurrency", "1", "2")
        run = self.partial()
        self.assertEqual(run["groups"], [])
        self.assertEqual(run["checks"]["rating"], "incomplete")
        self.assertEqual(run["checks"]["total"], 1)
        self.assertEqual(run["checks"]["passed"], 1)
        self.assertTrue((self.directory / "summary.png").is_file())
        self.assertNotIn("OVERALL AVG", self.out.getvalue())
        self.assertEqual(self.files, [])

    def test_empty_run_does_not_write_any_report(self):
        with patch.object(benchmark, "complete", side_effect=KeyboardInterrupt):
            self.run_until_stop("--skip-checks", "--png")
        self.assertFalse(self.directory.exists())
        self.assertIn("no completed results", self.err.getvalue())
        self.assertEqual(len(self.files), 1)

    def test_partial_hard_request_summary_and_later_export(self):
        with patch.object(benchmark, "complete", side_effect=[reply(), KeyboardInterrupt]):
            self.run_until_stop("--skip-checks", "--hard")
        self.assertEqual(len(self.files), 1)
        run = self.partial()
        self.assertEqual(run["planned_requests"], 3)
        group, = run["groups"]
        self.assertEqual((group["rounds"], group["success"], group["requests"]), (1, 1, 1))
        self.assertEqual(group["stats"]["decode_tps"]["mean"], 20)
        self.assertNotIn("checks", run)
        self.assertIn("OVERALL AVG", self.out.getvalue())
        self.assertFalse((self.directory / "summary.png").exists())
        self.assertEqual(cli.main(["report", str(self.directory), "--png"]), 0)
        self.assertTrue((self.directory / "summary.png").is_file())

    def test_partial_standard_sparse_levels_png(self):
        # Finish C1 and C2 for Prose, then C1 for Code. Leave C2 empty.
        with patch.object(benchmark, "complete", side_effect=[reply() for _ in range(4)] + [KeyboardInterrupt] * 2):
            self.run_until_stop("--workload", "all", "--requests", "1", "--concurrency", "1", "2",
                                "--skip-checks", "--png")
        self.assertEqual(len(self.files), 2)
        run = self.partial()
        self.assertEqual([(g["workload"], g["concurrency"]) for g in run["groups"]],
                         [("prose", 1), ("prose", 2), ("code", 1)])
        self.assertEqual(len((self.directory / "requests.jsonl").read_text().splitlines()), 4)
        self.assertTrue((self.directory / "summary.png").is_file())

    def test_partial_round_keeps_later_completions_without_claiming_concurrent_speed(self):
        args = cli.parser().parse_args(["run", "--requests", "2", "--concurrency", "3", "--warmup", "0"])
        items = [(Sample(str(i), "prose", str(i), "demo"), str(i)) for i in range(6)]
        jobs = [Future() for _ in items]
        for i, job in enumerate(jobs):
            if i == 3:
                job.set_exception(KeyboardInterrupt())
            else:
                job.set_result(reply())
        with patch.object(benchmark.control, "submit", side_effect=jobs):
            rows, result = benchmark.execute_group(None, "/v1", "model", items, TokenCounter(None), args,
                                                    ([], {"target": 0}))
        self.assertEqual([r["index"] for r in rows], [1, 2, 3, 5, 6])
        self.assertEqual(result["success"], 5)
        self.assertEqual(result["rounds"], 1)
        for metric in ("concurrent_decode", "concurrent_prefill"):
            self.assertEqual(result["stats"][metric + "_tps"]["count"], 1)
            self.assertIsNone(result[metric + "_rounds"][-1]["tps"])
            self.assertEqual(result[metric + "_rounds"][-1]["reason"], "interrupted")

    def test_interruption_does_not_wait_for_a_blocked_socket_or_file_download(self):
        for mode in ("measure", "download"):
            with self.subTest(mode=mode):
                waiting, release, exited = Event(), Event(), Event()

                def blocked():
                    waiting.set()
                    release.wait(10)

                @control.network_blocks
                def stream():
                    blocked()
                    yield b"data"

                def coordinator():
                    with control.cancellation_scope():
                        try:
                            if mode == "measure":
                                with control.RequestPool(1) as pool:
                                    job = control.submit(pool, blocked)
                                    if waiting.wait(2):
                                        control.cancel()
                                    control.result(job)
                            else:
                                original = control.result

                                def interrupt(job):
                                    if waiting.wait(2):
                                        control.cancel()
                                    return original(job)

                                with patch.object(control, "result", side_effect=interrupt):
                                    next(stream())
                        except KeyboardInterrupt:
                            exited.set()

                thread = Thread(target=coordinator, daemon=True)
                thread.start()
                try:
                    self.assertTrue(waiting.wait(3))
                    self.assertTrue(exited.wait(2), "blocked until the original socket timed out")
                finally:
                    release.set()
                    thread.join(3)

    def test_hard_partial_mixture_is_deleted_on_sampler_failure(self):
        sources = {name: self.source(name, 1, TokenCounter(None), None) for name in corpus.HARD_GROUPS}

        def failed_draw(*args):
            yield "math", "an active record", 3
            raise KeyboardInterrupt

        with patch.object(corpus, "draw_records", side_effect=failed_draw), self.assertRaises(KeyboardInterrupt):
            corpus.mixed_pool(sources, 2048, 18, TokenCounter(None))
        self.assertEqual(len(self.files), 1)
        self.assertTrue(self.files[0].closed)

    def test_lowram_prepares_one_group_at_a_time_without_changing_the_draw(self):
        for flag in (False, True):
            self.files.clear()
            args = cli.parser().parse_args(["run", "--hard"] + (["--lowram"] if flag else []))
            with patch.object(corpus, "ThreadPoolExecutor", wraps=corpus.ThreadPoolExecutor) as workers, \
                    patch.object(corpus, "download_group", side_effect=self.source) as load:
                sources, plan = cli.public_sources(args, TokenCounter(None), 7)
                mix = sources["hard"]
                try:
                    self.assertIsInstance(mix.texts, corpus.TemporaryTexts)
                    self.assertEqual(workers.call_args.kwargs["max_workers"], 1 if flag else 3)
                    self.assertEqual(load.call_count, 12)
                    self.assertTrue(all(bool(c.kwargs.get("lowram")) == flag for c in load.call_args_list))
                    self.assertEqual(mix.tokens, 2995)
                    if flag:
                        self.assertEqual(plan["mixture"], original)
                    else:
                        original = plan["mixture"]
                finally:
                    mix.close()
                self.assertTrue(all(f.closed for f in self.files))
