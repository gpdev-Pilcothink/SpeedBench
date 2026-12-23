import io
import json
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from speedbench import cli, console, corpus, data, png
from speedbench.workloads import Sample, TokenCounter, hard_samples, read_samples


class HardInputs(unittest.TestCase):
    def test_single_source_and_distinct_mixed_requests(self):
        counter = TokenCounter(None)
        sample = Sample("one", "prose", "가나다라마바사" * 1000, "test")
        single, = hard_samples([sample], 1, 63, counter, 123)
        header, body = single[1].split("\n\n", 1)
        self.assertRegex(header, r"^\[[1-9]-[0-9]{6}\]$")
        self.assertIn(body, sample.prompt)
        self.assertFalse(sample.prompt.startswith(body))
        self.assertEqual(single[0].source, "mixed:1")
        self.assertEqual(counter.count(single[1]), 63)
        pool = [Sample(str(i), "hard", word * 11, "test")
                for i, word in enumerate(("한글", "日本語", "English", "français", "हिन्दी"))]
        first = hard_samples(pool, 3, 333, counter, 42)
        self.assertEqual(first, hard_samples(pool, 3, 333, counter, 42))
        self.assertNotEqual(first, hard_samples(pool, 3, 333, counter, 43))
        self.assertEqual(len(set(text for _, text in first)), 3)
        self.assertEqual(len({text.partition("\n\n")[0] for _, text in first}), 3)
        self.assertEqual(len({text.partition("\n\n")[2] for _, text in first}), 3)
        for sample, text in first:
            self.assertEqual(counter.count(text), 333)
            self.assertEqual(sample.workload, "hard")
            self.assertIn("한글", text)
            self.assertIn("English", text)
            self.assertNotIn("\ufffd", text)

    def test_random_opening_and_replay_do_not_depend_on_request_count(self):
        source = " ".join(f"word{i}" for i in range(2000))
        pool = [Sample("long", "prose", source, "test")]
        counter = TokenCounter(None)
        draw = hard_samples(pool, 6, 128, counter, 123)
        self.assertEqual(draw[:3], hard_samples(pool, 3, 128, counter, 123))
        openings = set()
        for _, prompt in draw:
            body = prompt.partition("\n\n")[2]
            self.assertEqual(counter.count(prompt), 128)
            self.assertRegex(body, r"^word\d+ ")
            openings.add(body.split()[0])
        self.assertGreater(len(openings), 1)

    def test_duplicate_source_is_not_rescued_by_a_different_reference_id(self):
        pool = [Sample("one", "prose", "x", "test")]
        for target in (1, 128):
            with self.assertRaisesRegex(ValueError, "distinct Hard input"):
                hard_samples(pool, 2, target, TokenCounter(None), 3)

    def test_tiny_target_includes_source_text_and_no_partial_header(self):
        sample = Sample("tiny", "prose", "one two red sky", "test")
        for target in (1, 2, 3):
            _, text = hard_samples([sample], 1, target, TokenCounter(None), 42)[0]
            self.assertFalse(text.startswith("["))
            self.assertIn(text.split()[0], sample.prompt)
            self.assertEqual(TokenCounter(None).count(text), target)

    def test_large_input_recycles_the_pool(self):
        counter = TokenCounter(None)
        for size in (200_000, 300_000):
            mixed, = hard_samples([Sample("a", "code", "실험 example " * 100, "demo")], 1, size, counter, 2)
            self.assertEqual(counter.count(mixed[1]), size)

    def test_tokenizer_verifies_actual_prefix_length(self):
        try:
            from tokenizers import Tokenizer, models, pre_tokenizers
        except ImportError:
            self.skipTest("Optional tokenizer extra unavailable")
        tokenizer = Tokenizer(models.WordLevel({"?": 0, "text": 1, "안녕": 2}, unk_token="?"))
        tokenizer.pre_tokenizer = pre_tokenizers.Whitespace()
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
            path = Path(tmp) / "tokenizer.json"
            tokenizer.enable_padding(length=8, pad_id=0, pad_token="?")
            tokenizer.enable_truncation(max_length=16)
            tokenizer.save(str(path))
            tokenizer.no_truncation()
            tokenizer.no_padding()
            counter = TokenCounter(path)
            sample = Sample("a", "json", "text 안녕 " * 70, "test")
            for size in (1, 27, 1024):
                mixed, = hard_samples([sample], 1, size, counter, 0)
                self.assertEqual(len(tokenizer.encode(mixed[1]).ids), size)

    def test_licenses_are_checked_in_both_locations(self):
        def example(top, nested):
            return {"license": top, "metadata": {"license": nested}, "messages": [
                {"role": "user", "content": "질문"}, {"role": "assistant", "content": "answer"}]}

        rows = [example("cc-by-4.0", ""), example("", "cc-by-4.0"), example("", "cc-by-sa-4.0"),
                example("cc-by-4.0", "cc-by-sa-4.0"), example("", None)]
        self.assertEqual(list(filter(None, map(data.language_text, rows))), ["질문", "질문"])

    def test_hard_does_not_reopen_an_index_within_one_run(self):
        prepared = {"code": corpus.Corpus("code", ["one"], [1])}
        with patch.object(corpus, "download_group", return_value=corpus.Corpus("ko", ["A", "B"], [1, 1], 34, 9)) as get:
            sources = corpus.collect_sources(["code", "ko", "ko"], TokenCounter(None), 17, reuse=prepared)
            get.assert_called_once()
            self.assertEqual(get.call_args.args[:2], ("ko", 17))
            self.assertIs(sources["code"], prepared["code"])
            self.assertEqual(sources["ko"].texts, ["A", "B"])
            self.assertEqual(corpus.collect_sources(["ko"], TokenCounter(None), 17, reuse=prepared)["ko"],
                             sources["ko"])
            self.assertEqual(get.call_count, 1)
            corpus.collect_sources(["ko"], TokenCounter(None), 17)
            self.assertEqual(get.call_count, 2)

    def test_hard_menu(self):
        with patch("builtins.input", side_effect=["h", "", "256"]), patch("sys.stdout", io.StringIO()):
            self.assertEqual(cli.choose_workload(), "hard")
            self.assertEqual(cli.choose_length("Input", 1024), 1024)
            self.assertEqual(cli.choose_length("Output", 128), 256)


class PngReports(unittest.TestCase):
    def test_multi_level_panels_keep_workloads_aligned_and_separate_averages(self):
        levels = [4, 1, 2, 8, 16]
        groups = [{"workload": w, "concurrency": c,
                   "stats": {"concurrent_prefill_tps": {"count": 2, "mean": c * 100 + n}}}
                  for n, w in enumerate(("prose", "code")) for c in levels]
        panels = png._level_panels(groups, levels)
        self.assertEqual([len(panel) for panel in panels], [2, 3])
        self.assertEqual([c for panel in panels for c, _ in panel], levels)
        for panel in panels:
            for c, series in panel:
                self.assertEqual([g["workload"] for g in series], ["prose", "code"])
                self.assertEqual(png.metric_average(series, "concurrent_prefill_tps"), (c * 100 + .5, 4))

    def test_bundled_noto_families_and_license_files(self):
        for cjk, family in ((False, "Noto Sans"), (True, "Noto Sans KR")):
            face = png._font(32, 650, cjk)
            self.assertEqual(face.getname()[0], family)
            path = Path(face.path)
            self.assertEqual(path.parent, Path(png.__file__).parent / "fonts")
            license_text = path.with_name(path.stem + "-OFL.txt").read_text(encoding="utf-8")
            self.assertIn("Copyright", license_text)
            self.assertIn("SIL OPEN FONT LICENSE Version 1.1", license_text)

    def test_weighted_averages_exclude_missing_counts_per_metric(self):
        groups = [{"stats": {"decode_tps": {"count": 3, "mean": 40},
                             "prefill_estimate_tps": {"count": 0, "mean": None}}},
                  {"stats": {"decode_tps": {"count": 1, "mean": 80},
                             "prefill_estimate_tps": {"count": 2, "mean": 1000}}},
                  {"stats": {"decode_tps": {"count": 0, "mean": None}}}]
        self.assertEqual(png.metric_average(groups, "decode_tps"), (50, 4))
        self.assertEqual(png.metric_average(groups, "prefill_estimate_tps"), (1000, 2))
        self.assertEqual(png.metric_average(groups, "missing"), (None, 0))

    def test_shareable_name_omits_urls_and_local_paths(self):
        for name in ("https://example.org/server", "localhost:8080", "user@example.org", "[::1]"):
            self.assertEqual(png._model({"model": name}), "Model")
        self.assertEqual(png._model({"model": "/private/location/model-name"}), "model-name")
        self.assertEqual(png._model({"model": "org/한글모델"}), "org/한글모델")

    def test_p_exports_only_selected_saved_run(self):
        paths = [Path("first"), Path("second")]
        runs = [{"groups": [{"stats": {}}]} for _ in paths]
        with patch.object(console, "terminal", return_value=nullcontext(False)), \
                patch.object(console, "load_run", side_effect=runs), patch.object(console.Screen, "render", return_value="UI"), \
                patch.object(console, "read_key", side_effect=["right", "p", "q"]), \
                patch.object(png, "export_png", return_value=Path("second/summary.png")) as export, \
                patch("sys.stdout", io.StringIO()):
            self.assertFalse(console.browse(paths))
        export.assert_called_once_with(runs[1], paths[1])
