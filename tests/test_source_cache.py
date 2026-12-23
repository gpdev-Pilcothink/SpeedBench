import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from speedbench import cache, cli, corpus, data
from speedbench.ring import HardRing, PromptPlan, StandardRing
from speedbench.workloads import TokenCounter


class PublicSourceCache(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, SPEEDBENCH_CACHE_DIR=tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.counter = TokenCounter(None)

    def source(self, name, seed):
        source = corpus.download_group(name, seed, self.counter)
        self.addCleanup(source.close)
        return source

    def test_only_the_window_is_decoded_and_seed_does_not_redownload(self):
        raw = b"".join(json.dumps({"question": f"{j} text with many words inside the question?"}).encode()
                       + b"\n" for j in range(4000))
        spec = ("sample", "rev", "file", len(raw))
        def read(url, offset, n, length, **kwargs):
            yield raw[offset:offset + n]
        with patch.dict(data.FILES, math=spec), patch.object(data, "_source_blocks", side_effect=read) as fetch:
            messages = []
            with patch.object(corpus.time, "perf_counter", side_effect=[10, 14.5, 15, 17.25]):
                first = corpus.download_group("math", 12, self.counter, messages.append)
            self.assertEqual(first.inventory()["download_s"], 4.5)
            self.assertEqual(first.inventory()["index_s"], 2.25)
            self.assertTrue(any("Download done" in line and "4.5s" in line for line in messages))
            self.assertTrue(any("Index ready" in line for line in messages))
            self.assertEqual(first.bytes_read, len(raw))
            first_start = first.start
            first.close()
            fetch.reset_mock()
            with patch.object(corpus, "extract_records", wraps=data.extract_records) as decode:
                warm = self.source("math", 34)
                self.assertEqual(decode.call_count, 0)
                ring = StandardRing(warm, "math", 34, context=1152)
                ring._window()
                self.assertLessEqual(decode.call_count, len(ring.pool))
                self.assertLess(len(ring.window), len(warm.texts) // 10)
                amount = sum(warm.counts[i] for i in ring.pool)
                self.assertGreaterEqual(amount, corpus.capacity(1152))
                self.assertLess(amount - corpus.capacity(1152), max(warm.counts))
                self.assertEqual(warm.start, first_start)
                self.assertEqual(warm.fingerprint(), first.fingerprint())
                self.assertTrue(warm.cache_hit)
                self.assertEqual(warm.bytes_read, 0)
                self.assertEqual((warm.download_s, warm.index_s), (0, 0))
                self.assertEqual(warm.inventory()["bytes"], len(raw))
                ring.close()
                self.assertFalse(ring.window)
                self.assertIsNone(warm.texts.store.db)
            fetch.assert_not_called()
            with patch.dict(data.FILES, math=("sample", "rev2", "file", len(raw))):
                self.assertFalse(self.source("math", 34).cache_hit)
            self.assertGreater(fetch.call_count, 0)

    def test_no_repeat_for_overlapping_nvdocs_windows_or_tokenizer_switch(self):
        raw = b"".join(f'    "text": "Here is a sentence with enough words to pass the filter {j}. Next.",\n'.encode()
                       for j in range(2300))
        spec = ("shared", "revision", "docs", len(raw))
        requested = []
        def read(url, offset, size, length, **kwargs):
            requested.extend(range(offset, offset + size))
            yield raw[offset:offset + size]
        groups = ["prose", "random", "pattern"]
        with patch.object(data, "DOCS", spec), patch.dict(data.FILES, {k: spec for k in groups}), \
                patch.object(data, "byte_limit", return_value=len(raw) * 3 // 4), \
                patch.object(data, "_source_blocks", side_effect=read):
            for name in groups:
                pack = self.source(name, 17)
                self.assertGreater(len(pack.texts), 5)
                self.assertIn("filter", pack.texts[1])
                pack.close()
            self.assertEqual(len(requested), len(set(requested)))
            length = len(requested)
            a = self.source("random", 1)
            b = self.source("random", 2)
            self.assertNotEqual(a.texts[0], b.texts[0])
            self.assertEqual(a.fingerprint(), b.fingerprint())
            self.assertEqual(len(requested), length)
            a.close()
            b.close()
            self.counter.identity = "new_tokenizer"
            self.counter.count = lambda t: 7
            changed = self.source("prose", 1)
            self.assertEqual(changed.tokens, 7 * len(changed.texts))
            self.assertTrue(changed.cache_hit)
            self.assertEqual(len(requested), length)
            self.assertEqual(len(list(self.root.glob("*.sqlite3"))), 1)

    def test_json_offsets_round_trip_unicode_and_exclude_tools(self):
        strings = [json.dumps({"title": f"테스트 {i} ' \\"}, ensure_ascii=False) for i in range(5)]
        from arro3.core import Array, DataType, Table
        from arro3.io import write_parquet
        columns = {"schema_type": ["json"] * 10 + ["xml", "json"],
                   "schema_str": strings + strings + ["{}", '{"other":true}'],
                   "agent_ref": [""] * 11 + ["tool"]}
        output = io.BytesIO()
        write_parquet(Table.from_pydict({k: Array(v, type=DataType.string()) for k, v in columns.items()}), output)
        payload = output.getvalue()
        with patch.object(data, "JSON_ROWS", 12), patch.object(data, "JSON_BYTES", len(payload)), \
                patch.object(data, "JSON_SHA256", hashlib.sha256(payload).hexdigest()), \
                patch.object(data, "_source_blocks", return_value=[payload]) as fetch:
            # Keep just one eligible instance for each distinct source string.
            pack = self.source("json", 3)
            self.assertEqual(len(pack.texts), 5)
            self.assertEqual({pack.texts[i] for i in range(5)}, set(strings))
            self.assertEqual(self.source("json", 4).tokens, pack.tokens)
            fetch.assert_called_once()

    def test_stopped_first_download_rolls_back_and_can_retry(self):
        raw = b'{"question":"one"}\n{"question":"two"}\n{"question":"three"}\n'
        spec = ("x", "1", "file", len(raw))
        def read(url, offset, size, length, **kwargs):
            yield raw[offset:offset + size]
        def stop(*args, **kwargs):
            yield b"123456789"
            raise KeyboardInterrupt
        with patch.dict(data.FILES, math=spec):
            with patch.object(data, "_source_blocks", side_effect=stop):
                with self.assertRaises(KeyboardInterrupt):
                    self.source("math", 1)
            with patch.object(data, "_source_blocks", side_effect=read):
                pack = self.source("math", 1)
            self.assertEqual(pack.bytes_read, len(raw))
            self.assertFalse(pack.cache_hit)
            self.assertTrue(set(pack.texts).issubset({"one", "two", "three"}))
            self.assertGreaterEqual(len(pack.texts), 2)

    def test_two_processes_fetch_once_and_recover_from_writer_exit(self):
        # No external service. A slow first writer exposes the cross-process race.
        child = r"""
import json, os, sys, time
from pathlib import Path
from speedbench import corpus, data
from speedbench.cache import Store, cache_root, cache_path
from speedbench.workloads import TokenCounter
from speedbench.ring import StandardRing
mode = sys.argv[1]
raw = (''.join('line %05d has a different ending to test in a passage.\n' % i for i in range(5000))).encode()
data.LITERATURE_BYTES = len(raw)
data.PLAYS_URL = 'fixture'
def read(url, offset, size, length, **kwargs):
    with (cache_root() / 'calls').open('ab') as f:
        f.write(b'x')
    time.sleep(.65)
    yield raw[offset:offset+size]
data._source_blocks = read
if mode == 'crash':
    label, descriptor = data.source_identity('literature')
    with Store(cache_path(label, descriptor)).update('literature') as db:
        db.create_tables()
        db.save_bytes(0, b'incomplete')
        db.put('literature:'+str(len(raw)), 'not finished')
        os._exit(17)
p = corpus.download_group('literature', int(mode), TokenCounter(None))
r = StandardRing(p,'literature',int(mode),context=1152)
r._window()
print(json.dumps([p.fingerprint(),p.cache_hit,r.pool[0],p.bytes_read]))
r.close()
"""
        crashed = subprocess.run([sys.executable, "-B", "-c", child, "crash"], timeout=15)
        self.assertEqual(crashed.returncode, 17)
        jobs = [subprocess.Popen([sys.executable, "-B", "-c", child, seed],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE) for seed in ("133", "917")]
        outputs = []
        try:
            for job in jobs:
                stdout, stderr = job.communicate(timeout=20)
                self.assertEqual(job.returncode, 0, stderr)
                outputs.append(json.loads(stdout))
        finally:
            for job in jobs:
                if job.poll() is None:
                    job.kill()
                    job.communicate()
        self.assertEqual((self.root / "calls").read_bytes(), b"x")
        self.assertEqual(outputs[0][0], outputs[1][0])
        self.assertNotEqual(outputs[0][2], outputs[1][2])
        self.assertEqual(sorted(r[1] for r in outputs), [False, True])
        self.assertEqual(sum(bool(r[3]) for r in outputs), 1)

    def test_raw_blocks_detect_corruption_and_cannot_be_read_past_the_window(self):
        path = self.root / "blocks.sqlite3"
        with cache.Store(path).update("sample") as store:
            store.create_tables()
            store.save_bytes(99, b"abcdef")
            self.assertEqual(store.missing(97, 12), [(97, 2), (105, 4)])
            self.assertEqual(b"".join(store.chunks(100, 4)), b"bcde")
            self.assertEqual(b"".join(store.chunks(103, 1)), b"e")
            with self.assertRaises(ValueError):
                list(store.chunks(103, 4))
            store.db.execute("UPDATE blocks SET body = ?", (b"zyxwvu",))
        with cache.Store(path).update("sample") as store, self.assertRaises(ValueError):
            list(store.chunks(100, 4))

    def test_offline_preparation_includes_fixed_checks_and_has_no_engine_dependency(self):
        def fixture(name, seed, counter, notify):
            texts = [f"This is sample {name} {i} from a verified data source." for i in range(20)]
            return corpus.Corpus(name, texts, list(map(counter.count, texts)), 0, cache_hit=True)

        with patch.object(cli, "Endpoint", side_effect=AssertionError("inference server used")), \
                patch.object(corpus, "download_group", side_effect=fixture) as load, \
                patch.object(cli, "prepare_checks") as checks, \
                patch("sys.stderr", io.StringIO()), patch("sys.stdout", io.StringIO()):
            self.assertEqual(cli.main(["prepare-data", "--hard"]), 0)
            self.assertEqual({c.args[0] for c in load.call_args_list}, set(data.HARD_GROUPS))
            self.assertEqual(load.call_count, len(data.HARD_GROUPS))
            checks.assert_called_once()
            self.assertEqual(cli.main(["prepare-data", "--skip-checks", "--workload", "literature"]), 0)
            checks.assert_called_once()

    def test_large_last_schema_is_loaded_only_when_needed(self):
        texts = [json.dumps({"title": f"schema {i}"}) for i in range(100)]
        pack = corpus.Corpus("json", texts, [800] * len(texts))
        ring = StandardRing(pack, "json", 9, context=1152)
        ring._window()
        self.assertEqual(len(ring.pool), 2)
        self.assertEqual(len(ring.window), 1)
        self.assertTrue(all(isinstance(i, int) for i in ring.window.values()))
        self.assertLessEqual(ring.max_window_tokens, corpus.capacity(1152))
        self.assertEqual(ring._text(ring.pool[-1]), texts[ring.pool[-1]])
        self.assertEqual(len(ring.window), 1)
        ring.close()
        self.assertTrue(ring.scratch.file.closed)

    def test_frozen_history_and_cache_follow_the_executable(self):
        exe = self.root / "portable" / "SpeedBench.exe"
        with patch.dict(os.environ, SPEEDBENCH_CACHE_DIR=""), patch.object(sys, "executable", str(exe)), \
                patch.object(sys, "frozen", True, create=True):
            self.assertEqual(cache.cache_root(), exe.parent / ".speedbench" / "sources")
            self.assertEqual(cli.storage_root(), exe.parent)
            self.assertEqual(cli.history(), [])
            self.assertFalse(exe.parent.exists())

    def test_compact_recipes_reproduce_measured_prompts_through_redraws(self):
        texts = [f"Passage {i} with some words and a complete sentence." for i in range(1600)]
        pack = corpus.Corpus("prose", texts, list(map(self.counter.count, texts)))
        count = lambda prompt: len(prompt.split()) + 13
        original = StandardRing(pack, "prose", 14, context=1152).prepare(20, 0, 1024, 14, count)
        sampler = StandardRing(pack, "prose", 14, context=1152)
        compact = sampler.prepare(20, 0, 1024, 14, count, compact=True)
        sampler._window()
        for (sample, text), (sample2, recipe) in zip(original, compact):
            self.assertIsInstance(recipe, PromptPlan)
            self.assertEqual(sample.id, sample2.id)
            self.assertEqual(text, recipe.render())
            self.assertEqual(len(text), recipe.characters)
            self.assertEqual(hashlib.sha256(text.encode()).hexdigest(), recipe.sha256)

        mixed = corpus.Corpus("hard", texts[:120], pack.counts[:120])
        refs = HardRing(mixed, self.counter).prepare(10, 0, 1024, 18)
        ring = HardRing(mixed, self.counter)
        compact = ring.prepare(10, 0, 1024, 18, compact=True)
        for (_, text), (sample, recipe) in zip(refs, compact):
            self.assertEqual(recipe.render(), text)
            self.assertEqual(recipe.local_tokens, 1024)
            self.assertEqual(sample.prompt, "")
        ring.close()
        self.assertEqual(len(ring.positions), 0)
        self.assertFalse(hasattr(ring, "text"))
