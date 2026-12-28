"""The Quality command runs all ten domains, with a fixed cumulative item order."""

from __future__ import annotations

import argparse
import os
import re
import sys
from concurrent.futures import FIRST_COMPLETED, wait
from datetime import datetime, timezone
from pathlib import Path
from threading import TIMEOUT_MAX
from time import perf_counter
from uuid import uuid4

from .. import control, storage_root
from ..api import Endpoint, EndpointError, api_path, discover_model
from ..console import interactive, terminal_width
from ..png import export_png, require_pillow
from . import DOMAINS, LEVELS, PACK_HASHES, VERSION
from .bank import Bank
from .client import evaluate
from .coding import CodeRunner, WorkerError
from .results import complete, record, scorecard, write


def _pack_version(value):
    label = value.removeprefix("v")
    return 1 if label == "1" else label


def register(commands, positive, temperature_value, timeout_value):
    quality = commands.add_parser("quality", help="run the complete, fixed Quality evaluation",
                                  formatter_class=argparse.ArgumentDefaultsHelpFormatter, allow_abbrev=False)
    quality.add_argument("server", nargs="?", help="server IP, host:port or URL, prompted when omitted")
    quality.add_argument("--url", help="alternative to the positional server")
    quality.add_argument("--model", help="model ID, auto-discovered via GET /v1/models when omitted")
    quality.add_argument("--difficulty", choices=tuple(LEVELS), default="hard",
                         help="hard 100, very-hard 150 or extreme 180, always all domains")
    quality.add_argument("--concurrency", type=positive, default=1, metavar="N",
                         help="maximum simultaneous questions, capped at the number remaining")
    quality.add_argument("--version", type=_pack_version, choices=tuple(PACK_HASHES), default=VERSION, help="question pack version")
    quality.add_argument("--temperature", type=temperature_value, default="server",
                         help="server setting or value from 0 to 2")
    quality.add_argument("--tool-mode", choices=("native", "json"), default="native",
                         help="OpenAI tool calls or JSON instructions for text-only servers")
    quality.add_argument("--max-output-tokens", type=positive, default=8192, help="token cap per model turn")
    quality.add_argument("--timeout", type=timeout_value, default=3600, help="total seconds per question")
    quality.add_argument("--png", action="store_true", help="save summary.png with the results")
    quality.add_argument("--out", type=Path, help="new directory for this evaluation")
    quality.add_argument("--format", choices=("console", "markdown", "json"), default="console",
                         help="print the final aggregate result in this format")


def choose():
    print(f"\n  Quality v{VERSION}   [1] Hard  100     [2] Very Hard  150     [3] Extreme  180")
    while True:
        key = input("Quality difficulty [Enter for Hard, Q to cancel] > ").strip().lower()
        if key == "q":
            return None
        if key in ("", "1", "2", "3"):
            difficulty = tuple(LEVELS)[int(key or 1) - 1]
            break
    while True:
        key = input("Tools [Enter for native, J for JSON, Q to cancel] > ").strip().lower()
        if key == "q":
            return None
        if key in ("", "n", "j"):
            mode = "json" if key == "j" else "native"
            break
    while True:
        value = input("Concurrent questions [1, Q to cancel] > ").strip().lower()
        if value == "q":
            return None
        try:
            width = int(value or 1)
        except ValueError:
            width = 0
        if width > 0:
            return ["quality", "--difficulty", difficulty, "--tool-mode", mode, "--concurrency", str(width)]
        print("Enter one positive whole number.")


def progress(done, total, active, width):
    if width == 1:
        if not active:
            return
        label = f"Evaluating {done + 1} / {total}"
    else:
        label = f"Completed {done}/{total}   Active {active}"
    if sys.stderr.isatty():
        columns = terminal_width()
        span = min(36, columns - len(label) - 6)
        if span >= 4:
            filled = span * done // total
            label += "  [" + "=" * filled + "." * (span - filled) + "]"
        print("\r" + label.ljust(columns), file=sys.stderr, end="", flush=True)
    else:
        print(label, file=sys.stderr, flush=True)


def _category(error):
    text = str(error)
    if re.fullmatch(r"HTTP [0-9]{3}", text):
        return text
    if "timeout" in text.lower() or "deadline" in text.lower():
        return "timeout"
    return "connection" if text.startswith("Connection failed") else "response"


def _question(item, endpoint, api, model, settings, runner):
    """All turns and virtual state of one item stay with a single worker."""
    control.checkpoint()
    try:
        return evaluate(item, endpoint, api, model, settings, runner), None
    except EndpointError as exc:
        return False, _category(exc)
    except WorkerError:
        return False, "worker"


def evaluate_all(bank, endpoint, api, model, runner, result, titles):
    """Keep at most N questions in flight. Only the coordinator consumes the bank and records results."""
    settings = result["settings"]
    total = result["summary"]["planned"]
    width = settings["concurrency"]
    items = bank.items(settings["difficulty"])
    pending = {}

    def collect(job):
        number, title = pending.pop(job)
        passed, error = job.result()
        record(result, passed, error)
        titles[number] = title
        if error in ("HTTP 401", "HTTP 403", "HTTP 404") and not result["summary"]["graded"]:
            raise EndpointError(f"{error}. Check the model, endpoint and access credentials.")

    with control.RequestPool(width) as pool:
        try:
            while len(titles) < total:
                # Remaining includes in-flight items. Never resubmit an item to fill a slot.
                target = min(width, total - len(titles))
                while len(pending) < target:
                    control.checkpoint()
                    item = next(items)
                    title = f'[{item["number"]:03d}] {DOMAINS[item["domain"]]} - {item["title"]}'
                    job = control.submit(pool, _question, item, endpoint, api, model, settings, runner)
                    pending[job] = (item["number"], title)
                    del item
                progress(len(titles), total, len(pending), width)
                ready = set()
                while not ready:
                    control.checkpoint()
                    ready, _ = wait(pending, timeout=.1, return_when=FIRST_COMPLETED)
                for job in ready:
                    collect(job)
            progress(total, total, 0, width)
        except KeyboardInterrupt:
            # Only take jobs already finished before closing the outstanding streams.
            finished = [j for j in pending if j.done() and not j.cancelled() and j.exception() is None]
            control.cancel()
            for job in finished:
                collect(job)
            raise
        except BaseException:
            control.cancel()
            raise


def run(args):
    from ..cli import get_address, print_report
    if args.timeout > TIMEOUT_MAX:
        raise ValueError("Quality timeout exceeds the platform timer limit.")
    if args.max_output_tokens > 2**20:
        raise ValueError("Quality output cap exceeds 1,048,576.")
    if args.model is not None and not args.model.strip():
        raise ValueError("--model cannot be empty")
    if args.out and args.out.exists():
        raise ValueError("Choose a new output directory.")
    if args.png:
        require_pillow()
    address = get_address(args)
    if not address:
        return None
    settings = {name: getattr(args, name) for name in
                ("difficulty", "tool_mode", "max_output_tokens", "temperature", "timeout")}
    settings["concurrency"] = min(args.concurrency, LEVELS[args.difficulty])
    titles = {}
    with (Bank(version=args.version) as bank, CodeRunner() as runner,
          Endpoint(address, args.timeout, os.environ.get("SPEEDBENCH_API_KEY")) as endpoint):
        api = api_path(endpoint.path)
        model = args.model or discover_model(endpoint, api)[0]
        date = datetime.now(timezone.utc)
        output = args.out or storage_root() / "runs" / f"{date.strftime('%Y%m%dT%H%M%SZ')}-q{uuid4().hex[:7]}"
        result = scorecard(settings, model, date, version=args.version)
        start = perf_counter()
        try:
            evaluate_all(bank, endpoint, api, model, runner, result, titles)
        except KeyboardInterrupt:
            control.cancel()
            result["interrupted"] = True
        finally:
            result["elapsed_s"] = round(perf_counter() - start, 3)
            if sys.stderr.isatty():
                print(file=sys.stderr)
    if not titles:
        print("Interrupted. No completed items to save.", file=sys.stderr)
        return None, 130
    write(output, result, [titles[i] for i in sorted(titles)])
    if args.png:
        print(f"PNG  {export_png(result, output)}", file=sys.stderr)
    print(f"Saved  {output}", file=sys.stderr)
    if not interactive() or args.format != "console" or result["interrupted"]:
        print_report([result], args.format)
    status = 130 if result["interrupted"] else int(not complete(result))
    return output / "report.json", status
