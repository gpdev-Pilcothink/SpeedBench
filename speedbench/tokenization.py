"""Local tokenizer selection and the offline o200k_base reference encoding."""
from __future__ import annotations

import base64
from functools import lru_cache
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from urllib.request import Request, urlopen

from . import control
from .cache import cache_root
from .workloads import TokenCounter


ENCODINGS = Path(__file__).parent / "encodings"
O200K_SHA256 = "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"
MAX_TOKENIZER_BYTES = 64 * 1024 * 1024


@lru_cache(maxsize=1)
def reference_encoding():
    """Construct the official encoding locally without network or global cache settings."""
    import tiktoken

    spec = json.loads((ENCODINGS / "o200k_base.json").read_text(encoding="utf-8"))
    path = ENCODINGS / "o200k_base.tiktoken"
    if hashlib.sha256(path.read_bytes()).hexdigest() != O200K_SHA256:
        raise ValueError("The bundled o200k_base encoding is damaged. Reinstall SpeedBench.")
    ranks = {}
    with path.open("rb") as data:
        for line in data:
            token, rank = line.split()
            ranks[base64.b64decode(token, validate=True)] = int(rank)
    return tiktoken.Encoding(mergeable_ranks=ranks, **spec)


def reference_count(text):
    # A string that resembles a special token is still ordinary streamed text.
    return len(reference_encoding().encode_ordinary(text))


def _model_id(model):
    # A discovered model name is untrusted. Never open it as a path or URL.
    parts = model.split("/")
    return (1 <= len(parts) <= 2 and all(
        re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,95}", part)
        and not part.endswith(".") and ".." not in part and "--" not in part
        and not re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", part, re.I)
        for part in parts))


def _hub_cache():
    home = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    hf = Path(os.environ.get("HF_HOME") or home / "huggingface")
    return Path(os.environ.get("HF_HUB_CACHE") or os.environ.get("HUGGINGFACE_HUB_CACHE") or hf / "hub")


def _candidates(model):
    yield cache_root() / "tokenizers" / model / "tokenizer.json"
    repo = _hub_cache() / ("models--" + model.replace("/", "--"))
    ref = repo / "refs" / "main"
    if ref.is_file() and ref.stat().st_size <= 128:
        revision = ref.read_text(encoding="ascii").strip()
        if re.fullmatch(r"[0-9a-f]{40,64}", revision):
            yield repo / "snapshots" / revision / "tokenizer.json"


@control.network_call
def _download(model):
    # No inference credentials, cookies, generated text or community Python code.
    url = f"https://huggingface.co/{model}/resolve/main/tokenizer.json"
    with urlopen(Request(url, headers={"Accept-Encoding": "identity"}), timeout=20) as response:
        data = response.read(MAX_TOKENIZER_BYTES + 1)
    if len(data) > MAX_TOKENIZER_BYTES:
        raise ValueError("Tokenizer download exceeds 64 MiB.")
    return data


def _cache_download(model):
    data = _download(model)
    dest = cache_root() / "tokenizers" / model / "tokenizer.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with NamedTemporaryFile(dir=dest.parent, suffix=".part", delete=False) as f:
            temp = Path(f.name)
            f.write(data)
        counter = TokenCounter(temp)
        temp.replace(dest)
        return counter
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def select_counter(path, model, *, download=True, notify=None):
    """Prefer an explicit local artifact, then a matching cache and optional public file."""
    def chosen(counter, source):
        counter.selection = source
        if notify:
            notify(f"Output tokenizer · {source}")
        return counter

    if path is not None:
        path = Path(path)
        if path.is_dir():
            path = path / "tokenizer.json"
        # A misspelled explicit path must not silently change benchmark conditions.
        return chosen(TokenCounter(path), "explicit")
    if model and _model_id(model):
        try:
            for candidate in _candidates(model):
                if candidate.is_file():
                    try:
                        return chosen(TokenCounter(candidate), "model-cache")
                    except (OSError, ValueError):
                        if notify:
                            notify("Cached tokenizer is unreadable. Skipping this file.")
        except (OSError, UnicodeError):
            pass
        offline = os.environ.get("HF_HUB_OFFLINE", "").strip().upper() in ("1", "YES", "TRUE", "ON")
        if download and "/" in model and not offline:
            if notify:
                notify("Downloading tokenizer.json from Hugging Face using the model ID.")
            try:
                return chosen(_cache_download(model), "model-cache")
            except (OSError, ValueError, HTTPException):
                if notify:
                    notify("Model tokenizer unavailable. Using the offline reference.")
    return chosen(TokenCounter(None), "o200k_base (fallback)")
