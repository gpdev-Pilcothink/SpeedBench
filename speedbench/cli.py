"""Command line entry point for SpeedBench."""

from __future__ import annotations

import argparse
import hashlib
import math
import os
import secrets
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from . import __version__, control, storage_root
from .api import Endpoint, EndpointError, api_path, discover_model, server_url
from .benchmark import (CALIBRATED_PREFILL, RAW_PREFILL, StandardSizer, execute_group,
                        generation_warmups, load_warmup_size, requests_per_workload, skipped_group, warmup_prompts)
from .checks import prepare_checks, run_checks
from .console import Screen, browse, console_report, history, interactive, metric_text, terminal, terminal_width
from .corpus import (HARD_TEMPLATE_RESERVE, MAX_CONTEXT, SAMPLING_VERSION, InsufficientData, capacity,
                     collect_sources, mixed_pool)
from .data import HARD_GROUPS
from .ring import HardRing, StandardRing
from .tokenization import select_counter
from .png import export_png, require_pillow
from .quality import cli as quality
from .report import condition, display_name, group_concurrency, load_run, markdown, write_run
from .workloads import (MIN_OUTPUT, PROMPT_VERSION, STANDARD_INPUT, STANDARD_OUTPUT, WORKLOADS,
                        demo_samples, hard_samples, read_samples, select_samples)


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


def concurrency_value(values):
    if len(set(values)) != len(values):
        raise ValueError("Use each concurrency level only once.")
    return values[0] if len(values) == 1 else values


class ConcurrencyLevels(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        try:
            setattr(namespace, self.dest, concurrency_value(values))
        except ValueError as exc:
            raise argparse.ArgumentError(self, str(exc)) from exc


def timeout_value(value):
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("must be a positive finite number of seconds")
    return seconds


def temperature_value(value):
    if value.lower() == "server":
        return None
    temperature = float(value)
    if not 0 <= temperature <= 2:
        raise argparse.ArgumentTypeError("must be between 0 and 2")
    return temperature


def parser():
    cli = argparse.ArgumentParser(prog="speedbench", description="Open saved results in the terminal or run a new LLM benchmark.")
    cli.add_argument("--version", action="version", version="SpeedBench " + __version__)
    commands = cli.add_subparsers(dest="command")
    quality.register(commands, positive, temperature_value, timeout_value)
    run = commands.add_parser("run", help="benchmark any OpenAI-compatible streaming Chat Completions endpoint",
                              formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    run.add_argument("server", nargs="?", help="server IP (default port 8000), host:port or full URL")
    run.add_argument("--url", help="server IP or URL, prompted when omitted")
    run.add_argument("--model", help="model ID (omit to discover via GET /v1/models)")
    run.add_argument("--label", help="display label for this run")
    run.add_argument("--hard", action="store_true", help="mix all sources into one length-controlled workload")
    run.add_argument("--workload", choices=(*WORKLOADS, "all"), help="standard workload (prose if omitted)")
    run.add_argument("--input-tokens", type=positive, default=STANDARD_INPUT,
                     help="server input in Standard, local target in Hard (1M total including output and 1,024 reserved in Hard)")
    run.add_argument("--max-output-tokens", type=positive, default=STANDARD_OUTPUT,
                     help=f"output token cap (Hard minimum {MIN_OUTPUT}, Standard fixed at {STANDARD_OUTPUT})")
    run.add_argument("--requests", type=positive, default=3, metavar="ROUNDS",
                     help="measurement rounds per workload, each sending --concurrency requests")
    run.add_argument("--concurrency", type=positive, default=1, nargs="+", action=ConcurrencyLevels,
                     metavar="C", help="requests per round, or multiple levels tested in order (e.g. 1 2 4)")
    run.add_argument("--warmup", type=nonnegative, default=3,
                     help="short calibration probes per workload before one full load round (0 disables both)")
    run.add_argument("--no-load-warmup", action="store_true",
                     help="skip the full load round while keeping the short calibration probes")
    run.add_argument("--skip-checks", action="store_true",
                     help="skip the 12 fixed answer checks and their report section")
    run.add_argument("--seed", type=int, default=argparse.SUPPRESS,
                     help="replay measured inputs only (reusing inputs can hit the server's prefix cache)")
    run.add_argument("--temperature", type=temperature_value, default="server",
                     help="override the server temperature with a value from 0 to 2, or omit to leave it unset")
    run.add_argument("--timeout", type=timeout_value, default=3600,
                     help="network idle timeout in seconds, with no total generation time limit")
    inputs = run.add_mutually_exclusive_group()
    inputs.add_argument("--dataset", choices=("auto", "nvidia", "demo"), default="auto",
                        help="auto/nvidia reuse cached public sources, demo uses built-in speed prompts")
    inputs.add_argument("--prompt-file", type=Path, help="custom JSONL workload samples")
    run.add_argument("--tokenizer", type=Path, help="local tokenizer.json or its directory, before model cache and o200k_base")
    run.add_argument("--no-download-tokenizer", action="store_true",
                     help="disable automatic Hugging Face tokenizer downloads for org/model IDs")
    run.add_argument("--out", type=Path, help="new directory for this run")
    compare = commands.add_parser("compare", help="compare two or more saved runs")
    compare.add_argument("reports", type=Path, nargs="+", help="run directories or report.json files")
    report = commands.add_parser("report", help="render a saved run without sending inference requests")
    report.add_argument("report", nargs="?", type=Path, help="run directory or report.json (default: most recent)")
    report.add_argument("--all", action="store_true", help="export every run in the history with --png")
    for command in (run, report):
        command.add_argument("--png", action="store_true", help="save a shareable summary.png in the run directory")
        # Accept the old switch in existing commands. All viewing is now in the terminal.
        command.add_argument("--open", action="store_true", help=argparse.SUPPRESS)
    for command in (run, report, compare):
        command.add_argument("--format", choices=("console", "markdown"), default="console", help="terminal output")
    data = commands.add_parser("prepare-data", help="cache public sources and check their sizes without contacting the inference server")
    data.add_argument("--workload", choices=(*WORKLOADS, "all"), default="all")
    data.add_argument("--input-tokens", type=positive, default=STANDARD_INPUT)
    data.add_argument("--hard", action="store_true", help="check the 12-group mixture")
    data.add_argument("--skip-checks", action="store_true", help="do not prepare the 12 fixed questions")
    data.add_argument("--seed", type=int, help="seed the initial source window and input sampling")
    data.add_argument("--tokenizer", type=Path, help="local tokenizer.json or its directory for counting")
    data.add_argument("--max-output-tokens", type=positive, default=STANDARD_OUTPUT,
                      help=f"output cap for sizing (Hard minimum {MIN_OUTPUT}, default {STANDARD_OUTPUT})")
    for command in (run, data):
        command.add_argument("--lowram", action="store_true",
                             help="prepare uncached data serially with three smaller ranges and smaller buffers")
    return cli


def get_samples(args):
    if args.prompt_file is not None:
        samples = read_samples(args.prompt_file)
        if not args.hard and any(s.workload == "hard" for s in samples):
            raise ValueError("This prompt file contains Hard samples. Use --hard.")
        return samples, "custom:" + hashlib.sha256(args.prompt_file.read_bytes()).hexdigest()
    if args.dataset != "demo":
        raise ValueError("Use the public source sampler for public datasets.")
    return demo_samples(), "speedbench:offline-demo-v1"


def print_report(runs, output_format="console"):
    if output_format == "json":
        import json
        _print_text(json.dumps(runs[0], ensure_ascii=True, allow_nan=False))
    elif output_format == "markdown" and runs and runs[0].get("kind") == "quality":
        from .quality.results import markdown as quality_markdown
        _print_text("\n".join(quality_markdown(r) for r in runs))
    elif output_format == "markdown":
        _print_text(markdown(runs))
    elif sys.stdout.isatty() and "NO_COLOR" not in os.environ and any(
            run.get("checks") or run.get("kind") == "quality" for run in runs):
        with terminal(alternate=False) as color:
            _print_text(console_report(runs, terminal_width(), color=color))
    else:
        _print_text(console_report(runs, terminal_width()))


def _print_text(table):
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
    print(table, end="" if table.endswith("\n") else "\n")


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
    print("\n  [Enter] All standard workloads    [H] Hard mixed input")
    for i in range(0, len(WORKLOADS), 2):
        print("  " + "".join(f"[{j+1}] {WORKLOADS[j]:<14}" for j in range(i, min(i+2, len(WORKLOADS)))))
    while True:
        choice = input("Workload  [Enter for all, Q to cancel] > ").strip().lower()
        if choice in ("", "all"):
            return "all"
        if choice == "q":
            return None
        if choice == "h":
            return "hard"
        if choice in WORKLOADS:
            return choice
        if choice in {str(i+1) for i in range(len(WORKLOADS))}:
            return WORKLOADS[int(choice)-1]
        print("Select a workload number or press Enter for all.")


def choose_length(title, default):
    while True:
        value = input(f"{title} [{default}] > ").strip()
        if not value:
            return default
        try:
            return positive(value)
        except (ValueError, argparse.ArgumentTypeError):
            print("Enter a positive whole number.")


def choose_concurrency():
    while True:
        value = input("Concurrency [1]  Enter one or more levels, e.g. 1 2 4 (Q to cancel) > ").strip()
        if value.lower() == "q":
            return None
        try:
            return concurrency_value([positive(v) for v in (value or "1").split()])
        except (ValueError, argparse.ArgumentTypeError):
            print("Enter distinct positive whole numbers separated by spaces.")


def check_context(input_tokens, max_output_tokens, *, hard=False):
    if input_tokens < 1:
        raise ValueError("Input tokens must be positive.")
    if max_output_tokens < MIN_OUTPUT:
        raise ValueError(f"--max-output-tokens must be at least {MIN_OUTPUT} for speed tests.")
    reserve = HARD_TEMPLATE_RESERVE if hard else 0
    total = input_tokens + max_output_tokens + reserve
    if total > MAX_CONTEXT:
        limit = MAX_CONTEXT - max_output_tokens - reserve
        overhead = f" + template reserve {reserve:,}" if reserve else ""
        hint = (f"With {max_output_tokens:,} max output, use at most {limit:,} input."
                if limit > 0 else f"Allow at least one input token. Use at most {MAX_CONTEXT - reserve - 1:,} max output.")
        raise ValueError(f"Input {input_tokens:,} + max output {max_output_tokens:,}{overhead} = {total:,} tokens. "
                         f"Limit {MAX_CONTEXT:,} (1M), exceeded by {total - MAX_CONTEXT:,}. {hint}")


def sampling_plan(args):
    context = args.input_tokens + args.max_output_tokens
    return {"method": SAMPLING_VERSION, "context": context, "target_tokens": capacity(context),
            "download_bytes": 0, "source_bytes": 0, "sources": {}}


def public_sources(args, counter, seed, *, workload=None, plan=None):
    """Prepare only the current Standard workload, or a single shared Hard mixture."""
    def notify(message):
        print(message, file=sys.stderr, flush=True)

    if plan is None:
        plan = sampling_plan(args)
    name = workload or args.workload or "prose"
    if name == "all" and not args.hard:
        raise ValueError("Select one Standard workload at a time for source preparation.")
    names = HARD_GROUPS if args.hard else (name,)
    sources = collect_sources(names, counter, seed, notify=notify, lowram=args.lowram)
    info = {k: source.inventory() for k, source in sources.items()}
    plan["sources"].update(info)
    plan["download_bytes"] += sum(item["download_bytes"] for item in info.values())
    plan["source_bytes"] += sum(item["bytes"] for item in info.values())
    tokens = plan["target_tokens"]
    mode = "local tokenizer" if counter.tokenizer is not None else "estimate"
    notify(f"Sampling · {'hard' if args.hard else name}   target {tokens:,} tokens ({mode})")
    if args.hard:
        try:
            mixed, details = mixed_pool(sources, plan["context"], seed, counter)
        finally:
            for source in sources.values():
                source.close()
        plan["mixture"] = details
        if details["repeated_records"]:
            notify(f"  Hard · {details['repeated_records']:,} circular record reuses after exhausting all groups")
        notify("Hard draws · " + "  ".join(f"{k} {v}" for k, v in details["draws"].items()))
        return {"hard": mixed}, plan
    if 0 < sources[name].tokens < tokens:
        notify(f"  {name} · reusing the same source circularly to reach {tokens:,} tokens")
    return sources, plan


def workload_types(args):
    if args.hard:
        return ("hard",)
    return WORKLOADS if args.workload == "all" else (args.workload or "prose",)


def open_ring(args, workload, counter, seed, plan, prefixes, labels):
    sources, _ = public_sources(args, counter, seed, workload=workload, plan=plan)
    pack = sources[workload]
    if args.hard:
        return HardRing(pack, counter)
    return StandardRing(pack, workload, seed, context=plan["context"], prefixes=prefixes, labels=labels)


def run_benchmark(args, *, from_menu=False):
    check_context(args.input_tokens, args.max_output_tokens, hard=args.hard)
    if not args.hard and args.max_output_tokens != STANDARD_OUTPUT:
        raise ValueError(f"Standard uses {STANDARD_OUTPUT} max output tokens. Add --hard to change the output limit.")
    if args.hard and args.workload not in (None, "all"):
        raise ValueError("--hard mixes all workloads. Omit --workload or use --workload all.")
    if args.png:
        require_pillow()
    args.url = get_address(args)
    if not args.url:
        return None
    if from_menu:
        args.workload = choose_workload()
        if not args.workload:
            return None
        if args.workload == "hard":
            args.hard = True
        while True:
            args.input_tokens = choose_length("Input tokens", STANDARD_INPUT)
            if args.hard:
                args.max_output_tokens = choose_length("Max output tokens", STANDARD_OUTPUT)
            try:
                check_context(args.input_tokens, args.max_output_tokens, hard=args.hard)
                break
            except ValueError as exc:
                print(exc, file=sys.stderr)
        args.concurrency = choose_concurrency()
        if args.concurrency is None:
            return None
        while True:
            choice = input("Check 12 fixed answers before timing? [Y/n, Q to cancel] > ").strip().lower()
            if choice == "q":
                return None
            if choice in ("", "y", "yes", "n", "no"):
                args.skip_checks = choice in ("n", "no")
                break
    levels = args.concurrency if isinstance(args.concurrency, list) else [args.concurrency]
    args.workload = args.workload or "prose"
    date = datetime.now(timezone.utc)
    output = args.out or storage_root() / "runs" / f"{date.strftime('%Y%m%dT%H%M%SZ')}-{uuid4().hex[:8]}"
    if output.exists():
        raise ValueError(f"Output directory already exists: {output}")
    seed = args.seed if hasattr(args, "seed") else secrets.randbits(32)
    key = os.environ.get("SPEEDBENCH_API_KEY")
    rows, results = [], []
    checks = plan = None
    total_requests = args.requests * sum(levels)
    load_enabled = args.warmup > 0 and not args.no_load_warmup
    interrupted = False
    try:
        with Endpoint(args.url, args.timeout, key) as endpoint:
            api = api_path(endpoint.path)
            model = args.model
            if model is None:
                model, count = discover_model(endpoint, api)
                hint = f" ({count} models listed; using the first)" if count > 1 else ""
                print(f"Discovered model: {display_name(model) or 'Model'}{hint}", file=sys.stderr)
            elif not model.strip():
                raise ValueError("--model cannot be empty")
            counter = select_counter(args.tokenizer, model, download=not args.no_download_tokenizer,
                                     notify=lambda msg: print(msg, file=sys.stderr))
            if args.prompt_file is None and args.dataset != "demo":
                plan = sampling_plan(args)
                types = workload_types(args)
            else:
                samples, dataset = get_samples(args)
                available = {sample.workload for sample in samples}
                if args.hard:
                    types = ("hard",)
                elif args.workload == "all":
                    types = [name for name in WORKLOADS if name in available]
                elif args.workload in available:
                    types = (args.workload,)
                else:
                    raise ValueError(f"No '{args.workload}' samples in the selected dataset")
            if args.hard and counter.tokenizer is None:
                print("Hard input length is estimated. Use --tokenizer for exact local counts.", file=sys.stderr)
            progress_enabled = sys.stderr.isatty() and args.format == "console"
            # Run the same set once, before speed data preparation and calibration.
            if not args.skip_checks:
                checks = run_checks(endpoint, api, model, args.temperature,
                                    lambda line: print(line, file=sys.stderr, flush=True))
                if checks.get("interrupted"):
                    raise KeyboardInterrupt
                if progress_enabled:
                    screen = Screen(terminal_width())
                    print("\n".join(screen.check_lines(checks)), file=sys.stderr, flush=True)
            if hasattr(args, "seed"):
                print("Reusing a seed can repeat input prefixes and increase Prefill through server cache reuse.",
                      file=sys.stderr)
            def sizing_notice(message):
                print(("\n" if progress_enabled else "") + message, file=sys.stderr)

            sizer = StandardSizer(endpoint, api, model, counter, args, sizing_notice)
            prompts = warmup_prompts()
            group_count = len(types) * len(levels)
            prefixes, labels = set(), set()
            if progress_enabled:
                length = "input target" if args.hard else "required input"
                level_text = " / ".join(f"C{c}" for c in levels)
                print(f"\n  {args.input_tokens:,} {length}   {args.max_output_tokens:,} output cap   "
                      f"{args.warmup} probes   {int(load_enabled)} load warmup per level\n"
                      f"  {args.requests} rounds at {level_text} = {total_requests} measured requests per workload\n",
                      file=sys.stderr)
            index = 0
            for workload in types:
                # The ring lives across this workload's concurrency levels only.
                seen_bodies = set()
                ring = issue = None
                try:
                    if plan is not None:
                        try:
                            ring = open_ring(args, workload, counter, seed, plan, prefixes, labels)
                        except InsufficientData as exc:
                            issue = str(exc)
                    for width in levels:
                        index += 1
                        config = argparse.Namespace(**{**vars(args), "concurrency": width})
                        measured_count = requests_per_workload(config)
                        load_count = load_warmup_size(config)
                        title = f"{workload.upper()} C{width}"
                        group_seed = seed if width == levels[0] else f"{seed}:C{width}"

                        def progress(phase, done, total):
                            if not progress_enabled:
                                if phase in ("Load warmup", "Rounds") and args.input_tokens > STANDARD_INPUT:
                                    print(f"{title}  {phase}  {done + 1}/{total}", file=sys.stderr, flush=True)
                                return
                            filled = int(16 * done / total)
                            bar = "=" * filled + "." * (16 - filled)
                            line = f"  {index}/{group_count}  {title:<15}  {phase:<11}  [{bar}]  {done}/{total}"
                            print("\r" + line[:terminal_width()], end="", flush=True, file=sys.stderr)

                        warmups = ([], {})
                        try:
                            if issue:
                                raise InsufficientData(issue)
                            if args.hard:
                                if ring:
                                    prepared = ring.prepare(measured_count, load_count, args.input_tokens, group_seed,
                                                            progress, compact=True)
                                else:
                                    prepared = hard_samples(samples, measured_count, args.input_tokens, counter, group_seed,
                                                            load_warmup=load_count, seen_bodies=seen_bodies)
                            warmups = generation_warmups(endpoint, api, model, workload, counter, config, progress, prompts=prompts)
                            if not args.hard:
                                sizer.begin(warmups[1], measured_count + load_count)
                                if ring:
                                    prepared = ring.prepare(measured_count, load_count, args.input_tokens, group_seed,
                                                            sizer.count, progress, compact=True)
                                else:
                                    prepared = select_samples(samples, workload, measured_count, args.input_tokens, counter, group_seed,
                                                              count=sizer.count, progress=progress, load_warmup=load_count,
                                                              seen_bodies=seen_bodies)
                            trial_rows, result = execute_group(endpoint, api, model, prepared, counter, config, warmups, progress)
                            del prepared
                        except InsufficientData as exc:
                            trial_rows = warmups[0]
                            result = skipped_group(workload, config, str(exc))
                            print(f"{title} · {exc}", file=sys.stderr)
                        result["concurrency"] = width
                        if not args.hard and warmups[1]:
                            result["input_sizing"] = sizer.report()
                        if ring:
                            result["source_pool"] = workload
                            if not args.hard:
                                result["windows_drawn"] = ring.draws
                                result["max_window_tokens"] = ring.max_window_tokens
                                result["max_repeated_records"] = ring.repeated_records
                                result["extra_input_laps"] = ring.extra_laps
                        rows.extend(trial_rows)
                        results.append(result)
                        for trial in trial_rows:
                            trial["concurrency"] = width
                        if result.get("interrupted"):
                            raise KeyboardInterrupt
                        if progress_enabled:
                            speed = metric_text(result, "decode_tps")
                            rate = f"  {speed} tok/s" if speed != "N/A" else "  Decode N/A"
                            line = f"  {index}/{group_count}  {title:<15}  {result['success']}/{measured_count} completed{rate}"
                            print("\r" + line[:terminal_width()].ljust(min(terminal_width(), 62)), file=sys.stderr)
                        elif group_count > 1:
                            print(f"{index}/{group_count}  {title}  {result['success']}/{measured_count} measured",
                                  file=sys.stderr, flush=True)
                        for trial in trial_rows:
                            if trial["error"]:
                                print(f"{title} {trial['phase']} #{trial['index']}: {trial['error']}", file=sys.stderr)
                finally:
                    if ring is not None:
                        ring.close()
                        del ring
    except KeyboardInterrupt:
        control.cancel()
        interrupted = True
        usable_checks = checks and checks["total"] > checks["unavailable"]
        if not usable_checks and not any(group["success"] for group in results):
            print("\nInterrupted · no completed results to save.", file=sys.stderr)
            return None, 130
        print("\nInterrupted · saving completed results.", file=sys.stderr)
    if plan is not None:
        digest = "".join(s["sha256"] for s in plan["sources"].values())
        dataset = SAMPLING_VERSION + ":" + hashlib.sha256(digest.encode()).hexdigest()

    settings = {name: getattr(args, name) for name in (
        "input_tokens", "max_output_tokens", "requests", "concurrency", "warmup", "temperature", "timeout",
    )}
    settings["seed"] = seed
    settings["output_tokenizer"] = counter.selection
    settings["decode_policy"] = "stream-first-o200k-v1"
    settings["requests_per_workload"] = total_requests
    settings["load_warmup_rounds"] = int(load_enabled)
    settings["mode"] = "hard" if args.hard else "standard"
    settings["context_limit"] = MAX_CONTEXT
    settings["template_reserve"] = HARD_TEMPLATE_RESERVE if args.hard else 0
    if not args.hard:
        settings["input_policy"] = PROMPT_VERSION
    settings["prefill_method"] = CALIBRATED_PREFILL if args.warmup else RAW_PREFILL
    run = {"schema_version": 1, "label": display_name(args.label or ""), "model": display_name(model) or "Model",
           "started_at": date.isoformat(), "dataset": dataset, "prompt_sizing": counter.identity,
           "settings": settings, "groups": results}
    if interrupted:
        run.update(interrupted=True, planned_requests=total_requests * len(types))
    if plan:
        run["sampling"] = plan
    if checks is not None:
        run["checks"] = checks
    write_run(output, run, rows)
    if args.png:
        print(f"PNG  {export_png(run, output)}", file=sys.stderr)
    if interrupted:
        if args.format == "markdown":
            print_report([run], args.format)
        else:
            screen = Screen(terminal_width())
            lines = screen.header(run)
            for group in results:
                name = f'{group["workload"].upper()} C{group["concurrency"]}'
                lines.append(f'  {name:<17} {group["success"]} OK   Decode {metric_text(group, "decode_tps")} tok/s')
            _print_text("\n".join([*lines, *screen.footer(run), screen.rule()]))
        print(f"Saved  {output}  (partial)", file=sys.stderr)
        if not args.png:
            print(f'Save PNG with  speedbench report "{output}" --png', file=sys.stderr)
        return output / "report.json", 130
    if not interactive() or args.format == "markdown":
        print_report([run], args.format)
    print(f"Saved  {output}  (seed {seed})", file=sys.stderr)
    if interactive() and args.format == "console":
        # The interactive viewer uses the alternate screen. Leave a summary
        # in the normal terminal buffer so the averages survive Q.
        screen = Screen(terminal_width())
        _print_text("\n".join([screen.rule(), *screen.footer(run), screen.rule(), ""]))
    failed = any(row["phase"] == "measure" and row["error"] for row in rows)
    incomplete = bool(checks and checks["unavailable"])
    return output / "report.json", int(failed or incomplete or any(g.get("data_error") for g in results))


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
        choice = browse(paths)
        if not choice:
            return status
        try:
            if choice == "quality":
                options = quality.choose()
                result = quality.run(parser().parse_args(options)) if options else None
            else:
                result = run_benchmark(parser().parse_args(["run"]), from_menu=True)
            if result:
                path, status = result
                if status == 130:
                    return status
        except (EndpointError, OSError, ValueError) as exc:
            print(f"SpeedBench: {exc}", file=sys.stderr)
            input("Press Enter to return to your results.")


def compare_reports(args):
    if len(args.reports) < 2:
        raise ValueError("compare needs at least two run directories or report.json files")
    runs = [load_run(path) for path in args.reports]
    if any(r.get("kind") == "quality" for r in runs):
        if not all(r.get("kind") == "quality" for r in runs):
            raise ValueError("Compare Speed and Quality reports separately.")
        from .quality.results import complete
        if any(not complete(r) for r in runs):
            raise ValueError("Compare only complete Quality reports.")
        if any(r["pack_version"] != runs[0]["pack_version"] or r["pack_sha256"] != runs[0]["pack_sha256"]
               or r["settings"] != runs[0]["settings"]
               for r in runs[1:]):
            raise ValueError("Quality comparison requires the same pack, difficulty, concurrency and request settings.")
        print_report(runs, args.format)
        return 0
    by_workload = {}
    for run in runs:
        for group in run["groups"]:
            key = (group["workload"], group_concurrency(run, group))
            by_workload.setdefault(key, set()).add(condition(run, group))
    if any(len(keys) > 1 for keys in by_workload.values()):
        print("Some workloads have different settings or prompts. Compare matching condition IDs.", file=sys.stderr)
    print_report(runs, args.format)
    return 0


def export_reports(args):
    if args.all and args.report is not None:
        raise ValueError("Choose one saved report or --all.")
    paths = [args.report] if args.report is not None else history()
    if not paths:
        raise ValueError("No saved runs to export.")
    require_pillow()
    failed = False
    for path in paths if args.all else paths[:1]:
        try:
            print(f"PNG  {export_png(load_run(path), path)}")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            failed = True
            print(f"Could not export {path}: {exc}", file=sys.stderr)
    return int(failed)


@control.cancellation_scope()
def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] not in {"run", "quality", "report", "compare", "prepare-data", "-h", "--help", "--version"}:
        argv.insert(0, "run")
    args = parser().parse_args(argv)
    try:
        if args.command is None:
            return view_reports()
        if args.command in ("run", "quality"):
            result = quality.run(args) if args.command == "quality" else run_benchmark(args)
            if result is None:
                return 0
            path, status = result
            if status == 130:
                return status
            if interactive() and args.format == "console":
                return view_reports(path, status=status)
            return status
        if args.command == "compare":
            return compare_reports(args)
        if args.command == "report":
            if args.png:
                return export_reports(args)
            if args.all:
                raise ValueError("Use report --all with --png.")
            return view_reports(args.report, args.format)
        check_context(args.input_tokens, args.max_output_tokens, hard=args.hard)
        if args.hard and args.workload != "all":
            raise ValueError("--hard mixes all workloads. Omit --workload or use --workload all.")
        if not args.hard and args.max_output_tokens != STANDARD_OUTPUT:
            raise ValueError(f"Standard uses {STANDARD_OUTPUT} max output tokens.")
        seed = args.seed if args.seed is not None else secrets.randbits(32)
        counter = select_counter(args.tokenizer, None)
        if not args.skip_checks:
            prepare_checks(lambda msg: print(msg, file=sys.stderr, flush=True))
        plan = sampling_plan(args)
        short = []
        for name in workload_types(args):
            sources, _ = public_sources(args, counter, seed, workload=name, plan=plan)
            if not sources[name].tokens:
                short.append(name)
            sources[name].close()
            del sources
        if short:
            raise InsufficientData("Insufficient Data · " + ", ".join(short))
        print(f"Seed {seed} · source cache ready · {plan['download_bytes'] / 1e6:.2f} MB of speed data downloaded. "
              "No experiment samples saved.")
        return 0
    except (EndpointError, OSError, ValueError) as exc:
        print(f"speedbench: error: {exc}", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("speedbench: interrupted", file=sys.stderr)
        return 130
