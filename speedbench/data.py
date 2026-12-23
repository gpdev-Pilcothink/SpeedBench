"""Collect bounded, versioned public source ranges and extract eligible records."""

from __future__ import annotations

import hashlib
import json
import tempfile
import zlib
import random
import re
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from . import __version__, control
from .workloads import WORKLOADS


LANGUAGES = ("en", "ko", "zh", "ja")
HARD_GROUPS = WORKLOADS + LANGUAGES
# Largest observed raw byte count required to obtain 1.3M usable tokens.
# See docs/README.md#budgets for seeds, counters and the 1.2x safety factor.
MEASURED_BYTES = {
    "prose": 198_000_000, "code": 189_000_000,
    "random": 121_000_000, "pattern": 176_000_000,
    "math": 14_000_000, "reasoning": 15_479_972,
}
READ_BUFFER = 1024 * 1024
LOWRAM_BUFFER = 256 * 1024
LANGUAGE_BYTES = 5_000_000
LITERATURE_BYTES = 5_020_475
HF = "https://huggingface.co/datasets/nvidia"
DOCS = ("Retrieval-Synthetic-NVDocs-v1", "1c0d1856f3fb595b2dda98d4b61061fa6d782d51",
        "nv_pp_dd_sdg.json", 817247067)
ML_V2 = ("Nemotron-SFT-Multilingual-v2", "c42da2575fb4ed08b2e9787bc1e391a74e9ec270")
# File sizes belong to these exact revisions. A random byte start is chosen
# before the first HTTP request. The ranges can wrap once to the file head.
FILES = {
    "prose": DOCS, "random": DOCS, "pattern": DOCS,
    "code": ("Nemotron-Competitive-Programming-v1", "57eaa481cf4fcaaef665d038da8b39e97fd5a1ce",
             "data/infinibyte.part_00.jsonl", 24706580148),
    "math": ("Nemotron-RL-math-OpenMathReasoning", "219bf0170cd87cd5db2bbf33715ce9ea43a2c59c",
             "train.jsonl", 71026675),
    "reasoning": ("Nemotron-RL-ReasoningGym-v1", "4c25c3b67c94c2201339232139b0315a03ac84f7",
                  "data/train.jsonl", 30733610),
    "en": ("Nemotron-Science-v1", "8c656d058a5646c5a9af8c1902e645d0fc087eef",
           "data/RQA.jsonl", 816024116),
    "ko": (*ML_V2, "ultra-v3_stem_ko_translated_postedit_final.jsonl", 142751847),
    "ja": (*ML_V2, "ultra-v3_stem_ja_translated_postedit_final.jsonl", 67471190),
    "zh": ("Nemotron-SFT-Multilingual-v1", "f9a3a949a987430f00b4a718a5bf2a111361d4e9",
           "data/super-v3_stem_zh_translated_postedit_final.jsonl", 2857414655),
}
STRUCTURED = "Nemotron-RL-Instruction-Following-Structured-Outputs-v2"
STRUCTURED_REV = "269b4e6f148fbd302b76eadca87ecd6f9ad6a507"
JSON_FILE = "direct_generation/train-00000-of-00001.parquet"
JSON_BYTES = 197_883_388
JSON_SHA256 = "c3466b2b1ba4f01d12b322dc88d4f19d1eae2a2e7ed2a7800b755e0a3d74e96b"
JSON_ROWS = 28_145
PLAYS_REV = "1988543054fe9f8cab0b08087eb868c4da4c9094"
PLAYS_URL = f"https://raw.githubusercontent.com/ai-dynamo/aiperf/{PLAYS_REV}/src/aiperf/dataset/generator/assets/shakespeare.txt"


def byte_limit(group):
    if group in LANGUAGES:
        return LANGUAGE_BYTES
    if group == "json":
        return JSON_BYTES
    if group == "literature":
        return LITERATURE_BYTES
    limit = (MEASURED_BYTES[group] * 6 + 4) // 5  # ceil(measured × 1.2) in whole bytes
    return min(limit, FILES[group][3]) if group in FILES else limit


def byte_ranges(length, start, limit):
    """Yield (offset, length) parts of a half-open circular window, at most one lap."""
    if not 0 <= start < length or limit <= 0:
        raise ValueError("Invalid source range")
    total = min(limit, length)
    first = min(total, length - start)
    yield start, first
    if total > first:
        yield 0, total - first


def _open_source(url, headers, notify=None):
    for retry in range(3):
        control.checkpoint()
        try:
            return urlopen(Request(url, headers=headers), timeout=75)
        except HTTPError as exc:
            if retry == 2 or exc.code not in {429, 500, 502, 503, 504}:
                raise
            wait = exc.headers.get("Retry-After", "")
            exc.close()
            delay = int(wait) if wait.isdigit() else (65 if exc.code == 429 else 2 ** retry)
            if notify:
                notify(f"  Source HTTP {exc.code} · retrying in {delay}s")
            control.backoff(delay)


def _source_socket(response):
    return getattr(getattr(getattr(response, "fp", None), "raw", None), "_sock", None)


@control.network_call
def _read(url, size, *, revision=None):
    """Only used for the five small, pinned Fixed Checks pages."""
    headers = {"User-Agent": f"SpeedBench/{__version__}", "Accept-Encoding": "identity"}
    with _open_source(url, headers) as response, control.watch_socket(_source_socket(response)):
        if revision and response.headers.get("X-Revision") != revision:
            raise ValueError("The public dataset viewer revision changed")
        return response.read(size)


@control.network_blocks
def _source_blocks(url, offset, size, length, *, lowram=False, notify=None):
    """One request per continuous miss, or three smaller ranges in low-RAM mode.

    HTTP range size and in-memory buffer size are independent. A host that
    ignores a range is safe only when we intended to read the entire file.
    """
    headers = {"User-Agent": f"SpeedBench/{__version__}", "Accept-Encoding": "identity"}
    full = offset == 0 and size == length
    parts = min(3, size) if lowram else 1
    buffer_size = LOWRAM_BUFFER if lowram else READ_BUFFER
    for i in range(parts):
        control.checkpoint()
        first = offset + size * i // parts
        end = offset + size * (i + 1) // parts
        if not full or parts > 1:
            headers["Range"] = f"bytes={first}-{end - 1}"
        if notify and parts > 1:
            notify(f"  Low RAM · part {i + 1}/{parts}")
        with _open_source(url, headers.copy(), notify) as response, control.watch_socket(_source_socket(response)):
            if full and first == 0 and response.status == 200:
                end = length
            elif (response.status != 206 or
                  response.headers.get("Content-Range") != f"bytes {first}-{end - 1}/{length}"):
                raise ValueError("Source did not honor the requested range. Full download refused.")
            remaining = end - first
            while remaining:
                control.checkpoint()
                block = response.read(min(buffer_size, remaining))
                control.checkpoint()
                if not block or len(block) > remaining:
                    raise OSError("Incomplete or invalid source range")
                remaining -= len(block)
                yield block
            if response.read(1):
                raise ValueError("Source exceeded the requested byte count")
            if end == offset + size:
                return


def language_text(row):
    metadata = row.get("metadata") or {}
    licenses = {str(v).strip().lower() for v in (row.get("license"), metadata.get("license")) if v}
    if licenses != {"cc-by-4.0"}:
        return ""
    return "\n\n".join(m["content"].strip() for m in row.get("messages", [])
                       if m.get("role") == "user" and isinstance(m.get("content"), str)
                       and m["content"].strip() not in ("", "-"))


def extract_records(group, raw, *, head=True, tail=True):
    # Trim torn records before decoding. Never combine half-records across a wrap.
    if not head:
        raw = raw.partition(b"\n")[2]
    if not tail:
        raw = raw.rpartition(b"\n")[0]
    if group == "literature":
        yield raw.decode("utf-8-sig")
        return
    if group == "json":
        yield zlib.decompress(raw).decode("utf-8")
        return
    if group in ("prose", "pattern", "random"):
        if b'    "text": ' not in raw:
            return
        for match in re.finditer(rb'^    "text": (".*"),\r?$', raw, re.M):
            for line in json.loads(match[1]).splitlines():
                if len(line.split(None, 9)) >= 10 and re.search(r"[.!?]", line):
                    if group == "random":
                        yield from re.split(r"(?<=[.!?])\s+", line)
                    else:
                        yield line
        return
    for line in raw.splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if group in LANGUAGES:
            yield language_text(row)
        elif row.get("license", "cc-by-4.0") == "cc-by-4.0":
            if group == "code":
                for message in row["messages"]:
                    if message.get("role") == "assistant":
                        yield from re.findall(r"\x60{3}(?:python|py)[ \t]*\r?\n(.*?)\r?\n\x60{3}",
                                              message.get("content") or "", re.S | re.I)
            elif isinstance(row.get("question"), str):
                yield row["question"]


def source_identity(group):
    """Use the pinned upstream file as the lock and byte-sharing boundary."""
    if group == "json":
        return "json", (STRUCTURED, STRUCTURED_REV, JSON_FILE, JSON_SHA256)
    if group == "literature":
        return group, (PLAYS_URL, LITERATURE_BYTES)
    return ("nvdocs" if FILES[group] == DOCS else group), FILES[group]


def _json_file(store, notify, lowram):
    """Cache exactly one verified upstream Parquet file under the writer lock."""
    path = store.path.with_suffix(".parquet")
    window = {"start": 0, "bytes": JSON_BYTES, "ranges": []}
    if path.is_file() and path.stat().st_size == JSON_BYTES:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(LOWRAM_BUFFER if lowram else READ_BUFFER), b""):
                control.checkpoint()
                digest.update(block)
        if digest.hexdigest() == JSON_SHA256:
            return window, 0

    url = f"{HF}/{STRUCTURED}/resolve/{STRUCTURED_REV}/{JSON_FILE}"
    digest = hashlib.sha256()
    used = 0
    last_notice = time.monotonic()
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.stem + "-", suffix=".part",
                                         delete=False) as output:
            temporary = path.parent / output.name
            for block in _source_blocks(url, 0, JSON_BYTES, JSON_BYTES, lowram=lowram, notify=notify):
                output.write(block)
                digest.update(block)
                used += len(block)
                if notify and time.monotonic() - last_notice >= 5:
                    notify(f"  JSON · {used / 1e6:.2f} / {JSON_BYTES / 1e6:.2f} MB")
                    last_notice = time.monotonic()
            if used != JSON_BYTES or digest.hexdigest() != JSON_SHA256:
                raise ValueError("Incomplete or changed Structured Outputs Parquet file")
        control.checkpoint()
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return window, used


def _json_rows(store, *, lowram=False):
    """Scan bounded batches once and index just the original schema strings.

    A small compressed projection permits random access without loading the
    Parquet table or keeping per-run prompts on disk.
    """
    try:
        from arro3.io import read_parquet
    except ImportError as exc:
        raise ValueError("JSON input requires arro3-io. Reinstall SpeedBench with its dependencies.") from exc
    total = pos = 0
    with store.path.with_suffix(".parquet").open("rb") as file:
        for batch in read_parquet(file, batch_size=32 if lowram else 128):
            control.checkpoint()
            total += batch.num_rows
            columns = [batch.column(k).to_pylist() for k in ("schema_type", "schema_str", "agent_ref")]
            for kind, text, ref in zip(*columns):
                if kind != "json" or "tool" in str(ref or {}).lower() or not isinstance(text, str):
                    continue
                if not isinstance(json.loads(text), dict):
                    continue
                raw = zlib.compress(text.encode("utf-8"), 1)
                store.save_bytes(pos, raw)
                yield pos, raw
                pos += len(raw)
    if total != JSON_ROWS:
        raise ValueError("Unexpected Structured Outputs row count")


def fetch_window(group, seed, store, *, notify=None, lowram=False):
    """Download missing portions once. Only the first writer chooses the raw window."""
    rng = random.Random(f"{seed}:source:{group}")
    limit = byte_limit(group)
    if group == "json":
        return _json_file(store, notify, lowram)
    if group == "literature":
        start, url, length = 0, PLAYS_URL, LITERATURE_BYTES
    else:
        dataset, rev, filename, length = FILES[group]
        start = rng.randrange(length)
        url = f"{HF}/{dataset}/resolve/{rev}/{filename}"
    ranges = list(byte_ranges(length, start, limit))
    used = 0
    last_notice = time.monotonic()
    for offset, size in ranges:
        # Prose, Random and Pattern use different views of the same NVDocs file.
        # A range that another view already downloaded is read from disk.
        for begin, count in store.missing(offset, size):
            pos = begin
            for block in _source_blocks(url, begin, count, length, lowram=lowram, notify=notify):
                store.save_bytes(pos, block)
                pos += len(block)
                used += len(block)
                if notify and time.monotonic() - last_notice >= 5:
                    notify(f"  {group} · {used / 1e6:.2f} MB downloaded")
                    last_notice = time.monotonic()
    return {"start": start, "bytes": sum(n for _, n in ranges), "ranges": ranges}, used


def _lines(chunks, offset, *, tail):
    """Return raw line locations, discarding torn edges but keeping adjacent blocks intact."""
    skip = offset != 0
    pending = b""
    position = offset
    for block in chunks:
        *lines, pending = (pending + block).split(b"\n")
        for line in lines:
            if not skip and line.strip():
                yield position, line
            skip = False
            position += len(line) + 1
    if tail and not skip and pending.strip():
        yield position, pending


def _literature_rows(chunks):
    pending = b""
    start = size = 0
    passage = bytearray()
    for block in chunks:
        *lines, pending = (pending + block).split(b"\n")
        for line in lines:
            passage.extend(line)
            passage.append(10)
            size += len(line.decode("utf-8")) + 1
            if size >= 1024:
                yield start, bytes(passage)
                start += len(passage)
                size = 0
                passage.clear()
    passage.extend(pending)
    if passage:
        yield start, bytes(passage)


def source_rows(group, store, window, *, lowram=False):
    """Stream individual raw rows while building the on-disk record index."""
    if group == "json":
        yield from _json_rows(store, lowram=lowram)
        return
    for offset, size in window["ranges"]:
        chunks = store.chunks(offset, size)
        if group == "literature":
            yield from _literature_rows(chunks)
        else:
            yield from _lines(chunks, offset, tail=offset + size == FILES[group][3])
