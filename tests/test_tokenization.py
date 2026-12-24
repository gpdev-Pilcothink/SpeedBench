"""Check offline selection, boundaries and token estimates without an inference server."""
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tokenizers import Tokenizer, models, pre_tokenizers

from speedbench import api, benchmark, tokenization as tokens
from speedbench.workloads import TokenCounter


class OutputTokenizers(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(root.cleanup)
        self.tmp = Path(root.name)
        env = patch.dict(os.environ, SPEEDBENCH_CACHE_DIR=root.name, HF_HUB_CACHE=str(self.tmp / "hub"),
                         HF_HUB_OFFLINE="0")
        env.start()
        self.addCleanup(env.stop)
        tokenizer = Tokenizer(models.WordLevel({"?": 0, "test": 1}, unk_token="?"))
        tokenizer.pre_tokenizer = pre_tokenizers.Whitespace()
        self.data = tokenizer.to_str().encode()

    def test_explicit_matching_model_and_offline_fallback(self):
        path = self.tmp / "tokenizers" / "org" / "model" / "tokenizer.json"
        path.parent.mkdir(parents=True)
        path.write_bytes(self.data)
        with patch.object(tokens, "_download", side_effect=AssertionError("network")):
            self.assertEqual(tokens.select_counter(path, "org/model").selection, "explicit")
            self.assertEqual(tokens.select_counter(path.parent, "org/model").selection, "explicit")
            counter = tokens.select_counter(None, "org/model")
            self.assertEqual(counter.selection, "model-cache")
            self.assertEqual(counter.identity, "tokenizer-json:" + hashlib.sha256(self.data).hexdigest())
            self.assertEqual(tokens.select_counter(None, "other").selection, "o200k_base (fallback)")
            with self.assertRaises(ValueError):
                tokens.select_counter(self.tmp / "missing.json", "org/model")

    def test_cached_hub_revision_and_guarded_download(self):
        repo = self.tmp / "hub" / "models--org--model"
        rev = "1" * 40
        snapshot = repo / "snapshots" / rev
        snapshot.mkdir(parents=True)
        (snapshot / "tokenizer.json").write_bytes(self.data)
        (repo / "refs").mkdir()
        (repo / "refs" / "main").write_text(rev)
        with patch.object(tokens, "_download", return_value=self.data) as get:
            self.assertEqual(tokens.select_counter(None, "org/model", download=True).selection, "model-cache")
            for name in ("../x", "a/b/c", r"C:\local", "https://example.org", "a:80", "/bad", "CON"):
                self.assertIsNone(tokens.select_counter(None, name, download=True).tokenizer)
            with patch.dict(os.environ, HF_HUB_OFFLINE="1"):
                self.assertIsNone(tokens.select_counter(None, "org/missing", download=True).tokenizer)
            for name in ("Muse-Example-30B", "bare-model"):
                self.assertIsNone(tokens.select_counter(None, name).tokenizer)
            self.assertIsNone(tokens.select_counter(None, "org/missing", download=False).tokenizer)
            get.assert_not_called()
            for _ in range(2):
                counter = tokens.select_counter(None, "org/missing")
                self.assertEqual(counter.count("test test"), 2)
            get.assert_called_once_with("org/missing")

    def test_invalid_download_is_not_persisted(self):
        with patch.object(tokens, "_download", return_value=b"invalid") as get:
            self.assertIsNone(tokens.select_counter(None, "org/test").tokenizer)
            get.assert_called_once_with("org/test")
        self.assertFalse(list(self.tmp.rglob("tokenizer.json")))
        self.assertFalse(list(self.tmp.rglob("*.part")))

    def test_missed_download_falls_back_without_persisting_credentials(self):
        from http.client import IncompleteRead
        for error in (OSError("unreachable"), IncompleteRead(b"bad")):
            log = []
            with patch.dict(os.environ, SPEEDBENCH_API_KEY="secret-sentinel"), \
                    patch.object(tokens, "urlopen", side_effect=error) as get:
                counter = tokens.select_counter(None, "org/model", notify=log.append)
            req = get.call_args.args[0]
            self.assertEqual(req.full_url, "https://huggingface.co/org/model/resolve/main/tokenizer.json")
            self.assertIsNone(req.get_header("Authorization"))
            self.assertIsNone(counter.tokenizer)
            self.assertIn("o200k_base", log[-1])
            self.assertNotIn("secret-sentinel", repr(log))

    def test_offline_reference_encoding_and_first_read_ratio(self):
        tokens.reference_encoding.cache_clear()
        with patch("socket.create_connection", side_effect=AssertionError("unexpected network")):
            self.assertEqual(tokens.reference_count("안녕하세요"), 2)
            self.assertEqual(tokens.reference_count("안녕하세요. 오늘 날씨는 어때요?"), 11)
            self.assertEqual(tokens.reference_count("Hello world"), 2)
            self.assertGreater(tokens.reference_count("<|endoftext|>"), 0)
        result = api.Completion(first_chunk="안녕하세요", text="안녕하세요. 오늘 날씨는 어때요?",
                                output_events=[{"received_s": 1., "tokens": None},
                                               {"received_s": 2., "tokens": None}])
        count, source = benchmark.decode_tokens(result, 22, "server_usage", TokenCounter(None))
        self.assertEqual(count, 18)
        self.assertIn("o200k", source)
        self.assertEqual(benchmark.decode_tokens(result, None, None, TokenCounter(None)),
                         (9, "o200k_base:reference_only"))
        # A first-batch estimate under one token must not generate a speed.
        self.assertEqual(benchmark.decode_tokens(result, 3, "server_usage", TokenCounter(None)), (None, None))
        self.assertTrue(all(e["tokens"] is None for e in result.output_events))

    def test_server_count_takes_priority_and_never_invokes_reference(self):
        result = api.Completion(first_chunk="start", text="start and finish",
                                output_events=[{"received_s": 1., "tokens": 5},
                                               {"received_s": 2., "tokens": 7}])
        with patch.object(benchmark, "reference_count", side_effect=AssertionError("reference")):
            self.assertEqual(benchmark.decode_tokens(result, 12, "server_usage", TokenCounter(None)),
                             (7, "stream_token_counts"))
            result.output_events[1]["tokens"] = None
            result.first_usage_tokens = 5
            self.assertEqual(benchmark.decode_tokens(result, 12, "server_usage", TokenCounter(None))[0], 7)
