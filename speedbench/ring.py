"""Run-local circular source selection for Standard and Hard prompts."""
from __future__ import annotations

import hashlib
import json
import random
import re
from array import array
from bisect import bisect_right
from dataclasses import dataclass
from functools import partial
from itertools import accumulate, islice
from typing import Callable

from .corpus import MAX_PACK, InsufficientData, TemporaryTexts, capacity
from .workloads import HEADINGS, Sample, _reference_id, standard_prompt


PREFIX_CHARS = 128


@dataclass(frozen=True)
class PromptPlan:
    """Keep a compact recipe and verified metadata instead of a full string per round."""

    render: Callable[[], str]
    characters: int
    sha256: str
    local_tokens: int | None = None
    source_fit: str | None = None
    fragment_chars: int = 0
    schema_reader: Callable[[], dict] | None = None

    @classmethod
    def from_text(cls, text, render, local_tokens=None, *, source_fit=None, fragment_chars=0, schema_reader=None):
        return cls(render, len(text), hashlib.sha256(text.encode()).hexdigest(), local_tokens,
                   source_fit, fragment_chars, schema_reader)


def circular_slice(items, start, length):
    """Take at most one lap, keeping the source records intact."""
    if not 0 <= length <= len(items) or not 0 <= start < len(items):
        raise ValueError("A circular sample cannot exceed its source pool.")
    end = start + length
    return items[start:end] + items[:max(0, end - len(items))]


class StandardRing:
    def __init__(self, pack, workload, seed, *, context=None, prefixes=None, labels=None):
        self.name = workload
        self.source = pack.name + ":" + pack.fingerprint()
        self.pack = pack
        self.texts, counts = pack.texts, pack.counts
        self.window = {}  # source row -> record number, never a copy of the text
        self.max_window_tokens = 0
        self.goal = capacity(context) if context else pack.tokens
        if not self.texts or not pack.tokens:
            raise InsufficientData(f"Insufficient Data · {workload} has no usable source tokens")
        self.scratch = TemporaryTexts()
        self.repeated_records = 0
        self.extra_laps = 0
        self.pool_rng = random.Random(f"{seed}:{workload}:pool")
        self.pool = []
        self.draws = 0
        self.counts = counts
        self.starts = set()
        self.unsuitable = set()
        self.prefixes = set() if prefixes is None else prefixes
        self.labels = set() if labels is None else labels
        self.ratio = 1.0
        self.dummy_cost = None

    def close(self):
        self.window.clear()
        self.scratch.close()
        self.pack.close()

    def _text(self, index):
        if index in self.window:
            return self.scratch[self.window[index]]
        # A prior draw or the boundary record is always recoverable from
        # the shared source. Do not pin its decoded row between rounds.
        try:
            return self.texts[index]
        finally:
            self.pack.release_row()

    def _schema(self, index):
        return json.loads(self._text(index))

    def _restore(self, indices, label, heading, tail, chars):
        records = [self._text(i) for i in indices]
        fragment = self._text(tail)[:chars] if tail is not None else None
        return self._render(records, label, heading, fragment)

    def _window(self):
        """Build a record-aligned view, wrapping at the end of the downloaded source."""
        start = self.pool_rng.randrange(len(self.texts))
        total = 0
        indices = []
        while total < self.goal:
            i = (start + len(indices)) % len(self.texts)
            if total + self.counts[i] > MAX_PACK:
                if not indices:
                    indices.append(i)  # The active first record can itself require clipping.
                break
            indices.append(i)
            total += self.counts[i]
        if not indices:
            raise InsufficientData(f"Insufficient Data · source record exceeds the pool limit for {self.name}")
        self.window.clear()
        self.scratch.clear()
        stored = 0
        for i in indices:
            if i not in self.window and stored + self.counts[i] <= self.goal:
                self.window[i] = len(self.scratch)
                self.scratch.append(self.texts[i])
                stored += self.counts[i]
        self.max_window_tokens = max(self.max_window_tokens, stored)
        self.pack.release_row()
        self.draws += 1
        self.pool = indices
        self.repeated_records = max(self.repeated_records, len(indices) - len(self.texts))
        self.offsets = array("Q", accumulate((self.counts[i] + 1 for _ in range(2) for i in indices), initial=0))

    def _source_indices(self, start, n):
        laps, remainder = divmod(n, len(self.pool))
        tail = circular_slice(self.pool, start, remainder)
        if not laps:
            return tail
        return circular_slice(self.pool, start, len(self.pool)) * laps + tail

    def _length(self, start, budget):
        """Find an initial end in the cumulative reference-token index."""
        # A server tokenizer can count fewer tokens than our reference. Walk
        # additional laps of the same bounded view, without another download.
        laps, remainder = divmod(max(0, budget), self.offsets[len(self.pool)])
        off = self.offsets[start] + remainder
        end = bisect_right(self.offsets, off, start, start + len(self.pool) + 1) - 1
        return max(1, int(laps) * len(self.pool) + end - start)

    def _reference_length(self, start, n):
        laps, remainder = divmod(n, len(self.pool))
        return laps * self.offsets[len(self.pool)] + self.offsets[start + remainder] - self.offsets[start]

    def _render(self, records, label, heading=0, fragment=None):
        # A clipped first record is the actual task material. A clipped next
        # record is outside the source block and must never become the target.
        if not records:
            return standard_prompt(self.name, label, fragment, extra=HEADINGS[heading])
        focus = ""
        if self.name == "json":
            source = "[\n" + ",\n".join(records) + "\n]"
        elif self.name in ("math", "reasoning", "code"):
            source, focus = "\n\n".join(records[:-1]), records[-1]
        else:
            source = ("\n" if self.name == "literature" else "\n\n").join(records)
        return standard_prompt(self.name, label, source, focus=focus, extra=HEADINGS[heading], dummy=fragment)

    def _bridge(self, records, label, fragment, gap, target, count):
        """A small heading variation can bridge a gap between attainable token counts."""
        if 0 < gap < len(HEADINGS):
            prompt = self._render(records, label, gap, fragment)
            if count(prompt) == target:
                return prompt, records, gap, fragment
        return None

    def _cut(self, records, following, label, target, count, base, expected):
        """Locate a character boundary, checking the fully wrapped message each time."""
        low, high = 0, len(following)
        lower_size, upper_size = base, max(base + 1, expected)
        previous, previous_size = 0, base
        guess = round(high * (target - base) / (upper_size - base))
        tried_heading = set()
        for _ in range(9):
            if high - low <= 1:
                break
            pos = min(high - 1, max(low + 1, guess))
            piece = following[:pos]
            if not piece.strip():
                low = pos
                guess = (low + high) // 2
                continue
            prompt = self._render(records, label, fragment=piece)
            actual = count(prompt)
            gap = target - actual
            if gap == 0:
                return prompt, records, 0, piece
            if gap > 0:
                low, lower_size = pos, actual
                if gap <= 3 or high - low == 1:
                    adjusted = self._bridge(records, label, piece, gap, target, count)
                    if adjusted:
                        return adjusted
                    tried_heading.add(pos)
            else:
                high, upper_size = pos, actual

            # Use the last measured slope instead of assuming that every
            # character has the same cost as the full next record. A run of
            # whitespace or a long word can produce a flat token-count plateau.
            if (actual - previous_size) * (pos - previous) > 0:
                step = (pos - previous) / (actual - previous_size)
                guess = pos + round(gap * step)
            else:
                guess = pos + (1 if gap > 0 else -1) * max(4, 2 * abs(pos - previous))
            if high == len(following) and gap > 0 and guess >= high:
                # The upper size is still an estimate. Test the longest
                # possible prefix once before advancing to the next record.
                guess = high - 1
            elif not low < guess < high:
                fraction = (target - lower_size) / max(1, upper_size - lower_size)
                guess = low + round((high - low) * fraction)
                if not low < guess < high:
                    guess = (low + high) // 2
            previous, previous_size = pos, actual
        if low and low not in tried_heading and following[:low].strip():
            return self._bridge(records, label, following[:low], target - lower_size, target, count)
        return None

    def _fit(self, start, label, target, count):
        """Use consecutive complete records plus at most one clipped source item."""
        n = self._length(start, (target - 80) / self.ratio)
        lower, upper = 0, None
        full_sizes = {}
        cut_attempts = set()
        for _ in range(12):
            self._fit_extra_laps = (n - 1) // len(self.pool)
            records = [self._text(i) for i in self._source_indices(start, n)]
            if n == 1 and self.counts[self.pool[start]] > 2 * target:
                # Avoid probing very large records intact on a chat-only server.
                size = self.counts[self.pool[start]] * self.ratio
                clipped = self._cut([], records[0], label, target, count, min(80, target // 2), size + 80)
                if clipped or self.counts[self.pool[start]] > MAX_PACK:
                    return clipped
            if n not in full_sizes:
                prompt = self._render(records, label)
                full_sizes[n] = count(prompt)
                if full_sizes[n] == target:
                    return prompt, records, 0, None
            actual = full_sizes[n]
            gap = target - actual

            ref = self._reference_length(start, n)
            if actual > 80:
                self.ratio = max(.3, min(3, (actual - 80) / ref))
            if gap < 0 and n == 1:
                # This input is one long passage. Preserve its opening as
                # active content, and keep delimiters and the instruction intact.
                return self._cut([], records[0], label, target, count, min(80, target // 2), actual)

            guess = self._length(start, ref + gap / self.ratio)
            if gap < 0:
                upper = n
                n = min(n - 1, max(lower + 1, guess))
                continue

            # Jump across short records using the cumulative index. Once we
            # have both bounds we can reuse a whole count when narrowing the interval.
            if guess > n and (upper is None or n + 1 < upper):
                lower = n
                n = guess if upper is None else min(guess, upper - 1)
                continue

            if n in cut_attempts:
                return None
            cut_attempts.add(n)
            # Measure the empty wrapper once as a starting estimate. At a tight
            # boundary, check it again. Always verify the final message itself.
            if self.dummy_cost is None or gap <= self.dummy_cost + 4:
                base = count(self._render(records, label, fragment=""))
                self.dummy_cost = max(0, base - actual)
            else:
                base = actual + self.dummy_cost
            if base >= target:
                adjusted = self._bridge(records, label, None, gap, target, count)
                if adjusted:
                    return adjusted
                if n == 1:
                    return None
                upper = n
                n -= 1
                continue
            following = self.pool[(start + n) % len(self.pool)]
            size = self.counts[following] * self.ratio
            fitted = self._cut(records, self._text(following), label, target, count, base, base + size)
            if fitted:
                return fitted
            if upper is not None and n + 1 >= upper:
                return None
            lower = n
            n += 1
        return None

    def prepare(self, requested, load_count, target, seed, count, progress=None, *, compact=False):
        prepared = []
        self.ratio = 1.0
        self.dummy_cost = None
        for index in range(requested + load_count):
            if progress:
                progress("Sizing", index, requested + load_count)
            rng = random.Random(f"{seed}:{self.name}:{index}") if index < requested else random.Random()
            for attempt in range(128):
                if not self.pool or attempt and attempt % min(12, len(self.pool)) == 0:
                    self._window()
                start = rng.randrange(len(self.pool))
                position = self.pool[start]
                label = _reference_id(rng)
                if position in self.starts or position in self.unsuitable or label in self.labels:
                    continue
                prefix = hashlib.sha256(" ".join(self._text(position).split())[:PREFIX_CHARS].encode()).digest()
                if prefix in self.prefixes:
                    continue
                found = self._fit(start, label, target, count)
                if not found:
                    self.unsuitable.add(position)
                    continue
                prompt, records, heading, fragment = found
                last = records[-1] if records else fragment
                # Also check the actual beginning, excluding the ID, heading and structural markers.
                body = prompt.partition("<source_data>\n")[2]
                actual = re.sub(r"\s+", " ", body[:512].removeprefix("<target_data>\n")).strip()[:PREFIX_CHARS]
                prefix = hashlib.sha256(actual.encode()).digest()
                if prefix in self.prefixes:
                    continue
                self.extra_laps = max(self.extra_laps, self._fit_extra_laps)
                self.starts.add(position)
                self.prefixes.add(prefix)
                self.labels.add(label)
                has_schema = self.name == "json" and bool(records)
                schema = json.loads(last) if has_schema and not compact else None
                sample = Sample(f"{self.name}-{position}", self.name, "" if compact else last, self.source,
                                schema=schema)
                if compact:
                    # A redraw may replace the window before this prompt is sent.
                    # Keep only original record IDs and the verified cut point.
                    ids = array("I", self._source_indices(start, len(records)))
                    tail = self.pool[(start + len(ids)) % len(self.pool)] if fragment is not None else None
                    render = partial(self._restore, ids, label, heading, tail, len(fragment or ""))
                    reader = partial(self._schema, ids[-1]) if has_schema else None
                    kind = "truncated_first" if not records else "dummy" if fragment is not None else "whole"
                    prompt = PromptPlan.from_text(prompt, render, source_fit=kind,
                                                  fragment_chars=len(fragment or ""), schema_reader=reader)
                prepared.append((sample, prompt))
                break
            else:
                raise InsufficientData(f"Insufficient Data · cannot fit a distinct {self.name} input in {target:,} tokens")
        self.pack.release_row()
        return prepared


class HardRing:
    """Address a shared temporary mixture with small cumulative record indexes."""

    _starts = re.compile(r"(?<!\S)\S|[\u3040-\u30ff\u3400-\u9fff]")

    def __init__(self, pool, counter):
        self.counter = counter
        self.pool = pool
        self.positions = array("Q", [0])
        self.chars = array("Q", [0])
        try:
            for record in pool.texts:
                starts = sum(1 for _ in self._starts.finditer(record))
                self.positions.append(self.positions[-1] + starts)
                self.chars.append(self.chars[-1] + len(record) + 2)
            self.source = "mixed:" + pool.fingerprint()
        except BaseException:
            self.close()
            raise
        self.used = set()
        self.prefixes = set()
        self.labels = set()

    def close(self):
        self.pool.close()
        self.positions = array("Q")
        self.chars = array("Q")

    def _start(self, rng):
        # Sampling a rank preserves the distribution and random sequence of
        # choosing from all word and CJK starts in the joined text.
        rank = rng.randrange(self.positions[-1])
        row = bisect_right(self.positions, rank) - 1
        starts = self._starts.finditer(self.pool.texts[row])
        offset = next(islice(starts, rank - self.positions[row], None)).start()
        return self.chars[row] + offset

    def _parts(self, start):
        row = bisect_right(self.chars, start) - 1
        offset = start - self.chars[row]
        texts = self.pool.texts
        yield texts[row][offset:]
        for index in range(row + 1, len(texts)):
            yield "\n\n"
            yield texts[index]
        if start:
            yield "\n\n"
            for index in range(row):
                yield texts[index]
                yield "\n\n"
            yield texts[row][:offset]

    def _render(self, start, header, size):
        remaining = size - len(header)
        parts = [header]
        for piece in self._parts(start):
            parts.append(piece[:remaining])
            remaining -= len(parts[-1])
            if not remaining:
                break
        return "".join(parts)

    def _fit(self, start, header, target):
        # Only build the current tokenizer's input. The byte estimator cannot
        # consume more than four bytes per token. A custom tokenizer may need
        # more source, so extend its buffer only when the prefix is too short.
        estimate = self.counter.tokenizer is None
        limit = target * 4 if estimate else target * 4 + 256
        data = bytearray(header.encode())
        for piece in self._parts(start):
            data.extend(piece.encode())
            if len(data) >= limit:
                if estimate:
                    return self.counter.fit_prefix(data[:limit].decode("utf-8", "ignore"), target)
                text = data.decode()
                if self.counter.count(text) > target:
                    return self.counter.fit_prefix(text, target)
                limit = max(limit * 2, len(data) + 256)
        text = data.decode()
        if start:
            text = text.rstrip()
        return self.counter.fit_prefix(text, target)

    def prepare(self, requested, load_count, target, seed, progress=None, *, compact=False):
        if not self.positions or not self.positions[-1]:
            raise InsufficientData("Insufficient Data · empty Hard pool")
        results = []
        for index in range(requested + load_count):
            if progress:
                progress("Sampling", index, requested + load_count)
            rng = random.Random(f"{seed}:hard:{index}") if index < requested else random.Random()
            for _ in range(128):
                start = self._start(rng)
                label = _reference_id(rng)
                if start in self.used or label in self.labels:
                    continue
                header = label + "\n\n"
                if self.counter.count(header) >= target:
                    header = ""
                text, n = self._fit(start, header, target)
                payload = text[len(header):].strip()
                prefix = " ".join(payload[:512].split())[:PREFIX_CHARS]
                if n != target or not payload or prefix in self.prefixes:
                    continue
                self.used.add(start)
                self.labels.add(label)
                self.prefixes.add(prefix)
                sample = Sample(f"hard-{start}", "hard", "" if compact else text, self.source)
                if compact:
                    render = partial(self._render, start, header, len(text))
                    text = PromptPlan.from_text(text, render, target)
                results.append((sample, text))
                break
            else:
                raise InsufficientData(f"Insufficient Data · cannot assemble a distinct Hard input of {target:,} tokens")
        return results
