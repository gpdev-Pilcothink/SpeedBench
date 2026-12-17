"""Download a small reproducible NVIDIA-based pack before running a benchmark."""

from __future__ import annotations

import hashlib
import json
import random
import re
from dataclasses import asdict
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .workloads import PATTERN_PROMPT, WORKLOADS, Sample, problem_prompt


HF = "https://huggingface.co/datasets/nvidia"
DOCS = "Retrieval-Synthetic-NVDocs-v1"
DOCS_REV = "1c0d1856f3fb595b2dda98d4b61061fa6d782d51"
DOC_PATHS = (
    "developernvidiacom/httpsdevelopernvidiacomholoscan-sdk",
    "developernvidiacom/httpsdevelopernvidiacommdl-sdk-architecture",
    "nvidiacom/nvidiacom-en-us-data-center-resources-devops-technical-overview",
    "nvidiacom/nvidiacom-en-us-design-visualization-solutions-virtual-reality",
)
CODE = "Nemotron-Competitive-Programming-v1"
CODE_REV = "57eaa481cf4fcaaef665d038da8b39e97fd5a1ce"
STRUCTURED = "Nemotron-RL-Instruction-Following-Structured-Outputs-v2"
MATH = "Nemotron-RL-math-OpenMathReasoning"
MATH_REV = "219bf0170cd87cd5db2bbf33715ce9ea43a2c59c"
REASONING = "Nemotron-RL-ReasoningGym-v1"
REASONING_REV = "4c25c3b67c94c2201339232139b0315a03ac84f7"
LOGIC_TASKS = {"knights_knaves", "propositional_logic", "self_reference", "syllogism", "zebra_puzzles"}
SHAKESPEARE = "https://raw.githubusercontent.com/ai-dynamo/aiperf/main/src/aiperf/dataset/generator/assets/shakespeare.txt"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fetch(url: str, limit: int, *, partial: bool = False) -> bytes:
    headers = {"User-Agent": "SpeedBench/0.1"}
    if partial:
        headers["Range"] = f"bytes=0-{limit - 1}"
    with urlopen(Request(url, headers=headers), timeout=45) as response:
        data = response.read(limit if partial else limit + 1)
    if not partial and len(data) > limit:
        raise ValueError(f"Source exceeded the download limit: {url}")
    return data


def user_text(value) -> str:
    if isinstance(value, str):
        return value.strip() if value.strip() != "-" else ""
    if isinstance(value, list):
        return "\n\n".join(text for message in value
                           if isinstance(message, dict) and message.get("role") == "user"
                           if (text := user_text(message.get("content"))))
    return ""


def jsonl_rows(url: str, limit: int):
    content = fetch(url, limit, partial=True)
    # A range read may end in a partial record.
    for index, line in enumerate(content.split(b"\n")[:-1]):
        if line.strip():
            yield index, json.loads(line)


def problem_samples(workload: str) -> list[Sample]:
    if workload == "math":
        dataset, revision, path = MATH, MATH_REV, "train.jsonl"
    else:
        dataset, revision, path = REASONING, REASONING_REV, "data/train.jsonl"
    url = f"{HF}/{dataset}/resolve/{revision}/{path}"
    samples = []
    seen = set()
    for index, row in jsonl_rows(url, 1024 * 1024):
        if workload == "reasoning":
            task = (row.get("metadata") or {}).get("source_dataset")
            if task not in LOGIC_TASKS:
                continue
        # Import just the question. The source rows also contain answers and verification data.
        question = user_text(row.get("question"))
        if not question or question in seen:
            continue
        seen.add(question)
        source = f"nvidia/{dataset}@{revision}#{path}:row={index}"
        samples.append(Sample(f"nv-{workload}-{index}", workload, problem_prompt(workload, question), source))
        if len(samples) == 128:
            break
    return samples


def code_samples() -> list[Sample]:
    url = f"{HF}/{CODE}/resolve/{CODE_REV}/data/infinibyte.part_00.jsonl"
    samples = []
    seen = set()
    for index, row in jsonl_rows(url, 8 * 1024 * 1024):
        prompt = next((text for key in ("question", "prompt", "messages", "input")
                       if (text := user_text(row.get(key)))), "")
        if len(prompt) < 200 or prompt in seen:
            continue
        seen.add(prompt)
        samples.append(Sample(f"infinibyte-{index}", "code", prompt + "\n\nProvide the solution as Python code.",
                              f"nvidia/{CODE}@{CODE_REV}#row={index}"))
        if len(samples) == 192:
            break
    return samples


def json_samples() -> list[Sample]:
    samples = []
    for offset in (0, 100):
        query = urlencode({"dataset": "nvidia/" + STRUCTURED, "config": "default", "split": "train",
                           "offset": offset, "length": 100})
        content = fetch("https://datasets-server.huggingface.co/rows?" + query, 8 * 1024 * 1024)
        for record in json.loads(content)["rows"]:
            row = record["row"]
            agent = row.get("agent_ref") or {}
            if row.get("schema_type") != "json" or "tool" in str(agent.get("name", "")).lower():
                continue
            params = row.get("responses_create_params") or {}
            prompt = user_text(params.get("input"))
            schema = row.get("schema_str")
            schema = json.loads(schema) if isinstance(schema, str) else schema
            if not prompt or not isinstance(schema, dict):
                continue
            row_index = record["row_idx"]
            row_hash = digest(json.dumps(row, sort_keys=True, ensure_ascii=False).encode())
            schema_text = json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
            if re.sub(r"\s+", "", schema_text) not in re.sub(r"\s+", "", prompt):
                prompt += "\n\nJSON Schema: " + schema_text
            prompt += "\n\nReturn only the JSON object."
            samples.append(Sample(f"structured-json-{row_index}", "json", prompt,
                                  f"nvidia/{STRUCTURED}#row={row_index};sha256={row_hash}", schema=schema))
    return samples


def prepare_pack(path: Path) -> dict[str, int]:
    docs = [fetch(f"{HF}/{DOCS}/resolve/{DOCS_REV}/sample_corpus/nv_pp_random/{part}", 512 * 1024).decode("utf-8")
            for part in DOC_PATHS]
    literature = fetch(SHAKESPEARE, 16 * 1024 * 1024).decode("utf-8-sig")
    if len(literature) < 60_000:
        raise ValueError("The Shakespeare download did not contain enough text")
    literature_source = f"ai-dynamo/aiperf:shakespeare.txt;sha256={digest(literature.encode())}"
    doc_source = f"nvidia/{DOCS}@{DOCS_REV}"
    samples = code_samples() + json_samples()
    for i in range(12):
        rng = random.Random(i)
        lead = i % len(docs)
        ordered = docs[lead:] + docs[:lead]
        source = "\n\n".join(ordered).split(maxsplit=95 * (i // len(docs)))[-1]
        sentences = re.split(r"(?<=[.!?])\s+", "\n\n".join(docs))
        rng.shuffle(sentences)
        start = 2000 + 4500 * i
        scene = literature[start:start + 8000].split("\n", 1)[-1]
        samples.extend((
            Sample(f"nv-prose-{i}", "prose", "Explain the main points in the reference text in clear prose.", doc_source, source),
            Sample(f"nv-random-{i}", "random", "Write a new set of unrelated sentences in the style of these examples.",
                   doc_source + f";sentence-shuffle={i}", " ".join(sentences)),
            Sample(f"aiperf-literature-{i}", "literature", "Continue the excerpt as dialogue and stage directions.",
                   literature_source + f";offset={start}", scene),
            Sample(f"pattern-{i}", "pattern", PATTERN_PROMPT, "speedbench:pattern-v1;context=" + doc_source, source),
        ))
    samples.extend(problem_samples("math"))
    samples.extend(problem_samples("reasoning"))
    counts = {name: sum(sample.workload == name for sample in samples) for name in WORKLOADS}
    if min(counts.values()) < 4:
        raise ValueError(f"Source returned too few usable samples: {counts}")
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            for sample in samples:
                file.write(json.dumps(asdict(sample), ensure_ascii=False) + "\n")
        except BaseException:
            file.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return counts
