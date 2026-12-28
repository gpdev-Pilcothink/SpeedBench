"""Question-level concurrency, accounting and cancellation tests."""

import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Lock
import unittest
from unittest.mock import patch

from speedbench import cli, control, report
from speedbench.api import EndpointError
from speedbench.quality import LEVELS
from speedbench.quality import cli as quality
from speedbench.quality import results
from speedbench.quality.view import render
from speedbench.console import Screen


class ConcurrentQuality(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def invoke(self, *args):
        self.out, self.err = io.StringIO(), io.StringIO()
        with (redirect_stdout(self.out), redirect_stderr(self.err),
              patch.object(cli, "interactive", return_value=False),
              patch.object(quality, "interactive", return_value=False)):
            return cli.main([str(a) for a in args])

    def start(self, width, level="hard", name="trial"):
        self.path = self.folder / name
        return self.invoke("quality", "server.invalid", "--model", "test", "--concurrency", width,
                           "--difficulty", level, "--format", "json", "--out", self.path)

    def check_saved(self, n, width):
        data = report.load_run(self.path)
        self.assertEqual(json.loads(self.out.getvalue()), data)
        self.assertEqual(data["settings"]["concurrency"], width)
        self.assertNotIn("domains", data)
        self.assertNotIn("tiers", data)
        self.assertIn(f"C{width} ", results.markdown(data))
        self.assertIn(f"C{width} ", render(data, Screen(80)))
        self.assertIn(f"C{width}", render(data, Screen(32)))
        names = (self.path / "quality-titles.txt").read_text(encoding="utf8").splitlines()
        self.assertEqual([int(line[1:4]) for line in names], list(range(1, n + 1)))
        return data

    def test_parser_and_prompt(self):
        self.assertEqual(cli.parser().parse_args(["quality"]).concurrency, 1)
        for value in ("0", "-1", "1.25"):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                cli.parser().parse_args(["quality", "--concurrency", value])
        with patch("builtins.input", side_effect=["", "", ""]), redirect_stdout(io.StringIO()):
            self.assertEqual(cli.parser().parse_args(quality.choose()).concurrency, 1)
        with patch("builtins.input", side_effect=["3", "j", "-1", "4"]), redirect_stdout(io.StringIO()):
            args = cli.parser().parse_args(quality.choose())
            self.assertEqual((args.difficulty, args.tool_mode, args.concurrency), ("extreme", "json", 4))
        with patch("builtins.input", side_effect=["2", "n", "q"]), redirect_stdout(io.StringIO()):
            self.assertIsNone(quality.choose())

    def test_rolling_slots_and_last_three(self):
        # Block items 1, 2 and 3 while item 4's slot processes 4 through 100.
        # A barrier between batches or waiting in submission order would deadlock.
        gates = [Event() for _ in range(3)]
        lock = Lock()
        active = set()
        starts = []
        peak = []
        counts = []

        def work(item, *_):
            number = item["number"]
            with lock:
                starts.append(number)
                active.add(number)
                peak.append(len(active))
            if number <= 3 and not gates[number - 1].wait(10):
                self.fail("The free slot did not advance independently")
            with lock:
                active.remove(number)
            return number % 2 == 0

        def progress(done, total, running, cap):
            counts.append((done, running))
            self.assertEqual(running, min(cap, total - done))
            if done in (97, 98, 99):
                gates[done - 97].set()

        with patch.object(quality, "evaluate", side_effect=work), patch.object(quality, "progress", progress):
            self.assertEqual(self.start(4), 0)
        self.assertEqual(max(peak), 4)
        self.assertEqual(sorted(starts), list(range(1, 101)))
        self.assertEqual(counts[-4:], [(97, 3), (98, 2), (99, 1), (100, 0)])
        self.assertEqual(self.check_saved(100, 4)["accuracy_percent"], 50.0)

    def test_oversized_request_is_capped_for_every_level(self):
        for level, total in LEVELS.items():
            with self.subTest(level=level):
                barrier = Barrier(total, timeout=15)

                def work(item, *_):
                    barrier.wait()
                    return True

                with (patch.object(quality, "evaluate", side_effect=work) as calls,
                      patch.object(control, "RequestPool", wraps=control.RequestPool) as pool):
                    self.assertEqual(self.start(1000, level, level), 0)
                    pool.assert_called_once_with(total)
                    self.assertEqual(calls.call_count, total)
                self.assertIn(f"Completed 0/{total}   Active {total}", self.err.getvalue())
                self.assertEqual(self.check_saved(total, total)["accuracy_percent"], 100.0)

    def test_concurrent_failure_is_once_and_no_text_leaks(self):
        def work(item, *_):
            if item["number"] == 7:
                raise EndpointError("private text")
            return True

        with patch.object(quality, "evaluate", side_effect=work) as calls:
            self.assertEqual(self.start(10), 1)
            self.assertEqual(calls.call_count, 100)
        data = self.check_saved(100, 10)
        self.assertEqual(data["summary"]["unavailable"], 1)
        self.assertEqual(data["summary"]["correct"], 99)
        self.assertIsNone(data["accuracy_percent"])
        self.assertNotIn("private text", self.err.getvalue() + self.out.getvalue())

    def test_interrupt_saves_only_finished_items_in_number_order(self):
        stopped = Event()

        def work(item, *_):
            if item["number"] in (2, 4):
                return True
            while not stopped.wait(.02):
                control.checkpoint()
            return False

        def interrupt(done, *_):
            if done == 2:
                raise KeyboardInterrupt

        try:
            with patch.object(quality, "evaluate", side_effect=work), patch.object(quality, "progress", interrupt):
                self.assertEqual(self.start(4), 130)
        finally:
            stopped.set()
        data = report.load_run(self.path)
        self.assertTrue(data["interrupted"])
        self.assertEqual(data["summary"], dict(planned=100, graded=2, correct=2, unavailable=0))
        self.assertIsNone(data["accuracy_percent"])
        lines = (self.path / "quality-titles.txt").read_text(encoding="utf8").splitlines()
        self.assertEqual([int(line[1:4]) for line in lines], [2, 4])

    def test_old_reports_default_to_one_and_different_caps_do_not_compare(self):
        with patch.object(quality, "evaluate", return_value=True):
            self.assertEqual(self.start(1, name="single"), 0)
            original = self.path
            data = report.load_run(original)
            data["settings"].pop("concurrency")
            (original / "report.json").write_text(json.dumps(data), encoding="utf8")
            self.assertEqual(report.load_run(original)["settings"]["concurrency"], 1)
            self.assertEqual(self.start(4, name="multi"), 0)
        self.assertEqual(self.invoke("compare", original, self.path), 1)
        self.assertIn("concurrency", self.err.getvalue())
