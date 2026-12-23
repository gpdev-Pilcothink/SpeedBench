# SpeedBench

**SpeedBench works with any endpoint that supports the OpenAI-compatible streaming Chat Completions API.** This includes vLLM, SGLang, llama.cpp, other inference engines and hosted API gateways.

SpeedBench measures response times in your terminal using the client's clock. You only need access to the inference API. Saved results are available offline.

## Start in CMD

Download or clone the project, open its folder in Windows Command Prompt, and type one command.

```bat
speedbench
```

The included `speedbench.cmd` selects the project's virtual environment when available and otherwise uses Python on your PATH. Python 3.10 or newer is required. From a source checkout on other platforms, use `python -m speedbench`.

The viewer opens the latest saved result in `runs/`. It reads local files only. If you have no results yet, press **N** to start your first test.

| Key | Action |
| --- | --- |
| ↑ / ↓ | Select a workload and see its timing and token counts |
| 1 / 2 / 3 / 4 | Switch between Decode, Prefill~ (input tokens divided by TTFT), TTFT, and Total |
| 5 | Show Concurrent Decode for workloads with at least two concurrent requests |
| ← / → | Browse older and newer runs |
| N | Start a new benchmark |
| Q | Return to the command prompt |

## Run a benchmark

1. Press **N** in the viewer.
2. Enter your running inference server's IP. A bare IP uses HTTP port **8000**. For a different port, enter `host:port`. For HTTPS or a gateway, paste the full base URL.
3. Press **Enter** to run all eight workloads or choose one by number. SpeedBench shows warmup and measurement progress, then opens the results in the terminal.

The first benchmark downloads a small public data pack to `.speedbench/nvidia.jsonl` and reuses it on later runs. With default counts, the full suite sends 8 warmups and 24 measured requests. Each workload gets one warmup followed by three measurements. The default input target is 1,024 tokens and the output limit is 128 tokens. A response that reaches the limit counts as a completed speed measurement, including reasoning tokens.

## Install the command

To make `speedbench` available outside the source directory, install it from the folder containing `pyproject.toml`.

```console
python -m pip install .
speedbench --help
```

Optional extras add JSON Schema validation and local token counting.

```console
python -m pip install ".[validation,tokenizer]"
```

## Command-line examples

These commands prompt for the server address. To supply it directly, put your IP after `run` or use `--url`. SpeedBench queries `GET /v1/models` and uses the first model ID. If discovery fails, pass the registered ID with `--model`. Set the `SPEEDBENCH_API_KEY` environment variable if the endpoint uses bearer authentication.

```console
speedbench run
speedbench run --workload all
speedbench run --workload code --max-output-tokens 256
speedbench run --workload math --warmup 0 --requests 5
```

### Endpoint compatibility

SpeedBench sends `POST /v1/chat/completions` with streaming and `stream_options.include_usage`. Omitting `--model` adds a single `GET /v1/models` for discovery. For a gateway with a custom prefix, supply the full URL ending in `/chat/completions`. SpeedBench preserves that prefix for both routes. If the gateway does not expose a model list, supply `--model` directly.

SpeedBench never reads server logs, monitoring endpoints or engine-reported speeds. The token counts returned in the stream determine which metrics are available.

- **Automatic mode** uses the selected model's `owned_by` field to request extra token counts and cache controls on recognized engines. Unknown owners and manual model IDs use the standard request fields.
- **Strict gateways** can use `speedbench run --engine openai` to disable automatic extensions. Leave `--exact-tg` off for standard requests.
- **Manual model IDs** can be paired with `--engine vllm`, `--engine sglang` or `--engine llama.cpp` if the endpoint accepts the corresponding options. All modes use the same measurement formulas.
- **Final usage only** still supports TTFT, Total and Input/TTFT when the required counts are present. To estimate Decode from streamed text, supply the model's local tokenizer with `--tokenizer tokenizer.json`. Without the first batch size or a tokenizer, Decode is `N/A`. Concurrent Decode always requires exact counts inside the overlap.

### Compare runs

The `run` command defaults to prose. To compare single-stream and concurrent throughput, choose new run directories and use the same endpoint for both runs. Press **Q** after each measurement to return to the shell.

```console
speedbench run --requests 12 --concurrency 1 --label C1 --out runs/c1
speedbench run --requests 12 --concurrency 4 --label C4 --out runs/c4
speedbench compare runs/c1 runs/c4
speedbench report runs/c4
```

`compare` flags differences in benchmark conditions, including concurrency. For cross-engine comparisons under the same load, use matching condition IDs and the same data pack. Record model revision, quantization, hardware, reasoning settings, and speculative decoding configuration alongside your results.

### Matching a llama-benchy run

Use the same input text, context depth, sampling settings, cache policy and output length on both clients. A book excerpt and a document-summary prompt can produce different speculative decoding rates at the same token length. To replay identical user messages, put them in a custom JSONL file with workload `prose` and omit the optional `context` field. For a depth-zero comparison with a 2,048-token prompt and 256 fixed output tokens, run the following command with your prepared file.

```console
speedbench run --prompt-file prompts.jsonl --input-tokens 2048 --max-output-tokens 256 --exact-tg --temperature server --cache-mode server --concurrency 1
```

`--temperature server` leaves sampling to the endpoint. `--exact-tg` requests `min_tokens` equal to the output cap and `ignore_eos=true`, as in [llama-benchy](https://github.com/eugr/llama-benchy#arguments). Check actual output counts and use a server that supports these extensions. The input target selects among complete prompts in a custom file. It does not add a system context or enforce a tokenizer-specific length.

### Concurrent Decode (tok/s)

```console
speedbench run --concurrency 2 --requests 6
```

This measures six requests in three pairs. Press **5** to view the combined token rate while every stream in a pair is producing output. The worker pool keeps filling free slots as usual. SpeedBench groups measured requests in submission order, up to `--concurrency` per round. Warmups stay outside the measurement. A final group of one contributes to Decode and Total only.

For each round, **S** is the latest first output and **E** is the earliest last output. SpeedBench sums the tokens received during **S < arrival ≤ E** across all requests and divides by **E − S** in seconds. For streams spanning 1–11 s and 3–9 s, a batch received at 3 s is excluded and a batch received at 9 s is included. If 12 tokens arrived in that window, the rate is 2 tok/s.

SpeedBench timestamps non-empty reasoning and answer events on one monotonic clock. It reads token IDs or differences between cumulative token counts in the response stream. The vLLM and SGLang options request continuous usage. The vLLM option also requests token IDs. The llama.cpp option requests per-event data for its cumulative token count. The clock and calculation are identical across engines. Concurrent Decode never assigns tokens based on text length, event count or a final usage total.

A failed request, missing in-window token count, or empty overlap makes the round unavailable. The display shows the unweighted mean of valid round rates and their sample standard deviation when at least two are valid. With no valid rounds the result is `N/A`. Older reports without event data also show `N/A` for this metric.

For concurrent workloads, `requests.jsonl` includes a round number and `output_events` with `received_s` relative to the start of the workload and `tokens` (null if unknown). `report.json` stores bounds, token totals, rates, and any exclusion reasons in `concurrent_decode_rounds`. The summary statistics are in `stats.concurrent_decode_tps`.

## Data used by each workload

The default pack uses English-language samples. The counts below describe one prepared pack. Upstream data and filtering may change them. Downloaded corpora and generated packs stay outside the source distribution.

| Workload | Input and generation task | Source | Samples |
| --- | --- | --- | ---: |
| `prose` | Explain a passage assembled from technical documents. Four source documents cover Holoscan, MDL, DevOps, and VR. | [NVIDIA Retrieval-Synthetic-NVDocs-v1, sample corpus](https://huggingface.co/datasets/nvidia/Retrieval-Synthetic-NVDocs-v1/tree/1c0d1856f3fb595b2dda98d4b61061fa6d782d51/sample_corpus/nv_pp_random) | 12 |
| `code` | Solve a programming problem in Python. We sample complete questions from the first 8 MiB of the first InfiniByte JSONL shard. | [NVIDIA Nemotron Competitive Programming v1, InfiniByte](https://huggingface.co/datasets/nvidia/Nemotron-Competitive-Programming-v1#infinibyte) | 187 |
| `json` | Generate a JSON object from a supplied instruction and schema. We select JSON tasks from the first 200 training rows and skip tool agents. The schema is part of the prompt. | [NVIDIA Nemotron RL Instruction Following Structured Outputs v2](https://huggingface.co/datasets/nvidia/Nemotron-RL-Instruction-Following-Structured-Outputs-v2) | 82 |
| `random` | Generate fresh sentences from examples shuffled with a fixed seed. The inputs are natural-language sentences. | [NVIDIA NVDocs](https://huggingface.co/datasets/nvidia/Retrieval-Synthetic-NVDocs-v1) | 12 |
| `literature` | Continue a Shakespeare excerpt with dialogue and stage directions. Each sample starts at a different position in the corpus. | [Shakespeare text distributed with NVIDIA AIPerf](https://github.com/ai-dynamo/aiperf/blob/main/ATTRIBUTIONS.md#shakespeare-complete-works) | 12 |
| `pattern` | Repeat the digit `7` separated by single spaces. A varied NVDocs passage supplies input context. The instruction tells the model to ignore that text. | SpeedBench instruction with [NVIDIA NVDocs](https://huggingface.co/datasets/nvidia/Retrieval-Synthetic-NVDocs-v1) context | 12 |
| `math` | Answer one complete math problem with a short justification. We sample distinct questions from the first 1 MiB of the training file. | [NVIDIA Nemotron RL OpenMathReasoning](https://huggingface.co/datasets/nvidia/Nemotron-RL-math-OpenMathReasoning) | 128 |
| `reasoning` | Solve a deduction puzzle. We filter the first 1 MiB of training records for knights and knaves, propositional logic, self-reference, syllogisms, and zebra puzzles. | [NVIDIA Nemotron RL ReasoningGym v1](https://huggingface.co/datasets/nvidia/Nemotron-RL-ReasoningGym-v1) | 23 |

NVIDIA Corporation identifies the five NVIDIA datasets above as [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). AIPerf lists the Shakespeare text as public domain. SpeedBench extracts questions, adds task instructions, and selects, rearranges, or shortens reference text as described above. Each prepared record includes a source identifier. The generator uses pinned revisions for NVDocs, InfiniByte, OpenMathReasoning, and ReasoningGym. For the live Structured Outputs viewer and AIPerf asset it records content hashes. Keep a copy of your prepared pack for exact replay.

### Data options

- `speedbench prepare-data` downloads or refreshes the default pack. `--out` on this command writes a JSONL file to a specific location. Use that file with `run --prompt-file`.
- `--dataset auto` is the default. When an older pack lacks a selected workload, SpeedBench reports the gap and uses offline demo samples for that workload. Run `prepare-data` to refresh the pack.
- `--dataset nvidia` requires all requested workloads in the prepared pack. Both `auto` and `nvidia` download the pack when missing. A download failure stops the run and leaves existing files intact.
- `--dataset demo` uses original English examples bundled with SpeedBench and skips dataset downloads. These cover short explanations, Python tasks, JSON generation, shuffled sentences, play scenes, the repeated digit, math questions, and logic puzzles.
- `--prompt-file` loads your own UTF-8 JSONL and skips dataset downloads. Every line needs a unique `id`, a supported `workload`, and a `prompt`. Optional keys are `context`, `schema`, and `source`. With `--workload all`, only workloads present in the file run.

```json
{"id":"example-1","workload":"pattern","prompt":"Repeat the digit 7 separated by single spaces. Output only the pattern."}
```

## Command reference

Run `speedbench run --help` for all choices. Flags can be combined unless they select conflicting data sources.

| Run option | Default | Effect |
| --- | --- | --- |
| `server` or `--url` | Prompt on new tests | Bare server IP, host and port, server root, `/v1` base, or full endpoint ending in `/chat/completions`. |
| `--model` | Auto-discover | Use a specific model ID and skip the model list request. |
| `--engine` | `auto` | Select standard request fields with `openai` or enable request extensions with `vllm`, `sglang` or `llama.cpp`. |
| `--workload` | `prose` | One workload from the data section or `all`. |
| `--input-tokens` | `1024` | Target prompt size. The benchmark preserves complete instructions and problems. |
| `--max-output-tokens` | `128` | Maximum tokens per response, including reasoning tokens the server counts. |
| `--exact-tg` | Off | Request fixed-length generation using `min_tokens` and `ignore_eos`. |
| `--requests` | `3` | Number of measured requests per workload. |
| `--warmup` | `1` | Warmup requests per workload. Set to `0` to skip. |
| `--concurrency` | `1` | Maximum simultaneous measured requests. Choose at least as many requests as concurrent streams. |
| `--temperature` | `0` | Sampling temperature from 0 to 2, or `server` to omit the override. |
| `--seed` | `42` | Controls local sample selection and tie-breaking. |
| `--cache-mode` | `auto` | Request prompt-cache isolation on recognized engines. Use `server` to benchmark the server's normal cache behavior. |
| `--timeout` | `120` | Request timeout in seconds. |
| `--dataset` | `auto` | Choose `auto`, `nvidia`, or `demo`. |
| `--prompt-file` | Unset | User JSONL, mutually exclusive with `--dataset`. |
| `--tokenizer` | Unset | Local `tokenizer.json` for sizing and token-count fallback. Requires the tokenizer extra. |
| `--label` | Unset | Public display label for the run. |
| `--out` | New directory under `runs/` | Choose an unused output directory. |
| `--format` | `console` | Print compact summaries or a `markdown` table. Also available on `report` and `compare`. |

## Reading a report

Use `speedbench` or `speedbench report` to browse local results. For a specific run, pass its directory or `report.json` to `speedbench report`. Redirecting output prints a static summary. Set `NO_COLOR` to disable terminal colors.

- **Thinking** shows the share of generated tokens the server classified as reasoning. SpeedBench divides the sum of reasoning tokens by the sum of completion tokens across successful measured requests. A reported zero shows as `0.0%`. Missing or inconsistent counts show as `N/A`. Older runs can recover this value from the accompanying `requests.jsonl`.
- **Decode** counts tokens received strictly after the first output timestamp through the last output timestamp. SpeedBench uses token IDs or cumulative token counts supplied with each output. For example, if the first batch contains 5 tokens and another 20 arrive over the following 0.25 seconds, Decode is 80 tok/s. **TPOT** is 12.5 ms per token in this example.
- **Estimated Decode and TPOT** use final usage minus a known first batch, or locally retokenized stream text if you supply a tokenizer. The terminal marks estimates with `~` and Markdown uses `≈`. The CSV field `decode_is_estimate` is `True` if any included rate is estimated, `False` for measured rates only and blank when unavailable. A single arrival time or an unknown first batch without a tokenizer yields `N/A`. The viewer flags historical one-token assumptions.
- **TTFT** measures request start to the first non-empty generated event, including streamed reasoning. **TTFO** records the first visible answer when one arrives. **E2E** ends at the last generated event. Empty events and the usage trailer do not extend E2E.
- **Prefill~ (Input/TTFT)** divides each request's input tokens by its time to first output in seconds. A request with 1,024 input tokens and a TTFT of 250 ms gives 4,096 tok/s. This client-side rate includes network delay, queueing, first-token generation and cache effects. Pure engine prefill time cannot be isolated from the stream. Missing counts or zero TTFT give `N/A`. The export field is `input_ttft_tps`. Older reports use the original per-request counts and TTFT when the matching `requests.jsonl` is available.
- **Prefix reuse** appears when the response includes cached input counts. Input/TTFT includes cached tokens. With `--cache-mode auto`, recognized vLLM and SGLang endpoints receive a distinct `cache_salt` per request. The llama.cpp mode sends `cache_prompt: false`. A server may ignore or reject these options. Use `--cache-mode server` to retain the server's usual behavior.
- **Total** divides all successfully generated tokens by the wall time of the measured workload. Warmups are excluded. Network errors and interrupted streams are recorded separately. JSON parsing, optional schema checks and pattern matching are diagnostics in the saved results. They do not change speed or request success.

Input length is a target. The selector uses a local tokenizer when supplied, otherwise a byte-and-word estimate. It keeps questions intact and fits separate reference text to the target. Short problems and chat templates can yield different input counts. Actual counts come from the server's usage data when available. If that is missing, a supplied tokenizer can estimate counts from the prompt and streamed text. Prompt selection can repeat once the distinct sample pool is exhausted.

Per-request summaries use the mean and sample standard deviation. Total is a single aggregate rate for each workload. Inspect `report.json` for settings and metric sources, `requests.jsonl` for individual samples, and `summary.csv` or `summary.md` for exports. A failed measured request returns a nonzero exit status.

## Sharing and development

The default data cache, run directories, environment files, and virtual environments are ignored by Git. New reports omit the endpoint URL, API key, prompt text, and generated text. Model names, custom labels, sample IDs, and run times may identify your test. Review those fields before sharing. Older reports may contain the endpoint address.

Run the local test suite from the project directory.

```console
python -m unittest discover -s tests -v
```
