import hashlib
import json
import os
import tempfile
from pathlib import Path
import unittest
from dataclasses import replace
from unittest.mock import patch

from speedbench import api, checks, cli, console, png


class FixedChecks(unittest.TestCase):
    def test_color_bands_have_unambiguous_endpoints_and_text(self):
        for passed, key in [(0, "danger"), (5, "danger"), (6, "warning"), (9, "warning"), (10, "pass"), (12, "pass")]:
            with self.subTest(passed=passed):
                score = {"total": 12, "passed": passed, "invalid": 0, "unavailable": 0, "tasks": []}
                band = checks.check_band(score)
                self.assertEqual(band.key, key)
                screen = console.Screen(80, color=True)
                with patch.object(screen, "overall", return_value=[]):
                    footer = "\n".join(screen.footer({"checks": score}))
                self.assertIn(band.label, footer)
                self.assertIn("38;2;" + ";".join(map(str, band.rgb)), footer)
                self.assertEqual("Check reasoning reliability" in footer, passed <= 5)
                score["unavailable"] = 1
                self.assertEqual(checks.check_band(score).key, "incomplete")

    def test_only_checks_introduce_color_to_png(self):
        run = {"settings": {"mode": "hard", "concurrency": 1}, "groups": [],
               "started_at": "2026-01-01T00:00:00+00:00", "model": "Example"}
        plain = png._render(run)
        self.assertEqual(plain.mode, "L")
        for passed in (5, 6, 9, 10):
            with self.subTest(passed=passed):
                score = {"total": 12, "passed": passed, "invalid": 0, "unavailable": 0, "tasks": []}
                run["checks"] = score
                result = png._render(run)
                self.assertEqual(result.mode, "RGB")
                self.assertEqual(result.height, plain.height + 128)
                stripe = result.getpixel((67, 300))
                self.assertTrue(all(abs(a - b) < 5 for a, b in zip(stripe, checks.check_band(score).rgb)))
                self.assertEqual(len(set(result.getpixel((108, 42)))), 1)

    def test_arguments_and_exact_task_order(self):
        args = cli.parser()
        self.assertFalse(args.parse_args(["run"]).skip_checks)
        self.assertTrue(args.parse_args(["run", "--skip-checks"]).skip_checks)
        self.assertEqual([(s.config, s.count) for s in checks.SOURCES],
                         [("elementary_mathematics", 1), ("conceptual_physics", 1), ("high_school_geography", 1),
                          ("ARC-Challenge", 3), ("main", 6)])
        self.assertEqual(list(dict.fromkeys(s.task for s in checks.SOURCES)),
                         ["MMLU-Redux 2.0", "ARC-Challenge", "GSM8K"])
        self.assertEqual((checks.MAX_ANSWER_TOKENS, checks.QUESTION_TIMEOUT_S), (8192, 120))

    def test_question_and_key_separation(self):
        row = dict(error_type="ok", choices=["one", "two", "three", "four"], correct_answer="1",
                   answer=1, question="Pick a number", source="hidden citation")
        msg, expected = checks.question(checks.MMLU, row)
        self.assertEqual(expected, "B")
        self.assertIn("B. two", msg)
        self.assertNotIn("hidden citation", msg)
        for change in (dict(error_type="bad_question_clarity"), dict(correct_answer="2")):
            with self.assertRaises(ValueError):
                checks.question(checks.MMLU, {**row, **change})
        msg, expected = checks.question(checks.GSM, {"question": "How many?", "answer": "secret\n#### 10,200"})
        self.assertEqual(expected, "10200")
        self.assertNotIn("secret", msg)
        self.assertNotIn("10,200", msg)
        arc = {"question": "Pick one", "choices": {"label": list("ABCD"), "text": row["choices"]},
               "answerKey": "D"}
        msg, expected = checks.question(checks.ARC, arc)
        self.assertEqual(expected, "D")
        self.assertIn("D. four", msg)
        self.assertNotIn("answerKey", msg)
        with self.assertRaises(ValueError):
            checks.question(checks.ARC, {**arc, "answerKey": "E"})

    def test_pin_includes_choice_order_and_key(self):
        row = dict(error_type="ok", choices=["one", "two", "three", "four"], correct_answer=None,
                   answer=1, question="Pick a number")
        fingerprint = hashlib.sha256(json.dumps([row], sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        source = replace(checks.SOURCES[0], sha256=fingerprint)
        def payload(index=0, value=row, truncated=None):
            item = dict(row_idx=index, row=value, truncated_cells=truncated)
            return json.dumps({"rows": [item]}).encode()
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp, \
                patch.dict(os.environ, SPEEDBENCH_CACHE_DIR=tmp), \
                patch.object(checks, "_read", return_value=payload()) as get:
            self.assertEqual(checks.load_questions(source)[0][1], "B")
            self.assertIn("offset=0&length=1", get.call_args.args[0])
            self.assertEqual(get.call_args.kwargs["revision"], source.revision)
            self.assertEqual(checks.load_questions(source)[0][1], "B")
            get.assert_called_once()
        for body in (payload(index=1), payload(value={**row, "answer": 2}),
                     payload(value={**row, "choices": row["choices"][::-1]}), payload(truncated=["choices"])):
            with self.assertRaises(ValueError):
                checks._parse_rows(source, body)

    def test_grading_is_strict_and_never_grades_reasoning(self):
        for task, text, expected in (
            (checks.MMLU, "A or D", None), (checks.MMLU, "Answer: (C).", "C"),
            (checks.MMLU, "A.\nFinal answer: **b**", "B"), (checks.MMLU, "<think>\nA", None),
            (checks.ARC, "<think>B</think> D", "D"), (checks.ARC, "A\nBecause it fits.", None),
            (checks.ARC, "Final answer: C", "C"),
            (checks.GSM, "#### 70,000.00", "70000"), (checks.GSM, r"\boxed{12}", "12"),
            (checks.GSM, "25 + 1 = 26", None), (checks.GSM, "2,0", None), (checks.GSM, "42.1", None),
            (checks.GSM, "Answer: $120", "120"), (checks.GSM, "Answer:0018", "18"),
            (checks.GSM, "1**8", None), (checks.GSM, "**18**.", "18"),
        ):
            self.assertEqual(checks.parse_answer(task, text), expected, text)
        for reply, state in (
            (api.Completion(reasoning="A", text=""), "no_answer"),
            (api.Completion(text="A", finish_reason="length"), "truncated"),
            (api.Completion(text="B", reasoning="A"), "wrong"),
            (api.Completion(text="I choose A or B"), "invalid"),
            (api.Completion(text="A", error="server error"), "request_error"),
            (api.Completion(text="A", elapsed_ms=120000), "timeout"),
            (api.Completion(text="A", finish_reason="stop"), "pass"),
        ):
            with patch.object(checks, "complete", return_value=reply):
                self.assertEqual(checks.check_one(None, "", "model", checks.MMLU, "Q", "A", None), state)

    def test_source_and_request_failures_are_not_wrong_answers(self):
        def load(source):
            if source.task == checks.GSM:
                raise ValueError("source changed")
            return [("Q", "B")] * source.count
        with patch.object(checks, "load_questions", side_effect=load), \
                patch.object(checks, "complete", side_effect=OSError("private details")) as call:
            report = checks.run_checks(None, "", "model", 0.5, lambda _: None)
        self.assertEqual(call.call_count, 6)
        self.assertEqual(call.call_args.args[-1], 0.5)
        self.assertEqual(checks.score_text(report), "N/A")
        self.assertEqual(report["unavailable"], 12)
        self.assertTrue(all(item["status"] == "source_error" for item in report["tasks"][2]["items"]))
        self.assertNotIn("private details", json.dumps(report))
        self.assertEqual(checks.score_text({"passed": 2, "total": 3, "unavailable": 1}), "2/3 (1 N/A)")
