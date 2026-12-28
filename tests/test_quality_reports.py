"""Run and re-read aggregate reports without a live model."""

import io
import json
import tempfile
import unittest
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from speedbench import cli, console, png, report
from speedbench.api import EndpointError
from speedbench.quality import COLORS, DOMAINS, LEVELS, NAMES, results, slots
from speedbench.quality import cli as quality
from speedbench.quality.view import render
from test_quality import fake_run


class Reports(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def invoke(self, *args):
        self.out, self.err = io.StringIO(), io.StringIO()
        with (redirect_stdout(self.out), redirect_stderr(self.err), patch.object(cli, "interactive", return_value=False),
              patch.object(quality, "interactive", return_value=False)):
            return cli.main(list(map(str, args)))

    def test_default_all_and_title_privacy(self):
        dest = self.folder / "trial"
        with patch.object(quality, "discover_model", return_value=("http://host.invalid/private", 1)), \
                patch.object(quality, "evaluate", return_value=True) as evaluate:
            code = self.invoke("quality", "host.invalid", "--png", "--out", dest, "--format", "json")
        self.assertEqual(code, 0, self.err.getvalue())
        self.assertEqual(evaluate.call_count, 100)
        run = report.load_run(dest)
        self.assertEqual(json.loads(self.out.getvalue()), run)
        self.assertEqual(set(p.name for p in dest.iterdir()), {"report.json", "summary.png", "summary.md", "quality-titles.txt"})
        self.assertEqual(run["model"], "Model")
        self.assertEqual(run["summary"], {"planned": 100, "graded": 100, "unavailable": 0, "correct": 100})
        self.assertEqual(run["accuracy_percent"], 100)
        self.assertNotIn("domains", run)
        self.assertNotIn("tiers", run)
        names = (dest / "quality-titles.txt").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(names), 100)
        for n, c in enumerate(evaluate.call_args_list, 1):
            item = c.args[0]
            self.assertEqual(names[n-1], f'[{n:03d}] {quality.DOMAINS[item["domain"]]} - {item["title"]}')
            self.assertNotIn(item["title"], self.err.getvalue())
            self.assertNotIn(item["prompt"][:40], json.dumps(run))
        self.assertNotIn("host.invalid", self.err.getvalue() + self.out.getvalue())
        self.assertEqual(self.err.getvalue().splitlines()[:100], [f"Evaluating {i} / 100" for i in range(1,101)])
        original = (dest / "summary.png").read_bytes()
        self.assertEqual(self.invoke("report", dest, "--png"), 0)
        self.assertEqual(original, (dest / "summary.png").read_bytes())
        self.assertEqual(self.invoke("report", dest, "--format", "markdown"), 0)
        self.assertIn("100/100", self.out.getvalue())
        self.assertEqual(self.out.getvalue().count("%"), 1)
        self.assertEqual(self.out.getvalue(), (dest / "summary.md").read_text(encoding="utf-8"))
        self.assertNotIn("Domain", self.out.getvalue())
        self.assertNotIn("Tier", self.out.getvalue())

    def test_transport_and_interrupt(self):
        dest = self.folder / "trial"
        with patch.object(quality, "evaluate", side_effect=[True, False, EndpointError("private response"), KeyboardInterrupt]):
            code = self.invoke("quality", "--url", "server.invalid", "--model", "demo", "--difficulty", "extreme",
                               "--out", dest, "--png")
        self.assertEqual(code, 130)
        run = report.load_run(dest)
        self.assertTrue(run["interrupted"])
        self.assertIsNone(run["accuracy_percent"])
        self.assertNotIn("%", self.out.getvalue())
        self.assertNotIn("%", results.markdown(run))
        self.assertEqual(run["summary"], dict(graded=2, correct=1, unavailable=1, planned=180))
        self.assertEqual(run["errors"], {"response": 1})
        self.assertNotIn("private response", (dest / "report.json").read_text())
        self.assertIn("INCOMPLETE", self.out.getvalue())
        self.assertTrue((dest / "summary.png").is_file())
        self.assertEqual(len((dest / "quality-titles.txt").read_text().splitlines()), 3)
        self.assertEqual(self.invoke("compare", dest, dest), 1)
        self.assertIn("complete", self.err.getvalue())

    def test_all_tiers_png_and_terminal_size(self):
        for level, n in LEVELS.items():
            run = fake_run(level)
            self.assertEqual(results.validate(run)["summary"]["graded"], n)
            art = png._render(run)
            self.assertEqual(art.size, (1560, 552))
            self.assertEqual(art.getpixel((0, 0)), (0, 0, 0))
            self.assertEqual(art.getpixel((501, 412)), COLORS[level])
            self.assertEqual(art.getpixel((1400, 412)), (40, 40, 40))
            self.assertEqual(run["accuracy_percent"], round(100 * (n - n//3) / n, 1))
            for width in (32, 43, 64, 90, 106):
                frame = render(run, console.Screen(width), "1/2", 24)
                self.assertEqual(len(frame.splitlines()), 24)
                self.assertTrue(all(len(line) <= width for line in frame.splitlines()), (level, width))
                self.assertEqual(frame.count("%"), 1)
                self.assertNotIn("Scroll", frame)
                for name in DOMAINS.values():
                    self.assertNotIn(name, frame)
        partial = fake_run(count=9)
        self.assertLessEqual(len(render(partial, console.Screen(70), "1/1", 16).splitlines()), 16)
        partial["summary"]["correct"] = partial["summary"]["graded"] + 1
        with self.assertRaises(ValueError):
            results.validate(partial)

    def test_legacy_reports_show_only_overall_and_leave_history_intact(self):
        current = fake_run()
        legacy = dict(current, schema_version=1, domains={}, tiers={})
        del legacy["accuracy_percent"]
        for i, tier, domain in slots("extreme"):
            for column, key in (("domains", domain), ("tiers", tier)):
                group = legacy[column].setdefault(key, dict(planned=0, graded=0, correct=0, unavailable=0))
                group["planned"] += 1
                group["graded"] += 1
                group["correct"] += int(i % 3 != 0)
        path = self.folder / "report.json"
        raw = json.dumps(legacy)
        path.write_text(raw, encoding="utf-8")
        loaded = report.load_run(path)
        self.assertEqual(loaded, current)
        self.assertEqual(self.invoke("report", self.folder, "--png"), 0)
        self.assertEqual(path.read_text(encoding="utf-8"), raw)
        with png.require_pillow()[0].open(self.folder / "summary.png") as art:
            self.assertEqual(art.tobytes(), png._render(current).tobytes())
        for text in (console.console_report([loaded], 86), results.markdown(loaded)):
            self.assertIn("66.7%", text)
            self.assertEqual(text.count("%"), 1)
            for label in (*DOMAINS.values(), NAMES["hard"], NAMES["very-hard"]):
                self.assertNotIn(label, text)
        legacy["tiers"]["hard"]["correct"] -= 1
        with self.assertRaises(ValueError):
            results.validate(legacy)

    def test_zero_and_unavailable_are_distinct(self):
        run = fake_run()
        run["summary"]["correct"] = 0
        run["accuracy_percent"] = 0
        self.assertIn("0.0%", results.markdown(results.validate(run)))
        run["summary"].update(graded=179, unavailable=1)
        run["errors"] = {"timeout": 1}
        run["accuracy_percent"] = None
        self.assertNotIn("%", results.markdown(results.validate(run)))

    def test_history_and_keyboard_export(self):
        folder = self.folder / "run"
        run = fake_run()
        results.write(folder, run, [])
        with (patch.object(console, "read_key", side_effect=["p", "left", "3", "e"]),
              patch.object(console, "terminal", return_value=nullcontext(False)), redirect_stdout(io.StringIO())):
            self.assertEqual(console.browse([folder / "report.json"]), "quality")
        self.assertTrue((folder / "summary.png").exists())
        other = self.folder / "two"
        results.write(other, fake_run("hard"), [])
        self.assertEqual(self.invoke("compare", folder, other), 1)
        self.assertEqual(self.invoke("compare", folder, folder), 0)
        self.assertEqual(self.out.getvalue().count("QUALITY"), 2)

    def test_no_partial_without_answers(self):
        dest = self.folder / "empty"
        with patch.object(quality, "evaluate", side_effect=KeyboardInterrupt):
            self.assertEqual(self.invoke("quality", "host.invalid", "--model", "alias", "--out", dest), 130)
        self.assertFalse(dest.exists())
