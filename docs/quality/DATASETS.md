**English** · [한국어](DATASETS.ko.md)　|　[Usage](README.md) · [Scoring](METHODOLOGY.md) · [Licenses](LICENSES.md)

# Quality v1.0.1 provenance

The fixed bank has **90 public-source items, 18 composites and 72 originals**. Each domain contributes ten Hard items, five Very Hard additions and three Extreme additions. Items receive their level before the domains are interleaved. No runtime sampling is used.

The [attribution manifest](../../speedbench/quality/NOTICES.txt) records source revisions, filenames, selected row IDs, changes and licenses. Lists follow within-domain order. See [difficulty evidence](METHODOLOGY.md#tiers) for the selection procedures.

## 90 public-source items

| Domain | Hard · 10 | Very Hard +5 and Extreme +3 |
| --- | --- | --- |
| Mathematics | Text-only calculus, series and optimization from [Toloka U-MATH](https://huggingface.co/datasets/toloka/u-math) | Integer-answer problems from [ByteDance Seed BeyondAIME](https://huggingface.co/datasets/ByteDance-Seed/BeyondAIME), covering inequalities, analysis, counting and optimization |
| Science | Mechanics, electromagnetism, optics and thermal physics from [Eureka-Lab PHYBench](https://huggingface.co/datasets/Eureka-Lab/PHYBench) | Numerical, figure-free physics qualifying exam questions from [Yale PHYSICS-Verified](https://huggingface.co/datasets/yale-nlp/physics-verified) |
| Logical Reasoning | [BBEH](https://huggingface.co/datasets/BBEH/bbeh) date arithmetic, truth, schedules, properties, counting and position puzzles | Subsets selected by the number of steps or relations within a task type. No overlap with the instruction items |
| Abstract Reasoning | [ARC-AGI-2 public evaluation data mirrored by Ardea](https://huggingface.co/datasets/Ardea/arc_agi_v2) | Same 18 grids as v1, checked against the [human experiment](https://huggingface.co/datasets/arcprize/arc_agi_2_human_testing) and [another data mirror](https://huggingface.co/datasets/eturok/ARC-AGI-2) |
| Coding | Ten [HumanEval+](https://huggingface.co/datasets/evalplus/humanevalplus) functions with 64 fixed inputs each | Eight Codeforces tasks from the [DeepMind CodeContests](https://huggingface.co/datasets/deepmind/code_contests) test split with 32 checked input/output pairs each |

Where needed, a submission contract specifies units, notation or a function signature. The package excludes third-party benchmark runners, contestant solutions and leaderboard scores.

## 18 composite instruction tasks

The [Google IFEval](https://huggingface.co/datasets/google/IFEval) constraint families are applied to a disjoint set of 18 [BBEH](https://huggingface.co/datasets/BBEH/bbeh) tasks. The original content and answer order are retained. SpeedBench replaces the output contract. Eight tasks involve word sorting, five involve relationships, two involve dates and three involve truth statements.

Titles, bullets, emphasis, brackets, ending text, letter case, commas and quotation marks are examples of constraint types. SpeedBench chooses positions, counts and literals. Results belong to SpeedBench and should not be attributed to the official IFEval or BBEH evaluation.

## 72 original items

| Domain | Reference dataset for the skill | Authored for SpeedBench |
| --- | --- | --- |
| Long Context | [OpenAI MRCR](https://huggingface.co/datasets/openai/mrcr) | Resolve linked records, revisions and revoked IDs, join ledgers and sort results amid similar entries |
| Function Calling | [Berkeley BFCL](https://huggingface.co/datasets/gorilla-llm/Berkeley-Function-Calling-Leaderboard) | Lookups and writes, joint resource optimization, receipt verification and recovery after allocation offers are withdrawn |
| Agentic Reasoning | [Scale AI MCP-Atlas](https://huggingface.co/datasets/ScaleAI/MCP-Atlas) | Reserve, commit, cancel and replan under inventory and budget constraints |
| Terminal | [Terminal-Bench 2.0 task data](https://huggingface.co/datasets/harborframework/terminal-bench-2.0) | Merge, aggregate, migrate and reconcile virtual files against authorization and exclusion lists |

Only the target abilities were used from the four references. No task text, tool implementation, grader, solution or OS image from them is included. AI assisted authoring and verification. See [validation and limitations](METHODOLOGY.md#verification).

## Repeating v1

`quality --version 1` preserves the original 180 items, grading path and bank digest. It uses 18 items each from U-MATH, PHYBench, BBEH, ARC-AGI-2, [OpenAI HumanEval](https://huggingface.co/datasets/openai/openai_humaneval) and Google IFEval, plus 72 original items. Old reports retain their original scores. Do not include questions or answers in training data.
