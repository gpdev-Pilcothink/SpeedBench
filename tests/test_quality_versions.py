"""Read-only checks of the released question packs. No raw tasks in source."""

from collections import Counter
from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime, timezone
import hashlib
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from speedbench import cli, report
from speedbench.quality import DOMAINS, LEVELS, PACK_HASHES, VERSION
from speedbench.quality import cli as quality
from speedbench.quality.bank import Bank, PACK
from speedbench.quality.grading import grade
from speedbench.quality.instructions import verify
from speedbench.quality.results import scorecard
from speedbench.quality.simulation import simulate
from speedbench.tokenization import reference_count


def render_answer(item, omit="", wrong=False):
    """Assemble the requested delimiters from a public item's own rule metadata."""
    spec = {k: v for k, v in item["format_rules"].items() if k != omit}
    words = item["target"].copy()
    if wrong:
        words[0] = "replacement" if words[0] != "replacement" else "different"
    if "english_capital" in spec or omit == "english_lowercase":
        words = [word.upper() for word in words]
    for i in spec.get("number_placeholders", []):
        words[i-1] = "[" + words[i-1] + "]"
    for i in spec.get("number_highlighted_sections", []):
        words[i-1] = "**" + words[i-1] + "**"
    n = spec.get("number_bullet_lists", 1)
    # An alternative non-uniform line division must be equally valid.
    lines = [[v] for v in words[:n-1]] + [words[n-1:]]
    prefix = "* " if "number_bullet_lists" in spec else ""
    sep = ", " if omit == "no_comma" else " "
    rows = [prefix + sep.join(group) for group in lines]
    if "title" in spec:
        rows.insert(0, spec["title"])
    for suffix in ("postscript", "end_checker"):
        if suffix in spec:
            rows.append(spec[suffix])
    out = "\n".join(rows)
    return f'"{out}"' if "quotation" in spec else out


class PackCompatibility(unittest.TestCase):
    def test_pinned_versions_and_dependencies(self):
        self.assertEqual(VERSION, "1.0.1")
        self.assertEqual(cli.parser().parse_args(["quality"]).version, VERSION)
        self.assertEqual(PACK_HASHES[1], "9d0e7cb62e1f4b97cf85ec8f85c25fcaa79211d2a3eeef529fb1ae336fe866aa")
        notice = PACK.with_name("NOTICES.txt").read_text(encoding="utf8")
        for version, digest in PACK_HASHES.items():
            with Bank(version=version) as bank:
                self.assertEqual(hashlib.sha256(bank.path.read_bytes()).hexdigest(), digest)
                self.assertIn(digest, notice)
                all_rows = list(bank.items("extreme"))
                for level, count in LEVELS.items():
                    self.assertEqual(len(list(bank.items(level))), count)
                    self.assertEqual(list(bank.items(level)), all_rows[:count])
        with self.assertRaises(ValueError):
            Bank(version=0)
        with self.assertRaises(ValueError):
            with Bank(PACK, version=1):
                self.fail("Wrong version accepted")

    def test_replay_versions_do_not_mix(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as root:
            paths = []
            with (patch.object(quality, "evaluate", return_value=True),
                  redirect_stdout(StringIO()), redirect_stderr(StringIO()) as stderr):
                for version in (1, VERSION):
                    folder = Path(root, str(version))
                    rc = cli.main(["quality", "server.invalid", "--model", "QA", "--format", "json",
                                   "--out", str(folder), "--version", str(version)])
                    self.assertEqual(rc, 0)
                    result = report.load_run(folder)
                    self.assertEqual(result["pack_version"], version)
                    self.assertEqual(result["pack_sha256"], PACK_HASHES[version])
                    self.assertEqual(result["accuracy_percent"], 100.0)
                    self.assertFalse({"domains", "tiers"} & result.keys())
                    paths.append(str(folder))
                self.assertEqual(cli.main(["compare", *paths]), 1)
                self.assertIn("same pack", stderr.getvalue())


class SelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with Bank() as b:
            cls.items = list(b.items("extreme"))

    def domain(self, name):
        return [r for r in self.items if r["domain"] == name]

    def test_distinct_sources_and_explicit_levels(self):
        self.assertEqual(Counter(r["source"] for r in self.items),
                         Counter(um=10, ba=8, phy=10, pv=8, bbeh=18, arc3=18, hp=10, dc=8,
                                 original=72, **{"bbeh+ifeval": 18}))
        for d in DOMAINS:
            self.assertEqual(Counter(r["tier"] for r in self.domain(d)),
                             {"hard": 10, "very-hard": 5, "extreme": 3})
        self.assertEqual(len({(r["source"].split("+")[0], r["row"]) for r in self.items}), 180)
        self.assertEqual(len({r["title"] for r in self.items}), 180)
        self.assertEqual(Counter(r["family"] for r in self.domain("logic")).most_common()[-1][1], 3)

    def test_evidence(self):
        for item in self.domain("science")[10:]:
            self.assertIn(item["panel_correct"], (2, 3) if item["tier"] == "very-hard" else (0, 1))
        for item in self.domain("abstract"):
            hits, n = item["human_records"]
            self.assertEqual(item["tier"], "hard" if hits/n >= .6 else "very-hard" if hits/n >= .43 else "extreme")
        for item in self.domain("coding"):
            level = item["tier"]
            self.assertEqual(len(item["cases"]), 64 if level == "hard" else 32)
            if level == "very-hard":
                self.assertTrue(1700 <= item["rating"] <= 2100)
            if level == "extreme":
                self.assertGreaterEqual(item["rating"], 2400)
        for item in self.domain("context"):
            bound = {"hard": 8192, "very-hard": 16384, "extreme": 32768}[item["tier"]]
            count = reference_count(item["prompt"])
            self.assertEqual(count, item["context_tokens"])
            self.assertTrue(bound <= count < bound * 2)
            self.assertFalse(grade(item, json.dumps(item["target"][:-1])))

    def test_actual_constraints_and_single_rule_mutations(self):
        checks = 0
        for item in self.domain("instructions"):
            rules = item["format_rules"]
            self.assertEqual(len(rules), {"hard": 3, "very-hard": 5, "extreme": 7}[item["tier"]])
            self.assertEqual(rules.keys(), item["rule_sources"].keys())
            text = render_answer(item)
            self.assertTrue(grade(item, text))
            self.assertTrue(grade(item, "<think>scratch</think>\n" + text))
            self.assertFalse(grade(item, "~" + text))
            self.assertFalse(grade(item, "word " * 901))
            self.assertFalse(grade(item, " ".join(item["target"])))
            bad = render_answer(item, wrong=True)
            content, flags = verify(item, bad)
            self.assertTrue(all(flags.values()))
            self.assertFalse(content or grade(item, bad))
            for rule in rules:
                mutant = render_answer(item, omit=rule)
                content, flags = verify(item, mutant)
                self.assertTrue(content)
                self.assertEqual({k for k, ok in flags.items() if not ok}, {rule})
                self.assertFalse(grade(item, mutant))
                checks += 1
        self.assertEqual(checks, 76)

    def test_physical_units_and_tiny_values(self):
        for item in self.domain("science")[10:]:
            sample = item["samples"][0]
            values = sample["expected"]
            def render(v):
                return json.dumps(v if len(v) > 1 else v[0])
            self.assertTrue(grade(item, render(values)))
            for i, v in enumerate(values):
                for wrong in (True, str(v), 0 if v else .1, v + 1.5 * sample["tolerance"][i] if v else .001):
                    mutated = values.copy()
                    mutated[i] = wrong
                    self.assertFalse(grade(item, render(mutated)))
            self.assertFalse(grade(item, "NaN"))
            self.assertFalse(grade(item, "1e9999"))
            self.assertFalse(grade(item, "[]"))
        for item in self.domain("math")[10:]:
            value = str(item["target"])
            self.assertTrue(grade(item, value))
            self.assertFalse(grade(item, value + ".0"))
            self.assertFalse(grade(item, value + " or another answer"))

    def test_recovery_is_required(self):
        for item in self.domain("functions")[10:]:
            sim = simulate(item)
            for name, pairs in item["lookups"].items():
                for args, _ in pairs:
                    sim.call(name, args)
            for n, stage in enumerate(item["stages"], 1):
                self.assertFalse(sim.success())
                for name, args in stage:
                    response = sim.call(name, args)
                self.assertEqual(response, item["stage_replies"].get(str(n), {"recorded": True}))
            self.assertTrue(sim.success())
            if item["tier"] == "extreme":
                self.assertIn("withdrawn", item["stage_replies"]["1"])
        for item in self.domain("agent"):
            self.assertLessEqual(item["proof_calls"], 32)
            self.assertIn(len(item["events"]), {"hard": (0, 1), "very-hard": (2,), "extreme": (4,)}[item["tier"]])
            self.assertFalse(simulate(item).success())
        for item in self.domain("terminal"):
            sim = simulate(item)
            self.assertFalse(sim.success())
            sim.files = dict(item["expected"])
            self.assertTrue(sim.success())
            sim.files["/partial"] = "unexpected"
            self.assertFalse(sim.success())
