"""Disk-backed original sources and bounded, run-local sampling."""

from __future__ import annotations

import hashlib
import json
import random
import tempfile
import time
from array import array
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from . import control
from .cache import Store, cache_path
from .data import HARD_GROUPS, byte_limit, extract_records, fetch_window, source_identity, source_rows


MAX_CONTEXT = 1024 * 1024  # 1M context, including the output allowance.
HARD_TEMPLATE_RESERVE = 1024
MAX_PACK = MAX_CONTEXT * 13 // 10
SAMPLING_VERSION = "disk-window-v5"


class InsufficientData(ValueError):
    """The selected data cannot fill a pool or produce the requested distinct inputs."""


def capacity(context):
    """Nearest whole token to 1.3 times the entire context budget."""
    return min(MAX_PACK, (13 * context + 5) // 10)


class TemporaryTexts(Sequence):
    """Private, delete-on-close UTF-8 records for one workload, never a shared cache."""

    def __init__(self):
        self.file = tempfile.TemporaryFile(mode="w+b", prefix="speedbench-sample-")
        self.offsets = array("Q", [0])

    def __len__(self):
        return len(self.offsets) - 1

    def append(self, text):
        raw = text.encode("utf-8")
        self.file.seek(self.offsets[-1])
        self.file.write(raw)
        self.offsets.append(self.offsets[-1] + len(raw))

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(len(self)))]
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError(index)
        start, end = self.offsets[index], self.offsets[index + 1]
        self.file.seek(start)
        data = self.file.read(end - start)
        if len(data) != end - start:
            raise OSError("Incomplete temporary sample")
        return data.decode("utf-8")

    def clear(self):
        self.file.seek(0)
        self.file.truncate()
        self.offsets = array("Q", [0])

    def close(self):
        self.file.close()
        self.offsets = array("Q", [0])

    def __del__(self):
        # Library users may drop a sampler without an explicit close.
        if hasattr(self, "file"):
            self.file.close()


class IndexedTexts:
    """Read a record on demand. Keep at most the most recent source row decoded."""

    def __init__(self, store, name, key, size):
        self.store, self.name, self.key, self.size = store, name, key, size
        self.order = None
        self.last_pos = None
        self.last_parts = ()

    def __len__(self):
        return self.size

    def __getitem__(self, index):
        if not 0 <= index < self.size:
            raise IndexError(index)
        if self.order is not None:
            index = self.order[index]
        pos, size, part = self.store.record(self.key, index)
        if self.last_pos != pos:
            raw = b"".join(self.store.chunks(pos, size))
            self.last_parts = tuple(extract_records(self.name, raw))
            self.last_pos = pos
        return self.last_parts[part]

    def release_row(self):
        self.last_parts = ()
        self.last_pos = None
        self.store.last = None

    def close(self):
        self.release_row()
        self.store.close()


@dataclass
class Corpus:
    name: str
    texts: Sequence[str] | IndexedTexts
    counts: Sequence[int]
    bytes_read: int = 0
    start: int = 0
    source_bytes: int | None = None
    digest: str | None = None
    cache_hit: bool = False
    download_s: float = 0.0
    index_s: float = 0.0

    @property
    def tokens(self):
        return sum(self.counts)

    def fingerprint(self):
        if self.digest is not None:
            return self.digest
        h = hashlib.sha256()
        for text in self.texts:
            h.update(text.encode("utf-8") + b"\0")
        return h.hexdigest()

    def inventory(self):
        return {"records": len(self.texts), "tokens": self.tokens,
                "bytes": self.bytes_read if self.source_bytes is None else self.source_bytes,
                "download_bytes": self.bytes_read, "cache_hit": self.cache_hit,
                "download_s": self.download_s, "index_s": self.index_s,
                "source_start": self.start, "sha256": self.fingerprint()}

    def release_row(self):
        if isinstance(self.texts, IndexedTexts):
            self.texts.release_row()

    def close(self):
        if isinstance(self.texts, (IndexedTexts, TemporaryTexts)):
            self.texts.close()


def _build_index(store, name, key, window, counter, *, lowram=False):
    """Index original offsets only. Deduplication hashes live in a temporary SQL table."""
    store.begin_index()
    fingerprint = hashlib.sha256()
    counts = array("I")
    for pos, raw in source_rows(name, store, window, lowram=lowram):
        control.checkpoint()
        for part, text in enumerate(extract_records(name, raw)):
            if not text.strip():
                continue
            encoded = text.encode()
            if store.add_record(key, len(counts), pos, len(raw), part, encoded):
                fingerprint.update(encoded + b"\0")
                counts.append(counter.count(text))
    window.update(records=len(counts), sha256=fingerprint.hexdigest())
    return counts


def download_group(name, seed, counter, notify=None, *, lowram=False):
    """Get one committed source. A new seed never invalidates cached source bytes."""
    label, identity = source_identity(name)
    store = Store(cache_path(label, identity))
    key = f"{name}:{byte_limit(name)}"
    count_key = f"counts:{key}:{counter.identity}"
    used = 0
    download_s, indexing = 0.0, None
    with store.update(name, notify):
        control.checkpoint()
        saved = store.get(key)
        if saved is None:
            if notify:
                notify(f"Downloading data · {name}   up to {byte_limit(name) / 1e6:.2f} MB")
            store.create_tables()
            started = time.perf_counter()
            window, used = fetch_window(name, seed, store, notify=notify, lowram=lowram)
            download_s = time.perf_counter() - started
            if used > byte_limit(name) or window["bytes"] > byte_limit(name):
                raise ValueError(f"Exceeded the {name} source byte limit")
            if notify:
                notify(f"  Download done · {name}   {used / 1e6:.2f} MB in {download_s:.1f}s")
                notify(f"Indexing source · {name}")
            indexing = time.perf_counter()
            counts = _build_index(store, name, key, window, counter, lowram=lowram)
            if not counts or not sum(counts):
                raise InsufficientData(f"Insufficient Data · {name} has no usable source tokens")
            store.put(key, json.dumps(window))
            store.put(count_key, counts.tobytes())
        else:
            window = json.loads(saved)
            raw_counts = store.get(count_key)
            if raw_counts is None:
                if notify:
                    notify(f"Counting cached data · {name}   new tokenizer")
                indexing = time.perf_counter()
                rows = IndexedTexts(store, name, key, window["records"])
                counts = array("I")
                for text in rows:
                    control.checkpoint()
                    counts.append(counter.count(text))
                store.put(count_key, counts.tobytes())
            else:
                counts = array("I")
                counts.frombytes(raw_counts)
            if len(counts) != window["records"]:
                raise ValueError(f"Incomplete {name} count index in {store.path.name}")

    # Include the database commit in the indexing phase, excluding any wait
    # for another writer before source preparation started.
    index_s = time.perf_counter() - indexing if indexing is not None else 0.0
    if notify and indexing is not None:
        notify(f"  Index ready · {name}   {len(counts):,} records in {index_s:.1f}s")
    texts = IndexedTexts(store, name, key, len(counts))
    if name == "random":
        order = array("I", range(len(counts)))
        random.Random(f"{seed}:sentences").shuffle(order)
        texts.order = order
        counts = array("I", (counts[i] for i in order))
    return Corpus(name, texts, counts, used, window["start"], window["bytes"], window["sha256"],
                  cache_hit=saved is not None, download_s=download_s, index_s=index_s)


def collect_sources(names, counter, seed, *, reuse=None, notify=None, lowram=False):
    """Open small source indexes. Source text is pulled only by the active sampler."""
    sources = {} if reuse is None else reuse
    names = tuple(dict.fromkeys(names))
    missing = [name for name in names if name not in sources]

    def get(name):
        if notify:
            notify(f"Collecting data · {name}")
        control.checkpoint()
        source = download_group(name, seed, counter, notify, **({"lowram": True} if lowram else {}))
        if notify:
            state = "Cache hit" if source.cache_hit else "Source ready"
            notify(f"  {state} · {name:<12}   {source.bytes_read / 1e6:.2f} MB downloaded"
                   f"   {source.tokens:,} source tokens")
        return source

    if missing:
        with ThreadPoolExecutor(max_workers=1 if lowram else min(3, len(missing))) as pool:
            jobs = []
            try:
                for name in missing:
                    jobs.append(control.submit(pool, get, name))
                for job in jobs:
                    source = control.result(job)
                    sources[source.name] = source
            except KeyboardInterrupt:
                control.cancel()
                for job in jobs:
                    job.cancel()
                raise
    return {name: sources[name] for name in names}


def draw_records(sources, rng):
    """Uniform group first, uniform remaining record second, without replacement."""
    # Use separate shuffled index lists. Changing a group's size cannot change
    # the sequence of group choices until it is exhausted.
    active = list(sources)
    orders = {}
    for name, source in sources.items():
        if not source.texts:
            raise InsufficientData(f"Insufficient Data · {name} has no usable records")
        order = array("I", range(len(source.texts)))
        random.Random(f"{rng.getrandbits(64)}:{name}").shuffle(order)
        orders[name] = order
    seen = set()
    while active:
        name = rng.choice(active)
        order = orders[name]
        while order:
            index = order.pop()
            text = sources[name].texts[index]
            sources[name].release_row()
            digest = hashlib.sha256(text.encode()).digest()
            if digest not in seen:
                seen.add(digest)
                yield name, text, sources[name].counts[index]
                break
        if not order:
            active.remove(name)


def mixed_pool(sources, context, seed, counter):
    """One shared Hard pool for every warmup, round and concurrency level."""
    target = capacity(context)
    missing = [name for name in HARD_GROUPS if name not in sources]
    if missing:
        raise InsufficientData(f"Insufficient Data · missing groups {', '.join(missing)}")
    ordered = {name: sources[name] for name in HARD_GROUPS}
    items = TemporaryTexts()
    try:
        return _fill_mixture(ordered, target, seed, counter, items)
    except BaseException:
        items.close()
        raise


def _fill_mixture(ordered, target, seed, counter, items):
    counts = array("I")
    digest = hashlib.sha256()
    draws, contributions = Counter(), Counter()
    origins = []
    total = 0
    distinct = None

    # Exhaust every distinct record before recycling a short mixture in its
    # original draw order. Keep the same group weights and read no more bytes.
    def entries():
        nonlocal distinct
        yield from draw_records(ordered, random.Random(f"{seed}:groups"))
        distinct = len(items)
        while distinct:
            before = total
            for i in range(distinct):
                yield origins[i], items[i], counts[i]
            if total == before:
                return

    for name, text, n in entries():
        if n > target - total:
            text, n = counter.fit_prefix(text, target - total)
        if not n:
            continue
        origins.append(name)
        items.append(text)
        digest.update(text.encode("utf-8") + b"\0")
        counts.append(n)
        draws[name] += 1
        contributions[name] += n
        total += n
        if total == target:
            break
    if total < target:
        raise InsufficientData(f"Insufficient Data · Hard has {total:,} of {target:,} source tokens")
    mix = Corpus("hard", items, counts, digest=digest.hexdigest())
    info = {"target": target, "tokens": total, "sha256": mix.fingerprint(),
            "repeated_records": 0 if distinct is None else len(items) - distinct,
            "draws": {name: draws[name] for name in HARD_GROUPS},
            "source_tokens": {name: contributions[name] for name in HARD_GROUPS}}
    return mix, info
