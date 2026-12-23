"""Streaming endpoint benchmarks for LLMs."""

import sys
from pathlib import Path


__version__ = "1.0.0"


def storage_root():
    """The portable app keeps cache and history beside its EXE, never in its unpack directory."""
    return Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(".")
