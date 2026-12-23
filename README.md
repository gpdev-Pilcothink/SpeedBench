**English** · [한국어](README.ko.md)　|　[Usage](docs/usage.md) · [Sampling & metrics](docs/README.md)

![SpeedBench](docs/assets/speedbench.png)

# SpeedBench

How long do you wait for the first token? How fast does the answer continue? SpeedBench gives people tuning models and inference engines a shared way to measure both. Use the terminal viewer or run the same tests from an AI agent or script.

Works with OpenAI-compatible streaming Chat Completions endpoints, including vLLM, SGLang and llama.cpp.

> [!WARNING]
> **At 16,384 context tokens or more, the full eight-workload Standard suite can take a very long time.** For long-context Prefill and Decode speed, **use Hard mode**. With the defaults, Standard runs 24 measured requests across eight workloads. Hard runs three on a single mixed workload. Both also perform warmups.

**Use Standard to compare Decode by workload.** We recommend running each workload twice, with Thinking enabled and disabled on the server. Check the Thinking share alongside Decode. Reasoning can consume the entire 128-token output budget before a visible answer appears. [How to compare paired runs](docs/usage.md#thinking).

## Windows executable

Put `SpeedBench.exe` in a writable folder and double-click it. Press **N** and enter your server address. Python is optional. To run all workloads and save an image from CMD, use

```console
.\SpeedBench.exe run --workload all --png
```

With `--png`, CMD saves `runs/RUN_ID/summary.png` beside the EXE and opens the same interactive chart. Press **1–4** to switch metrics. Fixed Checks and overall averages stay at the bottom. [Folder layout and Windows usage](docs/usage.md#windows)

## Install with Python

Download or clone this repository, open a terminal in the project directory and use Python 3.10 or later.

```console
python -m pip install .
speedbench
```

## Run a benchmark

1. Press **N** and enter the endpoint. A bare IP uses port 8000. SpeedBench discovers the model automatically.
2. Press **Enter** for all eight Standard workloads, select one by number, or press **H** for Hard.
3. Accept 2,048 input tokens or enter a length. For concurrency, accept 1 or enter levels such as `1 2 4`.
4. Press **Enter** to run 12 fixed answer checks first, or **N** to skip them.
5. Use **↑ ↓** to select results, **1–4** to switch metrics, **5–6** for concurrent rates, **P** to export a PNG and **Q** to exit. The footer shows all-workload averages for each concurrency level.

Press **Ctrl+C** during a run to save a short summary of completed results and exit. Add `--png` for a partial image, or export the latest saved result later with `SpeedBench.exe report --png`. An interruption before any result leaves no new report.

**Fixed Checks are on by default.** SpeedBench starts with the same 12 questions before preparing the speed workloads. The console and PNG show MMLU-Redux 2.0 out of 3, ARC-Challenge out of 3, GSM8K out of 6 and a total out of 12. **0–5 Danger · 6–9 Warning · 10–12 Pass.** An incomplete run stays gray. Use `--skip-checks` to omit the checks and their report section. This [quick check](docs/usage.md#checks) can flag changes after quantization. It cannot identify their cause.

## Offline and isolated networks

**Complete Standard all and Hard once with Fixed Checks enabled while online. Subsequent runs can use an internal LLM server without internet access.** To prepare the eight workload sources, four languages and 12 fixed questions without benchmarking, run this single command while connected.

```console
.\SpeedBench.exe prepare-data --hard
```

Keep the same application version and `.speedbench/sources/` together. Changing the input length or seed reuses the sources. The first speed-data transfer is bounded at about 1.06 GB for Standard all or 1.08 GB for Hard. Both modes share the same originals. [Moving the cache and limitations](docs/usage.md#data)

**Why JSON uses a full download.** The [Hugging Face rows API](https://huggingface.co/docs/dataset-viewer/en/rows) returns at most 100 rows per request. Waiting for each page caused long delays and occasional HTTP 503 errors. SpeedBench now downloads and verifies [one direct-generation Parquet file](https://huggingface.co/datasets/nvidia/Nemotron-RL-Instruction-Following-Structured-Outputs-v2/tree/269b4e6f148fbd302b76eadca87ecd6f9ad6a507/direct_generation) on first use (197.88 MB). Literature also uses its whole file (5.02 MB). The other six workloads fetch selected ranges.

If the first preparation runs low on memory, add [`--lowram`](docs/usage.md#data). SpeedBench keeps originals and indexes. It deletes temporary samples after each Standard workload or at the end of Hard.

Opening saved results needs no server. Use `--dataset demo --skip-checks` to avoid public data downloads. [Input sizing](docs/README.md#standard) and answer checks can incur extra API charges.

**Context limit** · 1M means 1,048,576 tokens including maximum output. With a 128-token output cap, Standard accepts up to 1,048,448 input tokens. Hard reserves another 1,024 tokens for chat formatting and accepts up to 1,047,424. Your model may support less.

**2,048 is the default input length.** Set `--input-tokens` to change it. Standard counts the tags and task instruction in that budget. [See how partial and oversized passages fit](docs/README.md#input-fit).

<a name="licenses"></a>

## Dataset licenses and commercial use

> [!IMPORTANT]
> **All three Fixed Checks datasets permit commercial use under their respective licenses.** Follow the conditions that apply to each source when sharing questions, excerpts or adaptations. These terms cover the datasets. The software, model, hosting service and other inputs have their own terms.

| Fixed Checks source | License | When sharing the material |
| --- | --- | --- |
| [MMLU-Redux 2.0 · Edinburgh DAWG](https://huggingface.co/datasets/edinburgh-dawg/mmlu-redux-2.0) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | Credit the creators, link the source and license, preserve notices and identify changes. |
| [ARC-Challenge · AI2](https://huggingface.co/datasets/allenai/ai2_arc) | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) | Give attribution and indicate changes. Share adaptations under the same or a compatible license. |
| [GSM8K · OpenAI](https://huggingface.co/datasets/openai/gsm8k) | [MIT](https://github.com/openai/grade-school-math/blob/master/LICENSE) | Retain the OpenAI copyright and permission notice in copies or substantial portions. |

SpeedBench retrieves the selected rows at runtime, formats the questions and omits the answer keys from prompts. The shared PNG shows scores and timing without reproducing the questions. [Exact rows and scoring](docs/README.md#checks)

**Multilingual data in Hard** · The downloaded windows from NVIDIA's mixed-license datasets may contain CC BY-SA or other records. **Only records explicitly marked [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) enter the multilingual speed prompts.** The filter checks both the row and its metadata before sampling. Literature and the 12 fixed questions have their own sources and terms. [Sources and attribution](docs/README.md#sources)

## Examples

<details>
<summary>Show commands for Standard, Hard and automation</summary>

Run all Standard workloads. Each measurement uses 2,048 input tokens by default and allows up to 128 output tokens.

```console
speedbench run --workload all
```

Run three rounds at each of C1, C2 and C4 for code. This measures 3, 6 and 12 requests respectively and exports one comparison PNG.

```console
speedbench run --workload code --requests 3 --concurrency 1 2 4 --png
```

Measure a long mixed input in Hard mode and skip the answer checks. The local target of 130,944 input tokens and output cap of 128 add up to 131,072. Leave room for server formatting.

```console
speedbench run --hard --input-tokens 130944 --max-output-tokens 128 --concurrency 2 --skip-checks --png
```

For unattended runs, replace `ENDPOINT` with the API base URL.

```console
speedbench run --url ENDPOINT --workload all --format markdown
```

</details>

[All options](docs/usage.md#options) · [Data sources](docs/README.md#sources) · [Standard sampling diagram](docs/README.md#standard) · [Hard sampling diagram](docs/README.md#hard) · [Metric formulas](docs/README.md#prefill)

<a name="examples"></a>

## Example results

[한국어](README.ko.md#examples)

**The values below are simulated.** The PNG reports and the CLI illustrate separate example runs. Only the Standard report is expanded by default.

### Standard · eight workloads

Each row shows one workload. The three task scores appear once above the average Decode and Prefill rates.

![Example model · Standard at C1 with eight workloads and illustrative answer scores](docs/assets/example-standard.png)

<details>
<summary>PNG · Hard at concurrency 1, 2 and 4</summary>

C1, C2 and C4 share a single report. Each level has separate averages. Use `--skip-checks` to omit the fixed question section from either report.

![Example model · Hard at C1, C2 and C4 with illustrative per-request and concurrent rates](docs/assets/example-hard.png)

</details>

<details>
<summary>CLI · All 12 fixed checks and eight workload results</summary>

![Fixed question results and speed summary](docs/assets/cli/example-cli-evaluation.png)

</details>

<details>
<summary>CLI · Standard at C1 · keys 1–4</summary>

**1 · Decode**

![Example model · Standard · Decode](docs/assets/cli/example-cli-standard-1-decode.png)

**2 · Prefill**

![Example model · Standard · Prefill](docs/assets/cli/example-cli-standard-2-prefill.png)

**3 · TTFT**

![Example model · Standard · TTFT](docs/assets/cli/example-cli-standard-3-ttft.png)

**4 · Total**

![Example model · Standard · Total](docs/assets/cli/example-cli-standard-4-total.png)

</details>

<details>
<summary>CLI · Standard at C2 · keys 5–6</summary>

**5 · Concurrent Decode**

![Example model · Standard · Concurrent Decode](docs/assets/cli/example-cli-standard-5-concurrent-decode.png)

**6 · Concurrent Prefill**

![Example model · Standard · Concurrent Prefill](docs/assets/cli/example-cli-standard-6-concurrent-prefill.png)

</details>

<details>
<summary>CLI · Hard at C1, C2 and C4 · keys 1–4</summary>

**1 · Decode**

![Example model · Hard · Decode](docs/assets/cli/example-cli-hard-1-decode.png)

**2 · Prefill**

![Example model · Hard · Prefill](docs/assets/cli/example-cli-hard-2-prefill.png)

**3 · TTFT**

![Example model · Hard · TTFT](docs/assets/cli/example-cli-hard-3-ttft.png)

**4 · Total**

![Example model · Hard · Total](docs/assets/cli/example-cli-hard-4-total.png)

</details>

<details>
<summary>CLI · Hard · Concurrent Decode and Concurrent Prefill</summary>

**5 · Concurrent Decode**

![Example model · Hard · Concurrent Decode](docs/assets/cli/example-cli-hard-5-concurrent-decode.png)

**6 · Concurrent Prefill**

![Example model · Hard · Concurrent Prefill](docs/assets/cli/example-cli-hard-6-concurrent-prefill.png)

</details>
