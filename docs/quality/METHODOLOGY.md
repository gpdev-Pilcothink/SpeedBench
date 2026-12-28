**English** · [한국어](METHODOLOGY.ko.md)　|　[Usage](README.md) · [Sources](DATASETS.md) · [Terms](LICENSES.md)

# Quality v1.0.1 scoring

## Scores and comparisons

One item is worth one point. Each round visits all ten domains in the same order. Items share no conversation or tool state. Hard contributes the first 100 items, Very Hard adds 50 and Extreme adds 30.

- Completed accuracy is `100 × correct / planned`. Reports show one overall percentage rounded to one decimal place. Extreme uses all 180 items, including the final 30.
- Wrong answers, invalid formats and exhausted tool budgets score zero. A complete answer received at the output limit can still pass. The grader excludes separate reasoning fields and inline `<think>…</think>` blocks.
- HTTP errors, connection failures, timeouts, malformed streams and coding worker failures are `unavailable`. Authentication and routing errors (401, 403, 404) stop a run if nothing has been graded.
- Incomplete results show progress, correct counts and errors only. Interrupted and incompatible runs cannot be compared with `compare`.
- `compare` requires identical pack SHA-256, level, effective concurrency, tool protocol, temperature, response cap and timeout. Check the server's temperature, thinking settings, quantization and chat template separately. Two server-default requests may use different configurations.

## Question concurrency

For `N` items the active cap is `P = min(requested concurrency, N)`. With `D` finished items and `A` active ones, the client starts `min(P, N − D) − A` new items. Finished items include unavailable questions. Failed items are never resubmitted.

The client dispatches items in fixed order. Each item has a private conversation with sequential tool turns and independent virtual state. The local coding worker checks submissions in isolated sessions one at a time. A single coordinator aggregates results and saves completed titles in original number order even on interruption.

## Graders

1. **Mathematics** — U-MATH uses a restricted expression parser and a tolerance of `max(1e-8, 1e-5 × max(|answer|, |reference|))`. BeyondAIME requires one decimal integer.
2. **Science** — PHYBench variable expressions must agree at nine fixed substitutions. These checks cannot prove symbolic equivalence. PHYSICS-Verified accepts a single number or ordered JSON numeric array in the requested units. For nonzero reference values the bound is the larger of 1% of the reference magnitude and half its last significant unit. An exact zero requires zero. No shared absolute floor is applied to tiny quantities.
3. **Logical Reasoning** — Compare comma-separated atoms in order, ignoring surrounding whitespace, letter case and one outer pair of square brackets.
4. **Abstract Reasoning and Long Context** — Parse one JSON array. Types, structure, order and values must all match. Multiple grids must all be correct.
5. **Coding** — Monty 1.7.0 runs candidate code in a separate worker using a fresh session per input. HumanEval+ requires matching return values and types. For CodeContests, `solve(data)` receives standard input as a single string and returns the standard output string. Compare output tokens in order after splitting whitespace. An item passes only when all its assigned cases pass. There are 896 cases. No mounts or external functions are supplied. Each execution feed has a one-second limit, a 16 MiB budget, recursion depth 128 and a restricted standard library. Some otherwise valid Python programs may fail. Tests on a fixed input subset cannot establish performance on the largest contest inputs.
6. **Instruction Following** — Require the BBEH answer words in order and all the requested presentation rules. Tasks combine exact titles, bullets, emphasis or bracket positions, endings, case, quotation marks and comma handling. A code fence or extra explanation fails. Equivalent spacing and line splits are accepted when the specified rules permit them.
7. **Function Calling** — Check required reads, types and requested mutations. Independent changes in the same stage can be reordered. Advanced tasks require joint optimization and passing receipts or approval references between calls. Extreme includes withdrawal of offers, release of a hold and reallocation under a revised constraint.
8. **Agentic Reasoning** — Reach the stock goal within budget and leave no open ticket. Cancel and replan after disruptions. A cheap substitution without a required audit badge fails the final state check. Alternative valid routes are accepted.
9. **Terminal** — An in-memory shell compares the full file tree, including unchanged files, ignoring one final newline per file. Upper levels add allowlist intersections, exclusion checks, preservation and audit records. Commands have no connection to the host shell or user files.

## Interaction limits

Function Calling allows 16 turns, Agentic Reasoning 32 and Terminal 18. Up to 12 calls per turn are applied in response order. Evaluation ends when the goal is reached. Wire data is bounded to 8 MiB per response and tool conversation history to 524,288 characters. Native and JSON protocols use the same virtual state with different message formats.

<a name="tiers"></a>

## Selection criteria

Each item receives its tier before a quota check and interleaving. The columns describe only the items introduced at that level.

| Criterion | Hard 100 | Very Hard +50 | Extreme +30 |
| --- | --- | --- | --- |
| Mathematics | University-level | Inequalities, analysis, counting | Discrete optimization and a quadratic bound |
| Science | PHYBench | 2–3 of 8 reference models correct | 0–1 of 8 correct |
| Logic | Steps, relationships and participants per task family | Larger constraint sets | 79 claims, 110 first-person count phrases or 146 clues |
| Abstract Reasoning | Human record success ≥60% | 43% to under 60% | Under 43% |
| Coding | 64 HumanEval+ cases per task | Codeforces rating 1,800–2,100 | Rating 2,400–2,600 |
| Instruction Following | Content + 3 rules | Content + 5 rules | Content + 7 rules |
| Long Context prompt (o200k_base) | 8,221–13,781 tokens | 21,793–29,720 tokens | 44,814–61,932 tokens |
| Required function calls | 5–6 | 6–8 | 10–12 |
| Configured agent disruptions | 0–1 | 2 | 4 |
| Terminal | Transform and aggregate | Authorization checks and audit trail | Reconciliation, exclusions and snapshots |

For physics, 170 figure-free numerical test tasks had complete [published judgments](https://huggingface.co/datasets/yale-nlp/physics-verified-model-outputs) for eight models. A model counts as correct only if it passed all subanswers. The [notices](../../speedbench/quality/NOTICES.txt) list models and revisions. Judge noise and panel selection can affect this estimate. ARC uses the fraction of public human task records with at least one correct submission.

<a name="verification"></a>

## Validation and limits

- The 18 underlying instruction answers were independently recomputed. Checks included valid alternatives, changed content and 76 responses each breaking one rule in isolation.
- Competitive coding inputs were checked against the task constraints and a separate solution. Long documents were parsed again after generation. Tool tasks were replayed with successful and incomplete traces.
- No multi-model calibration or independent expert review covers the whole bank. The target pass-rate bands of 50–80%, 20–50% and 0–20% and the high-expertise targets of at least 25 of 50 and 24 of 30 added items remain goals. They have not been demonstrated and do not certify an academic level.
- Legacy v1 preserves its original presentation-only IFEval checks and 283 coding cases. Compare runs at the same version and level. Subset scores cannot be converted to official benchmark results.
- Public questions may already be in training data. Binary distribution does not prevent extraction or contamination.

<a name="complexity"></a>

## Worst-case time and space

Let `B` be compressed bytes, `N` items, `S` maximum item size, `L` response length, `T` turns, `H` maximum conversation length, `A` tool calls, `F` virtual files and `V` total virtual file characters. Costs are client-side, excluding inference and network wait.

| Stage | Time bound | Extra space |
| --- | --- | --- |
| SHA-256 and ZIP index | `O(B + N)` | `O(N)` and a fixed read buffer |
| Decompression and parsing | `O(N × S)` | `O(P × S)` plus `O(N)` titles |
| Wait, refill and sort completed titles | `O((N + W) × P log(P + 1) + N log N)` | `O(P + N)` |
| Serialize turns and assemble stream | `O(T × H²)` | `O(H)` |
| Bounded expressions, sequences and grids | `O(L + S)` | `O(L + S)` |
| Answer and presentation checks (at most seven rules) | `O(L²)` | `O(L)` |
| K coding checks | `O(K × (L + C))` | `O(L + M)` |
| Function and agent lookups and transitions | `O(A × S²)` | `O(S + H)` |
| C virtual shell commands | `O(C × (V² + F²))` | `O(V + F)` |
| Aggregation, title log and PNG | `O(N + W × Himg)` | `O(N + W × Himg)` |

In the scheduling row `W` counts timed waits with no completion. Conversation and grading rows are per item. Active conversation histories occupy up to `O(P × H)` space. In the coding row `C` and `M` denote bounded execution work and memory per check. The shell counts commands across pipelines. Bounds for string search and stream buffer concatenation are conservative. `W` and `Himg` in the PNG row are the rendered pixel dimensions.
