"""SpeedBench's deterministic graders. No model-written expression reaches Python eval."""

from __future__ import annotations

import ast
import json
import math
import operator
import re


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate key")
    return obj


def _bad_constant(value):
    raise ValueError("Invalid number")


def decode_json(text):
    return json.loads(text, object_pairs_hook=_unique, parse_constant=_bad_constant)


def _visible(text):
    """Ignore inline reasoning while preserving visible answer formatting."""
    if "</think>" in text:
        text = text.rsplit("</think>", 1)[1]
    elif text.lstrip().startswith("<think>"):
        return ""
    return text.strip()


def answer(text):
    """Accept one outer code fence or a final answer after a reasoning block."""
    text = _visible(text)
    fence = re.fullmatch(r'```(?:json|python|py|text)?[ \t]*\n(.*?)\n?```', text, re.I | re.S)
    return fence[1].strip() if fence else text


def same(actual, expected):
    """Structural equality without Python's True == 1 or bool/int aliasing."""
    if type(expected) is not type(actual):
        return False
    if isinstance(expected, (tuple, list)):
        return len(actual) == len(expected) and all(same(a, b) for a, b in zip(actual, expected))
    if isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(same(actual[k], v) for k, v in expected.items())
    return actual == expected


_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.Pow: math.pow}
_FUNCTIONS = {"sqrt": math.sqrt, "sin": math.sin, "cos": math.cos, "ln": math.log,
              "log": math.log, "exp": math.exp, "abs": abs}


def _scalar(node, variables):
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        result = float(node.value)
    elif isinstance(node, ast.Name):
        result = variables[node.id]
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        result = _scalar(node.operand, variables) * (-1 if isinstance(node.op, ast.USub) else 1)
    elif isinstance(node, ast.BinOp):
        result = _OPS[type(node.op)](_scalar(node.left, variables), _scalar(node.right, variables))
    elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
          and len(node.args) == 1 and not node.keywords):
        result = _FUNCTIONS[node.func.id](_scalar(node.args[0], variables))
    else:
        raise ValueError("Unsupported expression")
    if not math.isfinite(result) or abs(result) > 1e100:
        raise ValueError("Out of range")
    return result


def expression(value, variables):
    if type(value) not in (str, int, float):
        raise ValueError("Expected one expression")
    text = str(value).strip()
    if not 0 < len(text) < 384 or not re.fullmatch(r"[a-zA-Z0-9_+*/^(). \t-]+", text):
        raise ValueError("Invalid arithmetic")
    tree = ast.parse(text.replace("^", "**"), mode="eval")
    return _scalar(tree.body, {"pi": math.pi, "e": math.e, **variables})


def _numeric(record, text):
    expressions = decode_json(text) if text.startswith(("[", '"')) else [text]
    if isinstance(expressions, str):
        expressions = [expressions]
    if not isinstance(expressions, list):
        return False
    for sample in record["samples"]:
        values = sample["expected"]
        if len(expressions) != len(values):
            return False
        for expr, expected in zip(expressions, values):
            value = expression(expr, sample["bindings"])
            if not math.isclose(value, expected, rel_tol=1e-5, abs_tol=1e-8):
                return False
    return True


def _physical(record, text):
    """Compare numeric values in the specified units, respecting each reference's precision."""
    sample = record["samples"][0]
    expected = sample["expected"]
    try:
        reply = decode_json(text)
        if len(expected) == 1:
            reply = [reply]
        if not isinstance(reply, list) or len(reply) != len(expected):
            return False
        # A single absolute floor could give a passing score for zero at tiny scales.
        return all(type(x) in (int, float) and math.isfinite(x) and abs(x - ref) <= tol
                   for x, ref, tol in zip(reply, expected, sample["tolerance"], strict=True))
    except (ValueError, OverflowError, RecursionError):
        return False


def _instruction(name, spec, text, words):
    def compare(value, target):
        relation = spec.get("relation") or spec.get("capital_relation") or spec.get("let_relation")
        if relation not in {"at least", "less than"}:
            raise RuntimeError("Unsupported comparison")
        return value >= target if relation == "at least" else value < target

    if name == "no_comma":
        return "," not in text
    if name == "english_capital":
        return text.isupper() and bool(re.search("[A-Z]", text))
    if name == "english_lowercase":
        return text.islower() and bool(re.search("[a-z]", text))
    if name == "quotation":
        return len(text) > 2 and text[0] == text[-1] == '"'
    if name == "title":
        return any(s.strip() for s in re.findall(r"<<([^<>\n]+)>>", text))
    if name == "end_checker":
        return text.endswith(spec["end_phrase"])
    if name == "postscript":
        marker = re.escape(spec["postscript_marker"].rstrip("."))
        return bool(re.search(r"(?im)^[ \t]*" + marker + r"\.?(?:[ :\-]|\n)+\S", text))
    if name == "number_placeholders":
        fields = re.findall(r"\[([^\[\]\n]+)\]", text)
        return sum(bool(s.strip()) for s in fields) >= spec["num_placeholders"]
    if name == "number_bullet_lists":
        return len(re.findall(r"(?m)^[ \t]*\*[ \t]+\S", text)) == spec["num_bullets"]
    if name == "number_highlighted_sections":
        highlights = re.findall(r"(?<!\*)(\*{1,2})(?![\s*])([^*\n]+?)(?<!\s)\1(?!\*)", text)
        return len(highlights) >= spec["num_highlights"]
    if name == "number_paragraphs":
        chunks = text.split("***")
        return all(p.strip() for p in chunks) and len(chunks) == spec["num_paragraphs"]
    if name == "number_words":
        return compare(len(words), spec["num_words"])
    if name == "capital_word_frequency":
        return compare(sum(w.isupper() for w in words), spec["capital_frequency"])
    if name == "letter_frequency":
        return compare(text.casefold().count(spec["letter"].casefold()), spec["let_frequency"])
    lower = [w.casefold() for w in words]
    if name == "frequency":
        return compare(lower.count(spec["keyword"].casefold()), spec["frequency"])
    if name == "existence":
        return all(k.casefold() in lower for k in spec["keywords"])
    if name == "forbidden_words":
        return all(k.casefold() not in lower for k in spec["forbidden_words"])
    raise RuntimeError("Unrecognized instruction rule")


def _instructions(record, text):
    words = re.findall(r"[^\W_]+(?:['’][^\W_]+)*", text)
    if not words:
        return False
    return all(_instruction(name, spec, text, words) for name, spec in record["rules"])


def _sequence(text):
    # BBEH free responses use ordered, comma-delimited atoms.
    text = text.strip()
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    return [v.strip().casefold() for v in text.split(",")]


def grade(record, text, runner=None):
    """Malformed model output scores zero. A broken judge must stop the run."""
    if record.get("judge") == "constrained":
        from .instructions import passes
        return passes(record, _visible(text))
    if record.get("judge") == "integer":
        value = _visible(text)
        return bool(re.fullmatch(r"-?[0-9]{1,40}", value)) and int(value) == record["target"]
    if record.get("judge") == "physical":
        value = _visible(text)
        return len(value) <= 4096 and _physical(record, value)
    text = answer(text)
    if not text or len(text) > 100_000:
        return False
    domain = record["domain"]
    if domain == "coding":
        return runner.check(record, text)
    if domain == "instructions":
        return _instructions(record, text)
    if domain == "logic":
        return _sequence(text) == _sequence(record["target"])
    try:
        if domain in ("math", "science"):
            return _numeric(record, text)
        if domain in ("abstract", "context"):
            return same(decode_json(text), record["target"])
    except (ArithmeticError, SyntaxError, ValueError, KeyError, TypeError, RecursionError):
        return False
    raise RuntimeError("Missing quality grader")
