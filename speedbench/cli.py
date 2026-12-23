"""Command line entry point for SpeedBench."""

from __future__ import annotations

import argparse
import hashlib
import math
import os
import sys
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .api import Endpoint, EndpointError, discover_model, route_paths, server_url
from .benchmark import execute_group, metric_snapshot
from .console import browse, console_report, history, interactive, terminal_width
from .data import prepare_pack
from .report import condition, display_name, load_run, markdown, write_run
from .workloads import PACK_PATH, WORKLOADS, TokenCounter, demo_samples, read_samples, select_samples


def nonnegative(value):
    count = int(value)
    if count < 0:
        raise argparse.ArgumentTypeError("must be zero or greater")
    return count


def positive(value):
    count = nonnegative(value)
    if not count:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return count


def timeout_value(value):
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("must be a positive finite number of seconds")
    return seconds


def temperature_value(value):
    temperature = float(value)
    if not 0 <= temperature <= 2:
        raise argparse.ArgumentTypeError("must be between 0 and 2")
    return temperature


def parser():
    cli = argparse.ArgumentParser(prog="speedbench", description="Open saved results in the terminal or run a new LLM benchmark.")
    commands = cli.add_subparsers(dest="command")
    run = commands.add_parser("run", help="benchmark an OpenAI-compatible endpoint",
                              formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    run.add_argument("server", nargs="?", help="server IP (default port 8000), host:port or full URL")
    run.add_argument("--url", help="server IP or URL, prompted when omitted")
    run.add_argument("--model", help="model ID (omit to discover via GET /v1/models)")
    run.add_argument("--label", help="display label, for example vllm-fp16 or sglang-fp8")
    run.add_argument("--workload", choices=(*WORKLOADS, "all"), default="prose", help="workload to measure")
    run.add_argument("--input-tokens", type=positive, default=1024, help="target prompt size for built-in samples")
    run.add_argument("--max-output-tokens", type=positive, default=128, help="output token cap")
    run.add_argument("--requests", type=positive, default=3, help="measured requests per workload")
    run.add_argument("--concurrency", type=positive, default=1, help="maximum in-flight measured requests")
    run.add_argument("--warmup", type=nonnegative, default=1, help="unmeasured requests per workload")
    run.add_argument("--seed", type=int, default=42, help="prompt selection seed")
    run.add_argument("--temperature", type=temperature_value, default=0.0, help="sampling temperature")
    run.add_argument("--timeout", type=timeout_value, default=120.0, help="request timeout in seconds")
    run.add_argument("--engine", choices=("auto", "vllm", "sglang", "llama.cpp"), default="auto",
                     help="server-side metrics adapter")
    run.add_argument("--cache-mode", choices=("auto", "server"), default="auto",
                     help="isolate prompt caches on recognized engines or keep server behavior")
    run.add_argument("--metrics-url", help="override the metrics URL; use 'off' to disable scraping")
    inputs = run.add_mutually_exclusive_group()
    inputs.add_argument("--dataset", choices=("auto", "nvidia", "demo"), default="auto", help="built-in dataset source")
    inputs.add_argument("--prompt-file", type=Path, help="custom JSONL workload samples")
    run.add_argument("--tokenizer", type=Path, help="local tokenizer.json for sizing and retokenization")
    run.add_argument("--out", type=Path, help="new directory for this run")
    compare = commands.add_parser("compare", help="compare two or more saved runs")
    compare.add_argument("reports", type=Path, nargs="+", help="run directories or report.json files")
    report = commands.add_parser("report", help="render a saved run without sending inference requests")
    report.add_argument("report", nargs="?", type=Path, help="run directory or report.json (default: most recent)")
    for command in (run, report):
        # Accept the old switch in existing commands. All viewing is now in the terminal.
        command.add_argument("--open", action="store_true", help=argparse.SUPPRESS)
    for command in (run, report, compare):
        command.add_argument("--format", choices=("console", "markdown"), default="console", help="terminal output")
    data = commands.add_parser("prepare-data", help="prepare a small NVIDIA-based workload pack")
    data.add_argument("--out", type=Path, default=PACK_PATH, help="output JSONL file")
    return cli


def get_samples(args):
    if args.prompt_file is not None:
        return read_samples(args.prompt_file), "custom:" + hashlib.sha256(args.prompt_file.read_bytes()).hexdigest()
    if args.dataset != "demo":
        if not PACK_PATH.is_file():
            print("Downloading the NVIDIA workload pack for the first run...", file=sys.stderr)
            try:
                prepare_pack(PACK_PATH)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise ValueError(f"Could not prepare NVIDIA data: {exc}. Retry or use --dataset demo offline.") from exc
        samples = read_samples(PACK_PATH)
        dataset = "nvidia:" + hashlib.sha256(PACK_PATH.read_bytes()).hexdigest()
        requested = WORKLOADS if args.workload == "all" else (args.workload,)
        available = {sample.workload for sample in samples}
        missing = [name for name in requested if name not in available]
        if missing:
            message = f"NVIDIA pack lacks {', '.join(missing)}. Run speedbench prepare-data to refresh it."
            if args.dataset == "nvidia":
                raise ValueError(message)
            print(f"{message} Using offline demo samples for the missing workloads.", file=sys.stderr)
            samples.extend(sample for sample in demo_samples() if sample.workload in missing)
            dataset += "+offline-demo-v1:" + ",".join(missing)
        return samples, dataset
    return demo_samples(), "speedbench:offline-demo-v1"


def print_report(runs, output_format="console"):
    if output_format == "markdown":
        table = markdown(runs)
    else:
        table = console_report(runs, terminal_width())
    # Redirected Windows consoles can use CP949 even when report files are UTF-8.
    encoding = sys.stdout.encoding or "utf-8"
    if encoding.lower() in {"cp949", "euc_kr"}:
        table = table.replace("─", "-").replace("·", "/")
    try:
        table.encode(encoding)
    except UnicodeEncodeError:
        table = table.translate(str.maketrans({"≈": "~", "±": "+/-", "—": "-", "─": "-",
                                            "█": "#", "░": ".", "·": "/"}))
        table = table.encode(encoding, errors="backslashreplace").decode(encoding)
    print(table, end="")


def get_address(args):
    if args.url is not None and args.server is not None:
        raise ValueError("Specify the server once, either after run or with --url.")
    address = args.url if args.url is not None else args.server
    while True:
        if not address:
            if not sys.stdin.isatty():
                raise ValueError("A new test needs a server IP or URL. Use speedbench report for saved results.")
            address = input("Server IP or host:port  [default port 8000, Q to cancel] > ").strip()
            if address.lower() == "q":
                return None
        try:
            return server_url(address)
        except ValueError as exc:
            if not sys.stdin.isatty():
                raise
            print(exc, file=sys.stderr)
            address = None


def choose_workload():
    print("\n  [Enter] All workloads")
    for i in range(0, len(WORKLOADS), 2):
        print("  " + "".join(f"[{j+1}] {WORKLOADS[j]:<14}" for j in range(i, min(i+2, len(WORKLOADS)))))
    while True:
        choice = input("Workload  [Enter for all, Q to cancel] > ").strip().lower()
        if choice in ("", "all"):
            return "all"
        if choice == "q":
            return None
        if choice in WORKLOADS:
            return choice
        if choice in {str(i+1) for i in range(len(WORKLOADS))}:
            return WORKLOADS[int(choice)-1]
        print("Select a workload number or press Enter for all.")


def detect_engine(args, endpoint, metrics, metrics_path, model):
    if args.engine != "auto":
        return args.engine
    if endpoint.model_owner in {"vllm", "sglang", "llama.cpp"}:
        return endpoint.model_owner
    if metrics:
        probe = metric_snapshot(metrics, metrics_path, model)
        for name, _ in probe or {}:
            if name.startswith(("vllm:", "sglang:")):
                return name.split(":", 1)[0]
    return "auto"


def run_benchmark(args, *, from_menu=False):
    args.url = get_address(args)
    if not args.url:
        return None
    if from_menu:
        args.workload = choose_workload()
        if not args.workload:
            return None
    date = datetime.now(timezone.utc)
    output = args.out or Path("runs") / f"{date.strftime('%Y%m%dT%H%M%SZ')}-{uuid4().hex[:8]}"
    if output.exists():
        raise ValueError(f"Output directory already exists: {output}")
    counter = TokenCounter(args.tokenizer)
    key = os.environ.get("SPEEDBENCH_API_KEY")
    rows, results = [], []
    with ExitStack() as stack:
        endpoint = stack.enter_context(Endpoint(args.url, args.timeout, key))
        api, metrics_path = route_paths(endpoint.path)
        model = args.model
        if model is None:
            model, count = discover_model(endpoint, api)
            hint = f" ({count} models listed; using the first)" if count > 1 else ""
            print(f"Discovered model: {display_name(model) or 'Model'}{hint}", file=sys.stderr)
        elif not model.strip():
            raise ValueError("--model cannot be empty")
        samples, dataset = get_samples(args)
        available = {sample.workload for sample in samples}
        types = [name for name in WORKLOADS if name in available] if args.workload == "all" else (args.workload,)
        metrics = None
        if args.metrics_url != "off" and (args.engine != "llama.cpp" or args.metrics_url):
            if args.metrics_url:
                candidate = Endpoint(args.metrics_url, min(args.timeout, 3))
                if candidate.origin == endpoint.origin and key:
                    candidate = Endpoint(args.metrics_url, min(args.timeout, 3), key)
                metrics = stack.enter_context(candidate)
                metrics_path = metrics.path or "/metrics"
            else:
                metrics = stack.enter_context(Endpoint(args.url, min(args.timeout, 3), key))
        engine = detect_engine(args, endpoint, metrics, metrics_path, model)
        cache_policy = "server"
        if args.cache_mode == "auto":
            cache_policy = {"vllm": "salt", "sglang": "salt", "llama.cpp": "no-cache-prompt"}.get(engine, "server")
        progress_enabled = sys.stderr.isatty() and args.format == "console"
        if progress_enabled:
            print(f"\n  {args.input_tokens:,} input target   {args.max_output_tokens:,} output cap   "
                  f"{args.warmup} warmup   {args.requests} runs   C{args.concurrency}\n", file=sys.stderr)
        for index, workload in enumerate(types, 1):
            warm, measured = select_samples(samples, workload, args.requests, args.warmup,
                                            args.input_tokens, counter, args.seed)

            def progress(phase, done, total):
                filled = int(16 * done / total)
                bar = "=" * filled + "." * (16 - filled)
                line = f"  {index}/{len(types)}  {workload.upper():<11}  {phase:<7}  [{bar}]  {done}/{total}"
                print("\r" + line[:terminal_width()], end="", flush=True, file=sys.stderr)

            trial_rows, result = execute_group(endpoint, api, metrics, metrics_path, model,
                                               warm, measured, counter, args, cache_policy,
                                               progress if progress_enabled else None, engine=engine)
            if progress_enabled:
                speed = result["stats"]["decode_tps"]["mean"]
                rate = f"  {speed:,.2f} tok/s" if speed is not None else ""
                line = f"  {index}/{len(types)}  {workload.upper():<11}  {result['success']}/{len(measured)} completed{rate}"
                print("\r" + line[:terminal_width()].ljust(min(terminal_width(), 62)), file=sys.stderr)
            rows.extend(trial_rows)
            results.append(result)
            for trial in trial_rows:
                if trial["error"]:
                    print(f"{workload} {trial['phase']} #{trial['index']}: {trial['error']}", file=sys.stderr)

    settings = {name: getattr(args, name) for name in (
        "input_tokens", "max_output_tokens", "requests", "concurrency", "warmup", "seed", "temperature", "timeout",
    )}
    settings.update(engine=engine, cache_policy=cache_policy)
    run = {"schema_version": 1, "label": display_name(args.label or ""), "model": display_name(model) or "Model",
           "started_at": date.isoformat(), "dataset": dataset, "prompt_sizing": counter.identity,
           "settings": settings, "groups": results}
    write_run(output, run, rows)
    if not interactive() or args.format == "markdown":
        print_report([run], args.format)
    print(f"Saved  {output}", file=sys.stderr)
    failed = any(row["phase"] == "measure" and row["error"] for row in rows)
    return output / "report.json", int(failed)


def view_reports(path=None, output_format="console", status=0):
    while True:
        paths = history()
        if path is not None:
            first = path / "report.json" if path.is_dir() else path
            paths = [first] + [p for p in paths if p.resolve() != first.resolve()]
        if not interactive() or output_format == "markdown":
            if not paths:
                print("No saved runs. Start a benchmark with speedbench run.")
                return status
            print_report([load_run(paths[0])], output_format)
            return status
        if not browse(paths):
            return status
        try:
            result = run_benchmark(parser().parse_args(["run"]), from_menu=True)
            if result:
                path, status = result
        except (EndpointError, OSError, ValueError) as exc:
            print(f"SpeedBench: {exc}", file=sys.stderr)
            input("Press Enter to return to your results.")


def compare_reports(args):
    if len(args.reports) < 2:
        raise ValueError("compare needs at least two run directories or report.json files")
    runs = [load_run(path) for path in args.reports]
    by_workload = {}
    for run in runs:
        for group in run["groups"]:
            by_workload.setdefault(group["workload"], set()).add(condition(run, group))
    if any(len(keys) > 1 for keys in by_workload.values()):
        print("Some workloads have different settings or prompts. Compare matching condition IDs.", file=sys.stderr)
    print_report(runs, args.format)
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] not in {"run", "report", "compare", "prepare-data", "-h", "--help"}:
        argv.insert(0, "run")
    args = parser().parse_args(argv)
    try:
        if args.command is None:
            return view_reports()
        if args.command == "run":
            result = run_benchmark(args)
            if result is None:
                return 0
            path, status = result
            if interactive() and args.format == "console":
                return view_reports(path, status=status)
            return status
        if args.command == "compare":
            return compare_reports(args)
        if args.command == "report":
            return view_reports(args.report, args.format)
        counts = prepare_pack(args.out)
        print(f"Saved {sum(counts.values())} samples to {args.out.resolve()}")
        print(", ".join(f"{name}: {count}" for name, count in counts.items()))
        return 0
    except (EndpointError, OSError, ValueError) as exc:
        print(f"speedbench: error: {exc}", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("speedbench: interrupted", file=sys.stderr)
        return 130
