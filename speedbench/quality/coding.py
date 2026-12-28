"""Evaluate submitted Python in isolated Monty workers, never in the host interpreter."""

from __future__ import annotations

import ast
import math
import sys
from pathlib import Path
from threading import Lock

from .. import control
from .grading import same

LIMITS = {"max_feed_duration_secs": 1.0, "max_memory": 16 * 1024 * 1024,
          "max_recursion_depth": 128, "max_suspensions": 0, "max_total_sleep_secs": 0}


class WorkerError(Exception):
    """Interpreter infrastructure failed, so no verdict is available."""


def _discard(*_):
    pass


class CodeRunner:
    def __enter__(self):
        try:
            import pydantic_monty as monty
        except ImportError:
            raise ValueError("Quality requires Python 3.11+ and pydantic-monty 1.7.0 or the packaged EXE.") from None
        if monty.__version__ != "1.7.0":
            raise ValueError("Quality requires pydantic-monty 1.7.0.")
        self.monty = monty
        self._session_lock = Lock()
        binary = None
        if getattr(sys, "frozen", False):
            binary = str(Path(__file__).with_name("monty.exe"))
        try:
            self.pool = monty.Monty(binary_path=binary, max_processes=1, request_timeout=5)
            self.pool.__enter__()
            if self._run("def preflight(x):\n    return x + 1", "preflight", [2]) != 3:
                raise ValueError("Unexpected interpreter result")
        except Exception:
            if hasattr(self, "pool"):
                self.pool.__exit__(None, None, None)
            raise ValueError("Unable to start the isolated Quality coding worker.") from None
        return self

    def __exit__(self, *exc):
        with self._session_lock:
            self.pool.__exit__(*exc)

    def _run(self, source, entry, args):
        # No OS hooks, mounts, external symbols, answer keys or shared candidate state.
        with self._session_lock:
            control.checkpoint()
            with self.pool.checkout(limits=LIMITS, os_policy={"sleep": "zero"}) as session:
                session.feed_run(source + "\nNone", print_callback=_discard)
                return session.feed_run(f"{entry}(*{args!r})", print_callback=_discard)

    def check(self, item, source):
        if len(source) > 32_768:
            return False
        for args, expected in item["cases"]:
            try:
                actual = self._run(source, item["entry"], args)
                if item.get("judge") == "contest":
                    # All selected problems have unique token sequences. No stdout capture
                    # or process execution. One pure function returns the response string.
                    if not isinstance(actual, str) or actual.split() != expected.split():
                        return False
                elif item.get("judge") == "polynomial":
                    # Accept any valid root. The reference polynomial and tolerance
                    # are part of the dataset, not supplied by the candidate.
                    if type(actual) not in (int, float) or not math.isfinite(actual) or abs(actual) > 100:
                        return False
                    if abs(sum(c * actual**i for i, c in enumerate(args[0]))) >= 1e-4:
                        return False
                elif not same(actual, ast.literal_eval(expected)):
                    return False
            except (self.monty.MontyRuntimeError, self.monty.MontySyntaxError,
                    self.monty.MontyConversionError, self.monty.MontyTypingError,
                    RecursionError, OverflowError, UnicodeError):
                return False
            except (self.monty.MontyError, OSError, RuntimeError):
                raise WorkerError("Quality coding worker unavailable.") from None
        return True
