"""Public conformance tests. No plaintext copies of the private question bank."""

from __future__ import annotations

from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from io import BytesIO, StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from speedbench import cli, console, png, report
from speedbench.api import EndpointError
from speedbench.quality import DOMAINS, LEVELS, slots
from speedbench.quality.bank import Bank, PACK
from speedbench.quality import client, results
from speedbench.quality.coding import CodeRunner
from speedbench.quality.grading import grade
from speedbench.quality.simulation import Agent, Functions
from speedbench.quality.terminal import Terminal


def settings(difficulty="hard", tool_mode="native"):
    return dict(difficulty=difficulty, tool_mode=tool_mode, max_output_tokens=8192,
                timeout=3600, temperature=None)


def fake_run(level="extreme", count=None):
    r = results.scorecard(settings(level), "TEST ONLY", datetime.now(timezone.utc))
    for i, _, _ in slots(level):
        if count and i > count:
            r["interrupted"] = True
            break
        results.record(r, i % 3 != 0)
    return r


def reply(text="", calls=None):
    return client.Reply(text, calls or [], {})


class QuestionBank(unittest.TestCase):
    def test_levels_are_nested_and_static(self):
        self.assertEqual(cli.parser().parse_args(["quality"]).difficulty, "hard")
        with Bank() as b:
            items = list(b.items("extreme"))
            for key, n in LEVELS.items():
                records = list(b.items(key))
                self.assertEqual(records, items[:n])
                self.assertEqual(Counter(x["domain"] for x in records),
                                 Counter({d: n // 10 for d in DOMAINS}))
                self.assertEqual([x["number"] for x in records], list(range(1, n+1)))
        self.assertEqual(len({r["prompt"] for r in items}), 180)
        self.assertEqual(len({(r["source"], r["row"]) for r in items}), 180)
        binary = PACK.read_bytes()
        for r in items:
            self.assertNotIn(r["prompt"][:80].encode(), binary)
            if r["domain"] in list(DOMAINS)[6:]:
                self.assertEqual(r["source"], "original")
        self.assertEqual(sum(len(r.get("cases", [])) for r in items), 896)
        with Bank(version=1) as b:
            self.assertEqual(sum(len(r.get("cases", [])) for r in b.items("extreme")), 283)

    def test_bad_pack_and_unsupported_selections(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "broken"
            p.write_bytes(PACK.read_bytes()[:-1])
            with self.assertRaisesRegex(ValueError, "integrity"), Bank(p):
                self.fail()
        for option in (["--difficulty", "normal"], ["--domain", "math"], ["--version", "3"],
                       ["--workload", "code"], ["--requests", "1"]):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                cli.parser().parse_args(["quality", *option])

    def test_numeric_grader(self):
        item = dict(domain="science", samples=[
            dict(bindings={"a": 2}, expected=[4.0]), dict(bindings={"a": 3}, expected=[9.0])])
        for value in ("a*a", "a^2", "sqrt(a**4)", "<think>internal</think>\n a**2"):
            self.assertTrue(grade(item, value))
        for value in ("4", "a**9999999", "4 # or 9", "float('inf')", "a * a + 0.1", "a.__class__",
                      "1 / 0", "True", "[true]", "[]", "a**2\nother", "1e999", "sqrt(-1)", ""):
            self.assertFalse(grade(item, value))
        pair = dict(domain="math", samples=[dict(bindings={}, expected=[2.0, .5])])
        self.assertTrue(grade(pair, '["sqrt(4)","1/2"]'))
        self.assertFalse(grade(pair, '[0.5,2]'))

    def test_structured_and_instruction_answers(self):
        arrays = {"domain": "abstract", "target": [[[1, 2]]]}
        self.assertTrue(grade(arrays, "[ [ [1, 2] ] ]"))
        self.assertFalse(grade(arrays, "[[[true,2]]]"))
        self.assertFalse(grade(arrays, "[[[1,2]]]\nmaybe"))
        self.assertTrue(grade(dict(domain="logic", target="[one, two]"), "One,two"))
        self.assertTrue(grade(dict(domain="context", target=["Xa"]), '["Xa"]'))
        self.assertFalse(grade(dict(domain="context", target=["Xa"]), '["xa"]'))
        rules = dict(domain="instructions", rules=[
            ["letter_frequency", dict(let_relation="at least", let_frequency=2, letter="k")],
            ["number_highlighted_sections", dict(num_highlights=1)],
            ["number_bullet_lists", dict(num_bullets=2)], ["no_comma", {}]])
        self.assertTrue(grade(rules, "* **Key**\n* Knob"))
        self.assertFalse(grade(rules, "* **Key**\n* Knob,"))
        self.assertFalse(grade(rules, "* Key\n* Knob"))

    def test_actual_logic_and_grid_formats(self):
        with Bank() as bank:
            for item in bank.items("extreme"):
                if item["domain"] in ("context", "abstract", "logic"):
                    gold = item["target"]
                    self.assertTrue(grade(item, gold if isinstance(gold, str) else json.dumps(gold)))
                    self.assertFalse(grade(item, "[]"))

    def test_bank_function_call_sequences(self):
        with Bank() as bank:
            for item in bank.items("extreme"):
                if item["domain"] != "functions":
                    continue
                sim = Functions(item)
                self.assertFalse(sim.success())
                for name, rows in item["lookups"].items():
                    for arguments, observation in rows:
                        self.assertEqual(sim.call(name, arguments), observation)
                for stage in item["stages"]:
                    for name, arguments in reversed(stage):
                        sim.call(name, arguments)
                self.assertTrue(sim.success())
                sim.call(name, arguments)
                self.assertFalse(sim.success())

    def test_virtual_terminal_is_state_based(self):
        term = Terminal(dict(files={"/a": "b\nb\na\n"}, expected={"/a": "a\nb\n"}))
        self.assertNotEqual(term.call("shell", {"command": "cat /missing"})["status"], 0)
        self.assertNotEqual(term.call("shell", {"command": "unknown --version"})["status"], 0)
        self.assertEqual(term.call("shell", {"command": "sort a | uniq > /a"})["status"], 0)
        self.assertTrue(term.success())
        term.call("shell", {"command": "echo extra > extra"})
        self.assertFalse(term.success())
        term.call("shell", {"command": "rm extra"})
        self.assertTrue(term.success())
        self.assertEqual(term.call("shell", {"command": "echo 'a|b' | cut -d '|' -f 2"})["stdout"], "b\n")

    def test_agent_disruption_requires_recovery(self):
        card = {"id": "start", "use": {"a": 2}, "give": {"b": 1}, "cost": 2}
        sim = Agent(dict(stock={"a": 2}, budget=2, cards=[card], goal={"b": 1},
                         events={"start": [dict(card, id="second")]}, ticket="q"))
        token = sim.call("reserve", {"id": "start"})["ticket"]
        self.assertIn("error", sim.call("commit", {"ticket": token}))
        self.assertEqual(sim.budget, 2)
        self.assertFalse(sim.success())
        sim.call("cancel", {"ticket": token})
        token = sim.call("reserve", {"id": "second"})["ticket"]
        sim.call("commit", {"ticket": token})
        self.assertTrue(sim.success())
        self.assertEqual(sim.budget, 0)


class Coding(unittest.TestCase):
    def test_isolated_worker(self):
        doc = dict(domain="coding", entry="f", cases=[[[1], "2"], [[2], "3"]])
        with CodeRunner() as runner:
            self.assertTrue(grade(doc, "def f(n):\n    print('private')\n    return n+1", runner))
            for value in ("def f(n): return 2", "invalid.", "def f(n): return open('nonexistent').read()",
                          "def f(n): return True", "def f(n):\n while True: pass"):
                self.assertFalse(grade(doc, value, runner))
            self.assertTrue(grade(doc, "def f(n): return 1+n", runner))


class Stream(unittest.TestCase):
    class Response(BytesIO):
        def getheader(self, key, default):
            return "text/event-stream"

    def test_fragmented_calls(self):
        chunks = [
            {"reasoning_content": "internal"},
            {"tool_calls": [{"index": 0, "id": "a", "function": {"name": "she", "arguments": '{"comm'}}]},
            {"tool_calls": [{"index": 0, "function": {"name": "ll", "arguments": 'and":"pwd"}'}}]},
        ]
        wire = "".join("data: " + json.dumps({"choices": [{"delta": d}]}) + "\n\n" for d in chunks)
        with self.assertRaises(EndpointError):
            client._reply(self.Response(wire.encode()))
        result = client._reply(self.Response((wire + "data: [DONE]\n\n").encode()))
        self.assertEqual(client._requested(result, True), [("shell", {"command": "pwd"})])
        self.assertEqual(result.text, "")
        with self.assertRaises(ValueError):
            client._requested(reply('{"calls":[],"calls":[]}'), False)

    def test_both_tool_modes(self):
        item = {"domain": "terminal", "prompt": "complete test", "files": {"/a": "b"}, "expected": {"/c": "b"}}
        for mode in ("native", "json"):
            def chat(*args):
                messages, tools = args[4:6]
                self.assertEqual(bool(tools), mode == "native")
                if len(messages) > 1:
                    self.assertIn("stdout", messages[-1]["content"])
                payload = {"name": "shell", "arguments": {"command": "ls" if len(messages) == 1 else "mv a c"}}
                if mode == "json":
                    return reply(json.dumps({"calls": [payload]}))
                return reply(calls=[{"id": "t", "function": {"name": "shell", "arguments": json.dumps(payload["arguments"])}}])
            with patch.object(client, "chat", side_effect=chat) as ask:
                self.assertTrue(client.evaluate(item, None, "", "demo", settings(tool_mode=mode), None))
                self.assertEqual(ask.call_count, 2)
