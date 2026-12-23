"""Fixed, answer-only smoke checks for streaming Chat Completions servers."""

from __future__ import annotations

import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from http.client import HTTPException
from urllib.parse import urlencode

from . import control
from .api import EndpointError, complete
from .cache import cached_page
from .data import _read

VERSION = "fixed-12-v2"
MAX_ANSWER_TOKENS = 8192
QUESTION_TIMEOUT_S = 120
MMLU = "MMLU-Redux 2.0"
ARC = "ARC-Challenge"
GSM = "GSM8K"
MMLU_DATA = "edinburgh-dawg/mmlu-redux-2.0"
MMLU_REV = "372ea425445d51e1ba1188c56e5e893f8138621f"


@dataclass(frozen=True)
class Source:
    task: str
    dataset: str
    config: str
    split: str
    count: int
    revision: str
    sha256: str


# Zero-based offsets in the upstream labeled splits. Pin the full returned
# rows, including labels and choice order. Never substitute a different item.
SOURCES = (
    Source(MMLU, MMLU_DATA, "elementary_mathematics", "test", 1, MMLU_REV,
           "6fa55774b30ec8a9aa6595c58645a14c26e113e722c80bacba518afb951db439"),
    Source(MMLU, MMLU_DATA, "conceptual_physics", "test", 1, MMLU_REV,
           "e91157a5c3e399b3fb4813e3881f23d89435a46feaee35e473dd94b055dc66dd"),
    Source(MMLU, MMLU_DATA, "high_school_geography", "test", 1, MMLU_REV,
           "4f8be4e451f74bb81fec143b6dc3b2038590439d1951374ec4863e9acd5326d7"),
    Source(ARC, "allenai/ai2_arc", "ARC-Challenge", "test", 3,
           "210d026faf9955653af8916fad021475a3f00453",
           "76d9c9396c32710a175460fcf113c823fec6accc7b4a21d70cb5ad561866ca2e"),
    Source(GSM, "openai/gsm8k", "main", "test", 6, "740312add88f781978c0658806c59bc2815b9866",
           "6ae9f3ca071b202105f0c0b2615644873aedc71b516a060ad657dee55a0553b8"),
)


def load_questions(source):
    params = urlencode({"dataset": source.dataset, "config": source.config, "split": source.split,
                        "offset": 0, "length": source.count})

    def download():
        return _read("https://datasets-server.huggingface.co/rows?" + params, 1_000_000,
                     revision=source.revision)

    return cached_page((source.revision, source.sha256), download, lambda data: _parse_rows(source, data))


def _parse_rows(source, payload):
    items = json.loads(payload)["rows"]
    if ([x["row_idx"] for x in items] != list(range(source.count))
            or any(x.get("truncated_cells") for x in items)):
        raise ValueError("Incomplete or reordered check rows")
    rows = [x["row"] for x in items]
    normalized = json.dumps(rows, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    if hashlib.sha256(normalized).hexdigest() != source.sha256:
        raise ValueError("Fixed question content changed")
    return [question(source.task, row) for row in rows]


def question(task, row):
    """Keep solutions, answer keys and annotations out of the user message."""
    if task == GSM:
        _, marker, answer = row["answer"].rpartition("####")
        expected = parse_answer(task, answer) if marker else None
        if expected is None:
            raise ValueError("Missing GSM8K numeric key")
        return (row["question"].strip() + "\n\nGive only the final numeric answer, without units.", expected)
    if task == MMLU:
        if row["error_type"] != "ok" or row["correct_answer"] not in (None, str(row["answer"])):
            raise ValueError("Ambiguous MMLU label")
        stem, choices, index = row["question"].strip(), row["choices"], row["answer"]
    elif task == ARC:
        labels = row["choices"]["label"]
        if labels != list("ABCD"):
            raise ValueError("Unexpected ARC choice order")
        stem = row["question"].strip()
        choices, index = row["choices"]["text"], labels.index(row["answerKey"])
    else:
        raise ValueError("Unknown check task")
    if len(choices) != 4 or index not in range(4):
        raise ValueError("Invalid choice key")
    options = "\n".join(f"{letter}. {option.strip()}" for letter, option in zip("ABCD", choices))
    return f"{stem}\n\n{options}\n\nReply only with the correct letter (A, B, C or D).", "ABCD"[index]


def parse_answer(task, text):
    """Accept a single final answer. Never search explanations for a matching option."""
    # Some servers serialize reasoning inside content, others in a separate delta.
    visible = text.rsplit("</think>", 1)[-1].strip()
    if not visible or "<think>" in visible:
        return None
    line = visible.splitlines()[-1].strip()
    # Remove outer markup only. Stripping internal asterisks would grade
    # an expression such as "1**8" as the integer "18".
    for _ in range(2):
        line = line.removesuffix(".").strip()
        for marker in ("**", "\x60"):
            if line.startswith(marker) and line.endswith(marker):
                line = line[len(marker):-len(marker)].strip()
        line = re.sub(r"^(?:(?:the )?(?:final )?answer(?: is)?|final)(?:\s*[:=]\s*|\s+)|^####\s*",
                      "", line, flags=re.I).strip()
    line = line.strip("$").strip()
    boxed = re.fullmatch(r"\\boxed\{([^{}]+)\}", line)
    if boxed:
        line = boxed[1].strip()
    if task == GSM:
        if not re.fullmatch(r"-?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.0+)?", line):
            return None
        integer = line.replace(",", "").split(".")[0]
        digits = integer.lstrip("-").lstrip("0") or "0"
        return "-" + digits if integer.startswith("-") and digits != "0" else digits
    match = re.fullmatch(r"(?:\(([A-D])\)|([A-D]))", line.upper())
    return (match[1] or match[2]) if match else None


def check_one(endpoint, api, model, task, prompt, expected, temperature):
    try:
        reply = complete(endpoint, api, model, prompt, MAX_ANSWER_TOKENS, temperature,
                         total_timeout=QUESTION_TIMEOUT_S)
    except (OSError, EndpointError, ValueError):
        return "request_error"
    if reply.elapsed_ms >= QUESTION_TIMEOUT_S * 1000 or reply.error == "Request deadline exceeded":
        return "timeout"
    if reply.error:
        return "request_error"
    if reply.finish_reason == "length":
        return "truncated"
    actual = parse_answer(task, reply.text)
    if actual is None:
        return "invalid" if reply.text.strip() else "no_answer"
    return "pass" if actual == expected else "wrong"


def _counts(items):
    states = [item["status"] for item in items]
    return {"passed": states.count("pass"), "total": len(states),
            "unavailable": sum(s in ("source_error", "request_error", "timeout") for s in states),
            "invalid": sum(s in ("invalid", "no_answer", "truncated") for s in states)}


def prepare_checks(notify):
    """Populate and validate the fixed pages without generating anything."""
    for source in SOURCES:
        notify(f"Preparing fixed questions · {source.task} / {source.config}")
        try:
            load_questions(source)
        except (OSError, HTTPException, KeyError, IndexError, TypeError, ValueError) as exc:
            raise ValueError(f"Cannot prepare {source.task} / {source.config}. "
                             "Check the data connection and source revision.") from exc


def run_checks(endpoint, api, model, temperature, notify):
    """Run once per invocation, in fixed order, outside all timed groups."""
    groups = {}
    totals = {}
    for source in SOURCES:
        totals[source.task] = totals.get(source.task, 0) + source.count
    notify("Fixed Checks · 12 questions before timing")
    interrupted = False
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = []
        try:
            for source in SOURCES:
                jobs.append((source, control.submit(pool, load_questions, source)))
            for source, job in jobs:
                items = groups.setdefault(source.task, [])
                try:
                    pairs = control.result(job)
                except (OSError, HTTPException, KeyError, IndexError, TypeError, ValueError):
                    notify(f"  {source.task} / {source.config} · fixed source unavailable or changed")
                    pairs = None
                for i in range(source.count):
                    if pairs is None:
                        status = "source_error"
                    else:
                        prompt, expected = pairs[i]
                        status = check_one(endpoint, api, model, source.task, prompt, expected, temperature)
                    items.append({"id": f"{source.dataset}/{source.config}/{source.split}/{i}", "status": status})
                    notify(f"  {source.task}  {len(items)}/{totals[source.task]}  {status.replace('_', ' ')}")
        except KeyboardInterrupt:
            control.cancel()
            for _, job in jobs:
                job.cancel()
            if not any(groups.values()):
                raise
            interrupted = True
    tasks = [{"name": name, **_counts(items), "items": items} for name, items in groups.items() if items]
    result = {"version": VERSION, "max_output_tokens": MAX_ANSWER_TOKENS,
              "timeout_s": QUESTION_TIMEOUT_S, "tasks": tasks,
              **_counts([it for task in tasks for it in task["items"]])}
    if interrupted:
        result.update(interrupted=True, planned=sum(totals.values()))
    result["rating"] = check_band(result).key
    return result


@dataclass(frozen=True)
class CheckBand:
    key: str
    label: str
    rgb: tuple[int, int, int]


CHECK_BANDS = {
    "danger": CheckBand("danger", "Danger · Check reasoning reliability", (255, 98, 103)),
    "warning": CheckBand("warning", "Warning", (255, 169, 66)),
    "pass": CheckBand("pass", "Pass", (87, 216, 151)),
    "incomplete": CheckBand("incomplete", "Incomplete", (179, 185, 197)),
}


def check_band(result):
    """A display heuristic for this set only. Do not diagnose on a partial run."""
    if result["total"] != 12 or result["unavailable"]:
        return CHECK_BANDS["incomplete"]
    passed = result["passed"]
    return CHECK_BANDS["danger" if passed <= 5 else "warning" if passed <= 9 else "pass"]


def score_text(result):
    """An unavailable source is never presented as a model error."""
    if result["unavailable"] == result["total"]:
        return "N/A"
    score = f'{result["passed"]}/{result["total"]}'
    if result["unavailable"]:
        score += f' ({result["unavailable"]} N/A)'
    return score
