**English** · [한국어](README.ko.md)　|　[SpeedBench](../../README.md) · [Sources](DATASETS.md) · [Scoring](METHODOLOGY.md) · [Licenses](LICENSES.md) · [Changes](CHANGELOG.md)

# Quality v1.0.1

**v1.0.1 is the default question bank.** Use `SpeedBench.exe quality --version 1 --png` to repeat a v1 assessment.

> [!IMPORTANT]
> The largest Extreme body uses 61,932 tokens under o200k_base. With the default 8,192-token output budget, that is 70,124 tokens before chat formatting. A server with a 65,536-token limit may reject this request.

Use the same ten domains to compare models, quantization or inference settings. Speed tests and the 12 Fixed Checks still run separately under `run`. Speed's `run --hard` uses a mixed prompt. Quality's Hard level runs 100 fixed tasks. See [item selection and validation](METHODOLOGY.md#tiers).

## Start

Download [SpeedBench.exe for Windows x64](https://github.com/gpdev-Pilcothink/SpeedBench/releases/download/v1.0.1/SpeedBench.exe) and put it in a writable folder. Open it and press **E** to choose the level, tool protocol, question concurrency and server. For Python, use Python 3.11 or later on a platform with Monty 1.7.0 wheels, run `python -m pip install .` in the project folder and substitute `speedbench` for `SpeedBench.exe` below.

~~~console
SpeedBench.exe quality --png
SpeedBench.exe quality --difficulty very-hard --concurrency 4 --png
SpeedBench.exe quality --difficulty extreme --concurrency 10 --png
~~~

Omit the server to enter it in the terminal. For automation supply a server immediately after `quality` or use `--url`. A bare IP uses port 8000. Set `SPEEDBENCH_API_KEY` in the environment if the endpoint requires authentication.

| Level | Items | Per domain | Composition | Color |
| --- | ---: | ---: | --- | --- |
| Hard | 100 | 10 | Items 1–100 | Orange |
| Very Hard | 150 | 15 | Hard + 50 | Red |
| Extreme | 180 | 18 | Very Hard + 30 | Purple |

Every run covers all domains in fixed order. Larger levels have exactly the same prefix as smaller levels in the same version. There is no sampling or domain selection. Long inputs and multiple tool turns can make an evaluation much more expensive than the item count suggests.

## Concurrent questions

`--concurrency 4` keeps up to four items active. As soon as one finishes the next question starts. If only three questions remain and two are already active, the client starts just one more. A value of `1000` is capped at 100 for Hard, 150 for Very Hard and 180 for Extreme. Each question runs once.

`Completed` counts finished items. `Active` counts in-flight items. The report label `C4` shows the concurrency cap. Actual server parallelism depends on server settings and memory. Reports without a concurrency field are read as `C1`. Compare results at the same concurrency.

## Options

| Option | Default | Effect |
| --- | --- | --- |
| `--version` | `1.0.1` | Question bank version. Use `SpeedBench.exe --version` for the application version. |
| `--difficulty` | `hard` | Also accepts `very-hard` and `extreme`. |
| `--concurrency` | `1` | One positive integer bounding the number of simultaneous questions. |
| `--model` | Discover | Select the first model from `/v1/models` or stop on discovery failure. An explicit ID bypasses discovery. |
| `--temperature` | `server` | Omitted from requests by default. An override must be between 0 and 2. |
| `--tool-mode` | `native` | OpenAI tool calls. Choose `json` for text-only servers. |
| `--max-output-tokens` | `8192` | Maximum output per model turn. Reasoning may consume this budget. |
| `--timeout` | `3600` | Total seconds allowed for model calls across all turns of one question. |
| `--png` | Off | Save `summary.png` alongside the report. |
| `--format` | `console` | `markdown` and `json` write the aggregate to stdout. Progress goes to stderr. |
| `--out` | `runs/RUN_ID` | Choose a new directory. Existing runs are preserved. |

## Endpoint and context

- Quality uses OpenAI-compatible `/v1/chat/completions`. The question bank and coding worker ship with the EXE. It needs no dataset downloads, judge model, engine logs or tokenization API. On an isolated network you still need a reachable inference endpoint.
- Native Function Calling, Agentic Reasoning and Terminal require `tools` and streamed `tool_calls`. On text-only endpoints use `--tool-mode json` for the whole suite. SpeedBench never switches protocols mid-run. Compare each protocol separately.
- Inputs are sent in full. With o200k_base, the largest single task bodies are approximately 13,781 tokens for Hard, 29,720 for Very Hard and 61,932 for Extreme. Allow extra context for the chat template, tool declarations, conversation history and output budget. These values depend on the tokenizer and do not establish a minimum server context.
- Insufficient context can trigger HTTP errors. Shrinking the output budget can truncate reasoning before a final answer. Keep the settings consistent across comparisons.

## Save and share

Results live in `runs/RUN_ID/` beside the EXE or under the Python working directory. Use **← →** to browse history and **P** to save an image. **Ctrl+C** preserves finished items. If none finished, no new report is written.

~~~console
SpeedBench.exe report --png
SpeedBench.exe report --all --png
~~~

`report --png` exports the latest run. Pass the saved directory after `report` to select one. Use `compare` followed by two saved directories to compare complete evaluations with the same bank and settings. Exit status is 0 for a complete run, 1 for an error or unavailable items, and 130 for an interruption.

| File | Contents |
| --- | --- |
| `report.json` | Display model, pack digest, settings, elapsed time, overall accuracy (`accuracy_percent`), totals and errors |
| `summary.md` | Shareable summary |
| `quality-titles.txt` | Item numbers, domains and titles only |
| `summary.png` | Optional overall accuracy, correct count and settings for the selected level |

The console, PNG and reports show one overall rate. This also applies to viewing or exporting older results. Interrupted runs and runs with unavailable items display `INCOMPLETE` with `accuracy_percent` set to `null`. Malformed model answers count as incorrect. See [scoring and difficulty](METHODOLOGY.md).

The client omits per-item verdicts, prompt text, responses, reasoning, tool transcripts, API credentials and server addresses from saved results. Check the model's display name before sharing. The inference server receives prompts and has its own retention policy. Binary compression reduces incidental text harvesting. It cannot prevent extraction or training contamination.
