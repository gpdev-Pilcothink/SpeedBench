"""Reproducible workload selection and prompt preparation."""

from __future__ import annotations

import hashlib
import json
import random
import re
from dataclasses import dataclass, fields
from pathlib import Path


WORKLOADS = ("prose", "code", "json", "random", "literature", "pattern", "math", "reasoning")
PACK_PATH = Path(".speedbench/nvidia.jsonl")
PATTERN_PROMPT = (
    "Output only the digit 7, repeated 1000 times, with one space between each occurrence. "
    "Ignore any reference text. Do not use punctuation, a code fence, or an explanation."
)
JSON_PROMPT = "Return one JSON object with a title and a list of three findings based on the reference text."
DEMO_SCHEMA = {
    "type": "object", "required": ["title", "findings"], "additionalProperties": False,
    "properties": {
        "title": {"type": "string"},
        "findings": {"type": "array", "minItems": 3, "maxItems": 3, "items": {"type": "string"}},
    },
}

# Original, offline examples. The NVIDIA sample pack is downloaded by prepare-data.
PARAGRAPHS = (
    "A dispatcher assigns incoming work to a group of independent workers. Workers ask for new work only after finishing their current task. The queue absorbs a brief burst, but a sustained burst increases waiting time. A dashboard should show both completed jobs and the age of the oldest outstanding job so that slow service and low demand are easy to distinguish.",
    "An archive stores one immutable copy of a document and a separate record of where it appears. A lookup can therefore name several collections without storing the document several times. When a collection is removed, the archive checks the remaining references before reclaiming space. This makes cleanups slower but leaves other collections readable throughout the operation.",
    "A system may keep a small table of frequently requested records in memory. An entry remains in the table until space is needed or a published revision replaces it. Reads can then be fast even while the backing store is busy. Measuring the hit rate alongside the latency helps explain why a quiet trial can outperform a trial with different request content.",
    "An observatory combines measurements from instruments that sample at different intervals. Each measurement includes a timestamp and an indication of its precision. A missing result is recorded as missing, because a zero would describe a different physical observation. The public report lists the sampling interval beside each figure and makes the original observations available for review.",
    "A transit planner tries to keep the scheduled gap between buses consistent along a busy corridor. When two buses reach a stop together, the rear bus tends to catch up further because the front bus boards most passengers. Holding the second vehicle briefly can reduce the bunching. Planners compare passenger wait times before and after the change across several days.",
    "A workshop tracks stock in small groups because parts from two suppliers can look identical. The inventory system records the supplier, the lot, and the arrival date. A failed inspection affects the recorded lot so technicians can continue using stock that has already passed. Printed labels work even when the workshop loses its network connection.",
    "At a watershed station, measurements made after a storm are more frequent than routine observations. Rain can carry sediment into the river long before the largest rise in water level. Volunteers record the duration and location of a sample and describe conditions as they saw them. Researchers compare events with similar rainfall rather than drawing conclusions from a single storm.",
    "A library offers an online reservation list alongside its desk service. A returned book goes to the oldest eligible reservation, and staff hold it for a specified period. If the reader cannot collect the book, the reservation expires and the next reader receives a notice. Reports count expired reservations so staff can adjust the pickup window during holidays.",
)
CODE_TASKS = (
    "Write Python code for merge_intervals(intervals). Intervals are inclusive pairs of integers. Merge pairs that overlap or touch, return sorted pairs, and handle an empty iterable. Preserve the caller's data and include type annotations.",
    "Write Python code for running_medians(values). Yield the median after each integer arrives, including duplicates and negatives. Resolve even lengths by averaging the middle values. Use heaps and keep memory proportional to the inputs seen.",
    "Implement a Python LRU cache with get and put methods and a positive capacity. Reading a key makes it most recent. Replacing an existing key keeps the size unchanged. Evict the least recent entry when the capacity is exceeded.",
    "Implement Python stable_topological_sort(nodes, edges). For available nodes prefer their order in nodes. Report a cycle with ValueError, accept duplicate edges, and return a list of all nodes when the graph is acyclic.",
    "Write Python code for coalescing successive log records by service. Yield a service name, a count, and the first and last timestamps for each contiguous group. Accept an iterator and process each record only once.",
    "Implement a Python function that yields fixed-size sliding windows over a stream. Use bounded memory, handle an input shorter than the window, and reject a non-positive window size. Return each window as an immutable tuple.",
)
MATH_TASKS = (
    "A tank fills in 6 hours through one pipe and drains in 9 hours through another. If both are open, how long does it take to fill a tank that is one third full?",
    "Find all pairs of positive integers whose greatest common divisor is 6 and whose least common multiple is 180.",
    "A rectangle has perimeter 50 and area 144. What is the length of its diagonal?",
    "Three different books are drawn from five novels and four biographies without replacement. What is the probability of drawing exactly two novels?",
    "Find the remainder when 7 raised to the power 2025 is divided by 100.",
    "A sequence starts at 3. Each term after the first is twice the preceding term plus 5. Find a formula for the nth term and calculate the tenth term.",
    "Find all real values of x for which the square root of (2x + 3) equals x minus 1.",
    "How many distinct arrangements of the letters in BANANA have no two As next to each other?",
    "A cyclist covers equal distances at 18 and 27 kilometers per hour. Find the average speed over the full journey.",
    "A right triangle has legs of lengths 9 and 12. Find the radius of the largest circle that fits inside it.",
    "How many positive integers below 1000 are divisible by 3 or 5 but not by both?",
    "Find the minimum value of x squared plus 16 divided by x for positive real x. Identify where that minimum occurs.",
)
REASONING_TASKS = (
    "Four talks run consecutively. Maya speaks before Jin, Leo speaks immediately after Jin, and Eve speaks before Maya. What is the order?",
    "A red, a blue, and a green box each hold one of a key, a ring, or a coin. The key is in the green box. The blue box holds neither the ring nor the key. Locate each item.",
    "All larks in a garden sing at dawn. Some birds that sing at dawn nest in oaks. Does it follow that some larks nest in oaks? Give a proof or counterexample.",
    "There are two kinds of islanders, those who always tell the truth and those who always lie. Ana says Ben lies. Ben says they are both liars. Which kind is each?",
    "A package was sent by exactly one of Ari, Bo, or Cy. Ari says Bo sent it. Bo says Cy sent it. Cy says Bo is wrong. Exactly one statement is false. Who sent it?",
    "A train stops at Pine, Hill, Lake, and West exactly once each. Lake is second, Pine follows West immediately, and Hill precedes West. Identify the first and last stops.",
    "A light turns on if and only if switches A and B are in opposite positions. The light is off and A is up. What happens if both switches are flipped at the same time?",
    "If the library is open, its sign is lit. If the sign is lit, the gate is unlocked. The gate is locked. Which conclusions about the sign and the library follow?",
    "Three runners wore different colors. Sam finished before Kim and after Lee. The winner wore green, Kim wore blue, and the remaining color was red. Match runners to colors.",
    "An archive requires approval before scanning, and both scanning and tagging before publication. Tagging can happen at any time. List all valid orders of the four steps.",
    "Every copper ticket admits one guest. No guest with a copper ticket may enter the balcony. A guest has entered the balcony. What can be concluded about that guest's ticket?",
    "Each of three crates contains apples, pears, or a mix, one crate of each kind. All three labels are wrong. Which crate should you draw one fruit from to identify all three contents?",
)
SCENES = (
    "(The last ferry has left. The pier is lit by a lamp that keeps going out.)\nMARA: I could swear you said there was another boat.\nEMIL: I said there was another way across.\nMARA: That is the sort of distinction that matters only after dark.\nEMIL: Then let us wait for morning.\n(A bell rings once under the pier.)",
    "(Two sisters stand beside a covered piano in an empty inn.)\nADA: Did you keep the key?\nJO: I thought you had it.\nADA: You always thought I had it, even when it was in your coat.\n(Jo puts her hand in her coat pocket. She draws out a button.)\nJO: This will have to do.",
    "(A courier sets down a damp envelope.)\nTESS: It bears tomorrow's date.\nCOURIER: That part of the delivery is correct.\nTESS: And the name?\nCOURIER: You will know better than I do.\n(Tess turns the envelope over. From the back room comes the sound of a chair scraping the floor.)",
    "(At an unfinished platform, a station clock says the same minute twice.)\nLIN: The engineer says it is a minor fault.\nIVAN: The engineer has never missed a train here.\nLIN: Nobody has missed a train here.\nIVAN: What did you say?\n(The clock ticks for the third time.)",
)


@dataclass(frozen=True)
class Sample:
    id: str
    workload: str
    prompt: str
    source: str
    context: str = ""
    schema: dict | None = None


def read_samples(path: Path) -> list[Sample]:
    samples = []
    seen = set()
    allowed = {field.name for field in fields(Sample)}
    with path.open(encoding="utf-8-sig") as file:
        for line_no, line in enumerate(file, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                if not isinstance(row, dict) or row.keys() - allowed:
                    raise ValueError("expected fields id, workload, prompt, source, context and schema")
                sample = Sample(**{"source": "custom", **row})
                if any(not isinstance(getattr(sample, f), str) or not getattr(sample, f).strip()
                       for f in ("id", "prompt", "source")):
                    raise ValueError("id, prompt and source must be non-empty strings")
                if sample.workload not in WORKLOADS or not isinstance(sample.context, str):
                    raise ValueError("invalid workload or context")
                if sample.schema is not None and not isinstance(sample.schema, dict):
                    raise ValueError("schema must be a JSON object")
                if sample.id in seen:
                    raise ValueError(f"duplicate sample ID {sample.id!r}")
                seen.add(sample.id)
                samples.append(sample)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{path}:{line_no}: {exc}") from exc
    if not samples:
        raise ValueError(f"{path} has no samples")
    return samples


def problem_prompt(workload: str, question: str) -> str:
    task = "math problem" if workload == "math" else "logic puzzle"
    return f"Solve this {task}. Give a brief justification before the final answer.\n\n{question}"


def demo_samples() -> list[Sample]:
    samples = []
    for i in range(12):
        rng = random.Random(i)
        docs = list(PARAGRAPHS)
        rng.shuffle(docs)
        text = "\n\n".join(docs)
        sentences = re.split(r"(?<=[.!?])\s+", " ".join(docs))
        rng.shuffle(sentences)
        passages = {
            "prose": ("Explain the reference in clear prose and connect two of its key points.", text, None),
            "code": (CODE_TASKS[i % len(CODE_TASKS)], text, None),
            "json": (JSON_PROMPT + "\nSchema: " + json.dumps(DEMO_SCHEMA), text, DEMO_SCHEMA),
            "random": ("Write a fresh set of unrelated sentences in the style of these examples.", " ".join(sentences), None),
            "literature": ("Continue the last scene as a short stage play. Write the next dialogue and stage directions.",
                           "\n\n".join(SCENES[(i + j) % len(SCENES)] for j in range(len(SCENES))), None),
            "pattern": (PATTERN_PROMPT, text, None),
        }
        for name, (prompt, context, schema) in passages.items():
            source = "speedbench:pattern-v1" if name == "pattern" else "speedbench:offline-demo-v1"
            samples.append(Sample(f"demo-{name}-{i + 1}", name, prompt, source, context, schema))
    for name, questions in (("math", MATH_TASKS), ("reasoning", REASONING_TASKS)):
        for index, question in enumerate(questions, 1):
            samples.append(Sample(f"demo-{name}-{index}", name, problem_prompt(name, question),
                                  "speedbench:offline-demo-v1"))
    return samples


def approximate_tokens(text: str) -> int:
    return max((len(text.encode("utf-8")) + 3) // 4, len(re.findall(r"\w+|[^\w\s]", text)))


class TokenCounter:
    def __init__(self, path: Path | None):
        self.tokenizer = None
        self.identity = "utf8-bytes-and-words-estimate"
        if path is not None:
            try:
                from tokenizers import Tokenizer
            except ImportError as exc:
                raise ValueError("--tokenizer requires the tokenizer extra: pip install '.[tokenizer]'") from exc
            try:
                self.tokenizer = Tokenizer.from_file(str(path))
            except Exception as exc:
                raise ValueError(f"Cannot read tokenizer JSON: {path}") from exc
            self.identity = "tokenizer-json:" + hashlib.sha256(path.read_bytes()).hexdigest()

    def count(self, text: str) -> int:
        if self.tokenizer is not None:
            return len(self.tokenizer.encode(text, add_special_tokens=False).ids)
        return approximate_tokens(text)


def build_prompt(sample: Sample, target: int, counter: TokenCounter) -> str:
    if not sample.context:
        return sample.prompt
    # Preserve the complete task and take a prefix of its context at a word boundary.
    head, tail = "Reference text:\n", "\n\n" + sample.prompt
    ends = [match.end() for match in re.finditer(r"\S+", sample.context)]
    if not ends or counter.count(head + tail) >= target:
        return sample.prompt
    lower, upper = 0, len(ends)
    while lower < upper:
        middle = (lower + upper) // 2
        if counter.count(head + sample.context[:ends[middle]] + tail) <= target:
            lower = middle + 1
        else:
            upper = middle
    if not lower:
        return sample.prompt
    return head + sample.context[:ends[lower - 1]] + tail


def select_samples(samples, workload, requested, warmup, target, counter, seed):
    pool = [sample for sample in samples if sample.workload == workload]
    if not pool:
        raise ValueError(f"No '{workload}' samples in the selected dataset")
    rng = random.Random(f"{seed}:{workload}")
    rng.shuffle(pool)
    prompts = {sample.id: build_prompt(sample, target, counter) for sample in pool}
    pool.sort(key=lambda sample: abs(counter.count(prompts[sample.id]) - target))
    distinct = {}
    for sample in pool:
        distinct.setdefault(prompts[sample.id], sample)
    pool = list(distinct.values())
    if len(pool) > 1 and warmup:
        # Keep the closest prompts for measured requests and reserve different prompts for warmup.
        reserve = min(warmup, max(1, len(pool) - requested))
        first = min(requested, len(pool) - reserve)
        warm_pool = pool[first:first + reserve]
        measured_pool = pool[:first] + pool[first + reserve:]
    else:
        warm_pool = measured_pool = pool
    warm = [warm_pool[i % len(warm_pool)] for i in range(warmup)]
    measured = [measured_pool[i % len(measured_pool)] for i in range(requested)]
    warm = [(sample, prompts[sample.id]) for sample in warm]
    measured = [(sample, prompts[sample.id]) for sample in measured]
    return warm, measured
