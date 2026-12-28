<a name="top"></a>

[Home](../README.md) · [Sampling & metrics](README.md)　|　**English** · [한국어](usage.ko.md)

# Using SpeedBench

For the separate 100, 150 or 180 item evaluation, see the [Quality guide](quality/README.md).

[Windows EXE](#windows) · [Start](#start) · [Rounds](#rounds) · [Thinking](#thinking) · [Data](#data) · [Answer checks](#checks) · [Automation](#automation) · [Results](#results) · [Options](#options)

> [!WARNING]
> **For contexts of 16,384 tokens or more, we strongly recommend Hard for checking Prefill and Decode.** Standard repeats setup and full-length measurements for every workload. Eight workloads at long contexts can take a very long time.

<a name="windows"></a>

## Windows executable

[Download SpeedBench.exe for Windows x64](https://github.com/gpdev-Pilcothink/SpeedBench/releases/download/v1.0.1/SpeedBench.exe) · [SHA-256 checksum](https://github.com/gpdev-Pilcothink/SpeedBench/releases/download/v1.0.1/SpeedBench.exe.sha256) · [v1.0.1 release notes](https://github.com/gpdev-Pilcothink/SpeedBench/releases/tag/v1.0.1)

[한국어](usage.ko.md#windows) · [Top](#top)

The single Windows x64 `SpeedBench.exe` includes Python, the tokenizer library, PNG rendering and fonts. Double-click it from a writable folder and press **N** for speed or **E** for [Quality](quality/README.md). These CMD examples open history, run the full suite with PNG export and prepare data for offline use, respectively.

```console
.\SpeedBench.exe
.\SpeedBench.exe run --workload all --png
.\SpeedBench.exe prepare-data --hard
```

Opening the app only looks for saved results. For speed tests, it creates the following folders beside the executable as needed. `checks.csv` requires checks and `summary.png` requires `--png` or **P**.

```text
SpeedBench.exe
.speedbench/
  sources/
runs/
  RUN_ID/
    report.json
    requests.jsonl
    summary.csv
    summary.md
    checks.csv
    summary.png
```

Use `--version` for the build version and `--licenses` on the EXE for bundled notices. Unsigned builds can trigger a [SmartScreen warning](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/smartscreen-reputation). Check the source and file hash before running as a regular user.

<a name="start"></a>

## Connect and choose a mode

[한국어](usage.ko.md#start) · [Top](#top)

Install with `python -m pip install .`. For optional JSON Schema checks use `python -m pip install ".[validation]"`. The Windows launcher uses the project virtual environment when present. You can also run `python -m speedbench`.

Run `speedbench` to browse offline or press **N** for a new run. Enter the server address, select a workload, enter an input length and choose the concurrency levels. Accept the fixed answer checks with **Enter** or skip with **N**. A bare IP defaults to HTTP port 8000. A host and port, API base URL or full Chat Completions URL is also accepted. Set `SPEEDBENCH_API_KEY` for bearer authentication. SpeedBench selects the first ID returned by `GET /v1/models`. If discovery fails, provide `--model MODEL_ID`.

**Standard** measures decoding for specific workloads. It defaults to prose. Choose `all` to measure each of the eight independently. Standard checks the complete server-reported input length, including formatting and instructions, and caps output at 256 tokens.

```console
speedbench run --workload all
speedbench run --workload all --temperature 0
```

**Hard** measures one mixed workload. Public inputs come from eight workload sources and four language sources. Hard uses a local target. Use the model's tokenizer for long inputs and check the reported counts. Server templates can add tokens. SpeedBench uses **1M = 1,048,576 tokens**. Standard includes the template in the requested input. Hard reserves another 1,024 tokens for it. The server may support less.

| Mode | Budget checked before download | Largest input with 256 output |
| --- | --- | ---: |
| Standard | `input + max output ≤ 1,048,576` | 1,048,320 |
| Hard | `input + max output + 1,024 ≤ 1,048,576` | 1,047,296 |

These limits apply to `run`, the interactive menu and `prepare-data`. A 1,024-token reserve is an allowance. Actual tokenization may differ. If server-reported input plus the output budget or actual generation exceeds 1M, that request fails and its rate is excluded.

```console
speedbench run --hard --input-tokens 130816 --max-output-tokens 256 --concurrency 2 --png
```

<a name="tokenizer"></a>

## Tokenizer selection and licensing

[한국어](usage.ko.md#tokenizer) · [Top](#top)

Server counts or output IDs in the stream take priority. When per-request Decode needs estimation, the lookup order is:

1. A local `tokenizer.json` or its directory supplied with `--tokenizer`. An invalid explicit path is an error.
2. A matching `.speedbench/sources/tokenizers/<model ID>/tokenizer.json`, then the local Hugging Face cache for the model's `main` revision. A server alias can differ from the repository ID.
3. The packaged `o200k_base` reference for output estimation. Input preparation retains its length estimator. A shared encoding cannot recover native token IDs or unreported reasoning. [Formulas and limits](README.md#decode)

```console
speedbench run --hard --tokenizer tokenizer.json --max-output-tokens 32
speedbench run --no-download-tokenizer
```

On a cache miss, SpeedBench sends an ID in `org/model` format to Hugging Face to fetch just the public `tokenizer.json` (up to 64 MiB). It downloads no weights or executable model code. Bare aliases and failed downloads fall back to the bundled encoding. Format alone cannot establish that an ID is public. For private IDs or offline use, set `--no-download-tokenizer` or `HF_HUB_OFFLINE=1`. This affects tokenizer downloads only. Counting output never sends additional inference requests.

OpenAI's [tiktoken and its o200k_base encoding](https://github.com/openai/tiktoken/issues/92) allow commercial use under the [MIT license](../speedbench/encodings/tiktoken-LICENSE.txt). Keep the copyright and permission notices in redistributions. The Windows executable includes the notices under `--licenses`. Check each model repository for commercial use and redistribution terms for its tokenizer.

<a name="rounds"></a>

## Rounds, concurrency and warmups

[한국어](usage.ko.md#rounds) · [Top](#top)

`--requests` specifies **rounds**. Every round launches exactly `--concurrency` requests together. The next round waits for all streams to finish or fail. Concurrency alone accepts a list. Each selected workload runs the levels in the given order.

| Options | Rounds per level | Measured requests per workload |
| --- | ---: | ---: |
| Defaults | 3 | 3 |
| `--concurrency 2` | 3 | 6 |
| `--requests 1 --concurrency 4` | 1 | 4 |
| `--requests 5 --concurrency 2` | 5 | 10 |
| `--concurrency 1 2 4` | 3 | 3 + 6 + 12 = 21 |

Earlier versions used `--requests` for the total. To keep six measurements with two concurrent streams use `--requests 3 --concurrency 2`.

By default, each group starts with three short, sequential calibration probes and one full warmup round at the selected concurrency. Fresh inputs are used for both. With C1/C2/C4 and defaults, Hard or one Standard workload sends 9 short probes, 7 load requests and 21 measurements. Standard all sends 72, 56 and 168 respectively. These figures exclude retries, sizing requests and the 12 answer checks per run.

**Standard sizing can trigger billable chat requests** even with `--warmup 0`. See [the sizing limits](README.md#standard). Use `--no-load-warmup` to disable only the full round, or `--warmup 0` to disable both warmups. Calibration failures can make Prefill unavailable. Load failures are reported separately.

<a name="thinking"></a>

## Compare Thinking on and off

[한국어](usage.ko.md#thinking) · [Top](#top)

Standard is most useful for comparing Decode across different tasks. Run once with Thinking enabled, change the server's Thinking setting, then repeat with it disabled. Keep the model, tokenizer, server settings and seed otherwise fixed. The two example commands prompt for the endpoint.

```console
speedbench run --workload all --seed 17 --out runs/thinking-on
speedbench run --workload all --seed 17 --out runs/thinking-off
speedbench compare runs/thinking-on runs/thinking-off
```

The output directory names are labels. SpeedBench leaves Thinking and sampling defaults to the server. Compare Decode with the **Thinking** percentage. Reasoning may consume the full output budget and leave no answer text. Check source and workload hashes. A different chat template can change the input that fits. Reusing prefixes can raise estimated Prefill. Match cache conditions across runs.

<a name="data"></a>

## Input data and limits

[한국어](usage.ko.md#data) · [Top](#top)

**After completing Standard all and Hard once with the fixed checks enabled online, you can use the same sources on an isolated network.** A new test needs access to an internal inference server. Opening saved results needs no server.

You can prepare everything in one step with `speedbench prepare-data --hard` while online. It stores all eight Standard sources, four Hard language sources and the 12 fixed questions without issuing inference requests. Pass `--tokenizer` to precompute lengths for that tokenizer.

- **Location** · The default is `.speedbench/sources/` beside the EXE or under the current working directory for Python. Set `SPEEDBENCH_CACHE_DIR` to the same local directory to share data across different installations.
- **Moving machines** · Close all instances, then copy the same EXE version and the entire hidden `.speedbench/sources/` folder. Bring the tokenizer JSON separately if used. Keep the cache out of public repositories and respect each source license.
- **Concurrent starts** · Only one process downloads a given source at a time. Others wait. Interrupted work is discarded on recovery. Changing input length, seed, rounds or concurrency does not require new downloads for the same source version.
- **When internet is needed again** · Missing groups, skipped question pages, updated source versions or a cleared cache require downloads. Using `--skip-checks` during preparation omits fixed questions. To start over, close all instances and remove only the source cache. History in `runs/` is independent.

The first run reports download time and indexing time separately, including the local database commit in the index time. JSON progress shows received and total bytes. A cache hit normally skips both steps. Limits count source response bodies, excluding headers. Leave additional disk space for indexes and temporary SQLite files. Generated experiment prompts and model replies are never written to the source cache.

- Standard prepares the source, samples prompts and runs every selected concurrency level for one workload before opening the next. All eight workloads have a [combined limit](README.md#budgets) of about 1.06 GB. JSON uses the 197.88 MB direct-generation Parquet file and Literature uses its full 5.02 MB source. Other sources use one transfer per missing contiguous range. A wrap at EOF or previously cached ranges can split a transfer.
- Hard adds one 5 MB source for each of English, Korean, Chinese and Japanese. The maximum is approximately 1.08 GB. A short pool can contain fewer than 12 groups.
- Each workload prepares roughly `1.3 × (input + maximum output)` tokens in a temporary file. Short sources wrap as many times as needed. A wrap adds no network traffic. `Insufficient Data` means there is no usable text, a required group is missing or distinct inputs cannot be fitted.
- The system temporary directory holds each public sample. Standard deletes it immediately after the last concurrency level for that workload. Hard shares one temporary mixture across rounds and levels and deletes it at the end. Ctrl+C and errors also close and delete these files. RAM still holds indexes, active records, I/O and tokenizer buffers, current messages, replies and timing data. Long inputs at high concurrency require more memory.
- `--dataset demo` uses built-in examples. `--prompt-file` loads your own JSONL. Add `--skip-checks` to avoid all public dataset requests. These two modes use only the supplied material and can recycle a small source. The public 12-group rule does not apply.

**If memory runs low on first preparation**, add `--lowram` to the same command. SpeedBench splits each contiguous speed-data transfer into up to three sequential parts, reads 256 KiB at a time instead of 1 MiB, processes JSON in batches of 32 rows instead of 128 and prepares one Hard group at a time. A server that only serves whole files is accepted only for a planned whole-file download. You can omit this option once the cache is ready. Existing data is reused. Test length and concurrency stay the same.

```console
speedbench prepare-data --hard --lowram
```

```console
speedbench prepare-data --workload code --seed 17
speedbench prepare-data --hard --seed 17 --input-tokens 130816
speedbench run --dataset demo --workload all --skip-checks
```

Each UTF-8 JSONL row needs a unique `id`, a `workload` and a `prompt`. Optional keys are `context`, `schema` and `source`. Provide enough examples or reference material for distinct inputs. Standard runs only the workloads present when `all` is selected. Hard also accepts the workload name `hard`.

```json
{"id":"item-1","workload":"prose","prompt":"Compare the methods.","context":"One team sorts requests by arrival. Another group selects the shortest jobs first. Their waiting times differ."}
```

[Public sources](README.md#sources) · [Sampling method](README.md#sampling)

<a name="checks"></a>

## Fixed answer checks

[한국어](usage.ko.md#checks) · [Top](#top)

The default **on** setting sends 12 sequential chat requests before downloading speed data or starting warmups, once per run. This holds for one workload, all eight, Hard and multiple concurrency levels. The same version always uses [the same 12 questions](README.md#checks), regardless of `--seed`. Speed, warmup and concurrency statistics exclude these requests.

- Send every question in full. The server controls the input context. Speed input sizing and the Hard template reserve do not apply. The output limit is **8,192 tokens including reasoning**, with a **120-second total deadline per question**, even during active streaming. The speed test's idle timeout is independent. Extra requests can be billed.
- Score MMLU-Redux 2.0 and ARC-Challenge out of 3 each, and GSM8K out of 6. The total appears in the console, Markdown and PNG. **0–5 Danger (red), 6–9 Warning (orange), 10–12 Pass (green)**. Source failures, timeouts and request failures give a gray Incomplete status. An unparseable, truncated or absent final answer does not pass. See the per-question statuses in `report.json` and the [dataset terms](../README.md#licenses).
- Compare the same model before and after quantization under matching server settings. An unexpected drop warrants investigation. Twelve questions cannot establish a model's general accuracy or the cause of a change.
- `--skip-checks` skips question downloads, inference and reporting. Old reports stay unchanged when re-exported. To avoid all public dataset requests, combine the flag with `--dataset demo` or `--prompt-file`.

```console
speedbench run --workload literature --input-tokens 1048320 --png
speedbench run --hard --skip-checks --png
```

<a name="automation"></a>

## AI agents and scripts

[한국어](usage.ko.md#automation) · [Top](#top)

Replace `ENDPOINT` with the API base URL. Supply a fresh output directory and `--format markdown` to avoid interactive input and the viewer. Use standard output for the table, standard error for progress, and `report.json` for automation. A failed measurement, insufficient input or unavailable check returns a nonzero status. Wrong answers alone do not change the exit status. Check per-metric counts even on success.

```console
speedbench run --url ENDPOINT --workload all --concurrency 1 2 4 --out runs/trial-a --format markdown
speedbench report runs/trial-a --format markdown
```

<a name="results"></a>

## Read and share results

[한국어](usage.ko.md#results) · [Top](#top)

In an interactive terminal, `run --png` saves the image and opens the chart automatically. `report --png` exports without opening the chart. To run unattended, redirect output or add `--format markdown` and supply the server address.

Use **↑ ↓** to select a workload and level and **← →** to switch runs. **1–4** select Decode, Prefill, TTFT and Total. **5–6** select concurrent Decode and Prefill where available. The **OVERALL AVG** footer stays fixed and aggregates each level separately. `~` and `≈` indicate estimates. `N/A` indicates missing data. A dash indicates an inapplicable metric. See [formulas](README.md#prefill). Short windows prioritize the average section. A new interactive test leaves the averages in the terminal when you press **Q**.

**Ctrl+C** stops new work, marks the saved run as `PARTIAL` and exits with status 130. An interrupted check set shows the finished questions with an incomplete rating. Warmups and unfinished streams do not contribute to speed metrics. A partially completed round contributes individual measurements only. Its concurrent rates are `N/A`. SpeedBench skips report creation when no check can be graded and no speed measurement succeeded.

With `--png`, the partial result is exported automatically. Later, run `speedbench report --png` to export the latest saved result or select it in history and press **P**.

| File | Contents |
| --- | --- |
| `report.json` | Configuration, group statistics, source inventory, Hard draw counts and optional per-question status |
| `requests.jsonl` | Probe, warmup and measurement records including timing and token arrivals |
| `summary.csv`, `summary.md` | Comparison data |
| `checks.csv` | Three task counts and the total, only when checks run |
| `summary.png` | Optional image with per-level averages and a color-coded section for saved scores |

Press **P** to export the displayed run. These commands export the current run, the latest saved run, one selected run or all saved runs. Re-exporting replaces only the generated image.

```console
speedbench run --workload all --png
speedbench report --png
speedbench report runs/trial-a --png
speedbench report --all --png
```

Reports omit endpoint addresses and API keys. Review model names, labels, record IDs and dates before sharing. Older reports may include endpoint addresses.

<a name="options"></a>

## Command reference

[한국어](usage.ko.md#options) · [Top](#top)

| Run option | Default | Effect |
| --- | --- | --- |
| `server` or `--url` | Prompt on new tests | Bare server IP, host and port, server root, `/v1` base, or full endpoint ending in `/chat/completions`. |
| `--model` | Auto-discover | Use a specific model ID and skip the model list request. |
| `--workload` | `prose` | One standard workload or `all`. Hard always mixes the full selected pool. |
| `--hard` | Off | Mix sources and allow a custom output cap. |
| `--input-tokens` | `2048` | Adjustable in both modes. Standard checks server usage. Hard uses a local length target. |
| `--max-output-tokens` | `256` | Includes reasoning. Standard is fixed at 256. Hard accepts a cap of at least 32. Early stops and one-token probes are allowed. |
| `--requests` | `3` | Number of full measurement rounds per workload. |
| `--warmup` | `3` | Valid five-character calibration probes per workload and level, capped at one output token. Zero skips calibration and load warmup. |
| `--no-load-warmup` | Off | Skip the full warmup round while keeping calibration. |
| `--concurrency` | `1` | Requests launched together per round. Accepts a list such as `1 2 4`. [See examples](#rounds). |
| `--temperature` | `server` | Leave temperature to the endpoint. Only a numeric value from 0 to 2 sends an override. |
| `--skip-checks` | Off | Skip the [12 fixed answer checks](#checks), enabled by default. |
| `--lowram` | Off | Split initial speed-data transfers into up to three parts, reduce buffers and serialize preparation. Also available in `prepare-data`. |
| `--seed` | Random per run | Seed the initial source window and each sample draw. Replay requires matching source hashes. |
| `--timeout` | `3600` | Network inactivity limit in seconds (one hour). For example, `--timeout 7200` allows two hours of silence. Generation has no total time limit. |
| `--dataset` | `auto` | Choose `auto`, `nvidia`, or `demo`. |
| `--prompt-file` | Unset | User JSONL, mutually exclusive with `--dataset`. |
| `--tokenizer` | Auto | Local `tokenizer.json` file or directory. [Lookup order](#tokenizer) |
| `--no-download-tokenizer` | Off | Suppress automatic Hugging Face tokenizer downloads for `org/model` IDs. |
| `--label` | Unset | Public display label for the run. |
| `--out` | New directory under `runs/` | Choose an unused output directory. |
| `--png` | Off | Save the run as a PNG. Also available with `report`. |
| `--format` | `console` | Print compact summaries or a `markdown` table. Also available on `report` and `compare`. |
