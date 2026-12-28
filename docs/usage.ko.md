<a name="top"></a>

[처음으로](../README.ko.md) · [데이터 추출과 측정 원리](README.ko.md)　|　[English](usage.md) · **한국어**

# SpeedBench 사용법

독립적인 100·150·180문항 평가는 [Quality 사용법](quality/README.ko.md)을 참고하세요.

[Windows EXE](#windows) · [시작하기](#start) · [회차와 동시성](#rounds) · [Thinking 비교](#thinking) · [입력 데이터](#data) · [정답 검사](#checks) · [자동화](#automation) · [결과](#results) · [전체 옵션](#options)

> [!WARNING]
> **컨텍스트가 16,384토큰 이상이면 Standard 8개 분야 전체 측정에 매우 오랜 시간이 걸릴 수 있습니다.** 장문 프리필과 디코딩 속도 확인이 목적이라면 **Hard를 강력히 권장합니다.** Standard는 분야마다 준비 단계와 전체 길이의 측정을 반복합니다.

<a name="windows"></a>

## Windows EXE 실행

[Windows x64용 SpeedBench.exe 다운로드](https://github.com/gpdev-Pilcothink/SpeedBench/releases/download/v1.0.1/SpeedBench.exe) · [SHA-256 체크섬](https://github.com/gpdev-Pilcothink/SpeedBench/releases/download/v1.0.1/SpeedBench.exe.sha256) · [v1.0.1 릴리스 노트](https://github.com/gpdev-Pilcothink/SpeedBench/releases/tag/v1.0.1)

[English](usage.md#windows) · [위로](#top)

Windows x64용 단일 `SpeedBench.exe`에는 Python, 토크나이저 라이브러리, PNG 생성기와 글꼴이 포함됩니다. 쓰기 가능한 폴더에 두고 더블클릭한 다음 속도 측정은 **N**, [품질 평가](quality/README.ko.md)는 **E**를 누르세요. 아래 CMD 예시는 각각 결과 보기, 전체 측정과 PNG 저장, 폐쇄망 준비를 실행합니다.

```console
.\SpeedBench.exe
.\SpeedBench.exe run --workload all --png
.\SpeedBench.exe prepare-data --hard
```

처음 열면 저장된 결과만 찾습니다. 속도 측정 시 필요에 따라 실행 파일 옆에 다음 폴더를 만듭니다. `checks.csv`는 검사 시, `summary.png`는 `--png`나 **P**로 내보낼 때만 생깁니다.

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

`--version`으로 버전을, 단일 실행 파일의 `--licenses`로 구성 요소의 고지를 볼 수 있습니다. 서명되지 않은 실행 파일에는 [SmartScreen 경고](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/smartscreen-reputation)가 표시될 수 있습니다. 배포 출처와 파일 해시를 확인하고 일반 사용자 권한으로 실행하세요.

<a name="start"></a>

## 연결과 모드 선택

[English](usage.md#start) · [위로](#top)

프로젝트 폴더에서 `python -m pip install .`로 설치합니다. JSON 스키마 검사까지 하려면 `python -m pip install ".[validation]"`을 사용하세요. Windows 실행 파일은 프로젝트 가상환경이 있으면 우선 사용합니다. `python -m speedbench`로도 실행할 수 있습니다.

`speedbench`로 저장 결과를 열거나 **N**으로 새 테스트를 시작합니다. 서버 주소, 분야, 입력 길이, 동시성을 순서대로 입력하세요. 고정 문항 검사 단계에서는 **Enter**로 진행하거나 **N**으로 생략합니다. IP만 적으면 HTTP 8000 포트를 사용합니다. 호스트와 포트, API 기본 URL, Chat Completions 전체 URL도 지원합니다. 인증이 필요하면 환경 변수 `SPEEDBENCH_API_KEY`를 설정하세요. `GET /v1/models`의 첫 번째 모델을 자동 선택합니다. 조회에 실패하면 `--model MODEL_ID`로 직접 지정하세요.

**Standard**는 분야별 디코딩 비교가 목적입니다. 명령어의 기본 분야는 산문입니다. `all`을 지정하면 8개 분야를 개별 측정합니다. 서버가 보고한 실제 입력 수에 템플릿과 지시문까지 포함해 검증하며, 최대 출력은 256토큰입니다.

```console
speedbench run --workload all
speedbench run --workload all --temperature 0
```

**Hard**는 8개 작업 분야와 4개 언어의 공개 자료를 섞어 하나의 작업으로 측정합니다. 입력 길이는 로컬 기준입니다. 장문에는 모델과 일치하는 토크나이저를 지정하고 결과의 실제 입력 길이를 확인하세요. 서버의 템플릿이 토큰을 추가할 수 있습니다. SpeedBench에서 **1M은 1,048,576토큰**입니다. Standard는 입력에 채팅 양식을 포함합니다. Hard는 양식을 위해 1,024토큰을 추가 확보합니다. 서버 한도는 이보다 낮을 수 있습니다.

| 모드 | 다운로드 전 확인하는 합계 | 출력 256일 때 최대 입력 |
| --- | --- | ---: |
| Standard | `입력 + 최대 출력 ≤ 1,048,576` | 1,048,320 |
| Hard | `입력 + 최대 출력 + 1,024 ≤ 1,048,576` | 1,047,296 |

명령어 실행, 대화형 메뉴, `prepare-data`에 모두 적용됩니다. 1,024토큰은 여유분이며 실제 토큰 수는 서버에 따라 다릅니다. 서버가 보고한 입력에 최대 출력 또는 실제 출력을 더해 1M을 넘으면 해당 요청을 실패로 기록하고 속도 집계에서 제외합니다.

```console
speedbench run --hard --input-tokens 130816 --max-output-tokens 256 --concurrency 2 --png
```

<a name="tokenizer"></a>

## 토크나이저 선택과 이용 조건

[English](usage.md#tokenizer) · [위로](#top)

서버가 스트리밍으로 제공한 토큰 수나 ID를 우선합니다. 개별 Decode를 추정해야 할 때는 다음 순서로 처리합니다.

1. `--tokenizer`로 지정한 로컬 `tokenizer.json` 또는 그 파일이 있는 폴더를 사용합니다. 잘못된 경로를 지정하면 오류로 알립니다.
2. 지정하지 않으면 모델 ID와 일치하는 `.speedbench/sources/tokenizers/<모델 ID>/tokenizer.json`을 찾고, Hugging Face 로컬 캐시의 `main` 버전을 확인합니다. 모델 별칭은 원본 저장소 이름과 다를 수 있습니다.
3. 파일이 없으면 내장 `o200k_base`를 출력 추정에 사용합니다. 입력 준비에는 기존 길이 추정기가 사용됩니다. 공통 인코딩으로 모델 고유의 토큰 수나 숨겨진 추론을 복원할 수는 없습니다. [계산식과 한계](README.ko.md#decode)

```console
speedbench run --hard --tokenizer tokenizer.json --max-output-tokens 32
speedbench run --no-download-tokenizer
```

로컬에 파일이 없으면 `조직/모델` 형식의 ID에 한해 Hugging Face에 해당 ID를 보내 공개 `tokenizer.json` 하나를 받습니다(최대 64MiB). 모델 가중치와 실행 코드는 받지 않습니다. 별칭만 있거나 다운로드가 실패하면 내장 인코딩으로 진행합니다. 형식만으로 공개 여부를 판별할 수 없으므로 비공개 ID 또는 폐쇄망에서는 `--no-download-tokenizer` 또는 `HF_HUB_OFFLINE=1`을 사용하세요. 이 옵션은 토크나이저 다운로드에만 적용됩니다. 출력 토큰을 세기 위한 추가 추론 요청은 없습니다.

OpenAI의 [tiktoken과 o200k_base 인코딩](https://github.com/openai/tiktoken/issues/92)은 [MIT 라이선스](../speedbench/encodings/tiktoken-LICENSE.txt)에 따라 상업적으로 사용할 수 있습니다. 재배포 시 저작권 및 허가 고지를 유지하세요. EXE의 `--licenses`에도 고지가 포함됩니다. 모델별 토크나이저의 상업적 사용 및 재배포 조건은 각 모델 저장소에서 확인하세요.

<a name="rounds"></a>

## 회차와 동시성, 워밍업

[English](usage.md#rounds) · [위로](#top)

`--requests`는 **측정 회차 수**입니다. 한 회차에서 `--concurrency`개 요청을 동시에 시작합니다. 모두 끝나거나 실패해야 다음 회차로 넘어갑니다. 여러 값을 받을 수 있는 설정은 동시성뿐입니다. 선택한 분야마다 입력한 순서대로 동시성을 바꿔 측정합니다.

| 옵션 | 동시성별 회차 | 분야당 실제 측정 요청 |
| --- | ---: | ---: |
| 기본값 | 3 | 3 |
| `--concurrency 2` | 3 | 6 |
| `--requests 1 --concurrency 4` | 1 | 4 |
| `--requests 5 --concurrency 2` | 5 | 10 |
| `--concurrency 1 2 4` | 각각 3 | 3 + 6 + 12 = 21 |

이전 버전에서는 `--requests`가 총 요청 수였습니다. 동시성 2로 총 6건을 측정하려면 `--requests 3 --concurrency 2`로 실행합니다.

각 분야와 동시성의 조합마다 기본적으로 짧은 보정 요청 3건을 순서대로 보내고, 새로운 입력으로 실부하 워밍업을 한 회차 진행합니다. C1·C2·C4에서 Hard 또는 Standard 한 분야는 보정 9건, 실부하 7건, 본측정 21건입니다. Standard 전체는 각각 72건, 56건, 168건입니다. 재시도와 길이 확인 요청, 실행당 12문항 검사는 별도입니다.

**Standard의 길이 확인 과정에서 추가 요금이 발생할 수 있습니다.** `--warmup 0`에도 [길이 확인](README.ko.md#standard)은 유지됩니다. `--no-load-warmup`은 실부하 워밍업만 생략합니다. `--warmup 0`은 보정과 실부하 워밍업을 모두 생략합니다. 보정에 실패하면 프리필이 표시되지 않을 수 있습니다. 실부하 워밍업 실패는 별도로 기록합니다.

<a name="thinking"></a>

## Thinking을 켰을 때와 껐을 때 비교

[English](usage.md#thinking) · [위로](#top)

분야별 디코딩 속도는 Standard로 비교하는 것을 권장합니다. 서버에서 Thinking을 켜고 첫 번째 명령을 실행한 뒤, 서버에서 Thinking을 끄고 두 번째 명령을 실행하세요. 모델·토크나이저·나머지 서버 설정·시드는 동일하게 유지합니다. 두 명령 모두 터미널에서 서버 주소를 묻습니다.

```console
speedbench run --workload all --seed 17 --out runs/thinking-on
speedbench run --workload all --seed 17 --out runs/thinking-off
speedbench compare runs/thinking-on runs/thinking-off
```

폴더 이름은 결과를 구별하기 위한 표기입니다. SpeedBench는 서버의 Thinking 설정을 따릅니다. **Thinking 비율과 Decode를 함께 확인하세요.** 추론이 출력 상한을 모두 쓰면 최종 답변이 보이지 않을 수 있습니다. 원본과 실제 입력 해시도 확인하세요. 템플릿이 바뀌면 같은 길이에 들어가는 본문이 달라질 수 있습니다. 같은 접두부가 재사용되면 프리필 추정치가 높아질 수 있으므로 서버의 캐시 조건도 맞추세요.

<a name="data"></a>

## 입력 데이터와 제한

[English](usage.md#data) · [위로](#top)

**인터넷에서 Standard 전체와 Hard를 고정 검사까지 한 번씩 성공적으로 마치면 이후에는 같은 원본을 사용해 폐쇄망에서 테스트할 수 있습니다.** 모델이 실행되는 내부 서버는 연결돼 있어야 합니다. 저장 기록을 보는 데에는 서버가 필요 없습니다.

한 번에 준비하려면 인터넷이 연결된 곳에서 `speedbench prepare-data --hard`를 실행하세요. 추론 요청 없이 Standard의 8개 원본, Hard의 4개 언어, 고정 12문항까지 보관합니다. 미리 사용할 토크나이저가 있다면 `--tokenizer`로 지정해 해당 길이 색인도 준비할 수 있습니다.

- **저장 위치** · 기본값은 `.speedbench/sources/`입니다. EXE는 실행 파일 옆, Python은 현재 작업 폴더 아래에 둡니다. 여러 폴더에서 같은 원본을 쓰려면 `SPEEDBENCH_CACHE_DIR` 환경 변수를 같은 로컬 폴더로 지정하세요.
- **이동** · 실행을 모두 종료한 뒤 같은 버전의 EXE와 숨김 폴더 `.speedbench/sources/` 전체를 함께 옮기세요. 로컬 토크나이저 JSON을 사용한다면 그 파일도 따로 가져갑니다. 원본 이용 조건이 있으므로 캐시를 공개 저장소에 올리지 마세요.
- **첫 실행과 재사용** · 두 프로세스가 같은 원본을 동시에 요청하면 한쪽만 받습니다. 다른 쪽은 완료를 기다립니다. 중간에 꺼지면 미완성 구간은 쓰지 않고 다음에 다시 준비합니다. 시드·입력 길이·동시성·회차 수를 바꿔도 같은 버전의 원본을 다시 받지 않습니다.
- **인터넷이 다시 필요한 경우** · 아직 준비하지 않은 분야, 생략했던 고정 검사 자료, 변경된 원본 버전 또는 비운 캐시에는 다운로드가 필요합니다. `--skip-checks`로 준비하면 고정 문항은 받아 두지 않습니다. 원본을 초기화하려면 모든 실행을 종료한 뒤 캐시 폴더만 지우세요. `runs/`의 결과는 별개입니다.

첫 실행에서는 다운로드 시간과 인덱싱 시간을 분리해 표시합니다. 인덱싱에는 로컬 데이터베이스 저장 완료까지 포함합니다. JSON은 수신 바이트와 전체 크기를 표시합니다. 캐시가 있으면 두 단계를 건너뜁니다. 다운로드 상한은 네트워크 헤더를 제외한 응답 본문 기준입니다. 원본과 색인이 디스크에 저장되며, 처음에 SQLite 작업 파일을 위한 여유 공간이 더 필요합니다. 조립한 요청과 답변 본문은 캐시나 보고서에 보관하지 않습니다.

- Standard는 한 분야의 원본 준비, 표본 추출, 선택한 동시성별 측정을 마치고 다음 분야로 넘어갑니다. [8개 분야 합계 상한](README.ko.md#budgets)은 약 1.06GB입니다. JSON은 직접 생성용 Parquet 파일 197.88MB, 문학은 원문 5.02MB를 통째로 받습니다. 나머지 원본은 비어 있는 연속 구간당 한 번 요청합니다. 끝에서 처음으로 넘어가거나 기존에 받은 구간과 겹치면 요청을 나눕니다.
- Hard는 영어·한국어·중국어·일본어 자료를 각각 최대 5MB씩 추가합니다. 합계 약 1.08GB입니다. 짧은 입력에는 12개 그룹 중 일부만 포함될 수 있습니다.
- 각 작업에 사용할 본문을 약 `1.3 × (입력 + 최대 출력)`토큰만큼 준비합니다. 분량이 부족하면 추가 다운로드 없이 처음으로 돌아가 이어 읽습니다. 유효한 본문이 없거나 필수 그룹이 빠지거나 서로 다른 입력을 맞출 수 없으면 `Insufficient Data`를 표시합니다.
- 공개 자료의 작업 구간은 시스템 임시 폴더에 파일로 둡니다. Standard는 해당 분야의 마지막 동시성까지 마치면 바로 삭제합니다. Hard는 12개 출처에서 뽑은 혼합 파일 하나를 모든 회차와 동시성이 공유하고, Hard 종료 시 삭제합니다. Ctrl+C와 오류 발생 시에도 열린 파일을 닫고 삭제합니다. RAM에는 색인, 처리 중인 원본 행과 입출력 버퍼, 현재 회차의 메시지, 토큰 계산용 공간, 응답과 측정 기록 등이 필요합니다. 긴 입력을 여러 개 동시에 보내면 그만큼 메모리가 더 필요합니다.
- `--dataset demo`는 내장 예시를, `--prompt-file`은 사용자 JSONL을 사용합니다. 공개 데이터 다운로드를 모두 생략하려면 `--skip-checks`도 지정하세요. 입력 자료가 적을 때 같은 원문을 재사용할 수 있으며, 공개 원본의 12개 그룹 규칙이 적용되지 않습니다.

**첫 데이터 준비 때 메모리가 부족하다면** 같은 명령에 `--lowram`을 추가하세요. 속도용 원본의 각 연속 구간을 최대 세 부분으로 나눠 순서대로 받습니다. 읽기 버퍼를 1MiB에서 256KiB로, JSON 변환 단위를 128행에서 32행으로 줄이며 Hard도 한 번에 한 그룹만 준비합니다. 전체 파일만 지원하는 서버에서는 전체 원본을 받을 예정인 경우에만 한 번에 받습니다. 캐시가 준비되면 이 옵션을 빼도 됩니다. 이미 받은 자료를 다시 받지 않으며 측정 입력이나 동시성은 바뀌지 않습니다.

```console
speedbench prepare-data --hard --lowram
```

```console
speedbench prepare-data --workload code --seed 17
speedbench prepare-data --hard --seed 17 --input-tokens 130816
speedbench run --dataset demo --workload all --skip-checks
```

UTF-8 JSONL 각 행에 고유한 `id`, 분야 `workload`, 요청 `prompt`를 적습니다. `context`, `schema`, `source`는 선택 사항입니다. 서로 다른 요청을 구성할 수 있게 예시나 참고 자료를 충분히 넣으세요. Standard에서 `all`을 지정하면 파일에 있는 분야만 실행합니다. Hard는 분야 이름 `hard`도 허용합니다.

```json
{"id":"item-1","workload":"prose","prompt":"Compare the methods.","context":"One team sorts requests by arrival. Another group selects the shortest jobs first. Their waiting times differ."}
```

[공개 데이터 출처](README.ko.md#sources) · [추출 알고리즘](README.ko.md#sampling)

<a name="checks"></a>

## 고정 12문항 정답 검사

[English](usage.md#checks) · [위로](#top)

기본값은 **켜짐**입니다. 속도용 다운로드와 워밍업 전에 12문항을 한 번에 한 건씩 보내고 검사 결과부터 보여줍니다. 한 분야만 선택하거나 8개 전체, Hard, 여러 동시성을 선택해도 실행당 한 세트만 검사합니다. 같은 버전에서는 `--seed`와 무관하게 [같은 12문항](README.ko.md#checks)을 사용합니다. 검사 요청은 속도·워밍업·동시성 통계에서 제외합니다.

- 문항 전체를 보내고 입력 컨텍스트는 서버에 맡깁니다. 속도 측정의 길이 맞추기나 Hard의 채팅 양식 여유분은 적용하지 않습니다. 출력은 추론 포함 **문항당 최대 8,192토큰**입니다. 스트리밍 중에도 **문항마다 120초**가 지나면 해당 요청을 종료합니다. 속도 테스트의 무응답 제한과는 독립적입니다. 추가 요금이 발생할 수 있습니다.
- MMLU-Redux 2.0과 ARC-Challenge는 각 3문항, GSM8K는 6문항입니다. 콘솔·Markdown·PNG에 항목별 점수와 12문항 합계를 표시합니다. **0~5점 위험(빨강), 6~9점 경고(주황), 10~12점 통과(초록)**입니다. 원본이나 응답 수신 실패 또는 시간 초과가 있으면 회색 미완료입니다. 형식 오류·잘림·최종 답 없음은 통과하지 못합니다. `report.json`에서 개별 상태를 확인하세요. [데이터셋 이용 조건](../README.ko.md#licenses)
- 양자화 전후에 같은 모델과 서버 설정으로 비교해 보세요. 점수가 급락하면 추가 확인할 가치가 있습니다. 12문항만으로 전반적인 정확도나 성능 변화의 원인을 판정하기는 어렵습니다.
- `--skip-checks`를 주면 문항 다운로드, 검사 요청, 결과 표시를 모두 생략합니다. 기존 기록에서 PNG를 다시 만들어도 없던 점수가 추가되지 않습니다. 공개 데이터 요청을 전부 생략하려면 `--dataset demo` 또는 `--prompt-file`과 함께 사용합니다.

```console
speedbench run --workload literature --input-tokens 1048320 --png
speedbench run --hard --skip-checks --png
```

<a name="automation"></a>

## AI 에이전트와 스크립트

[English](usage.md#automation) · [위로](#top)

`ENDPOINT`를 API 기본 주소로 교체합니다. 새로운 출력 경로와 `--format markdown`을 지정하면 대화형 입력과 결과 탐색 화면을 건너뜁니다. 표는 표준 출력, 진행 상황은 표준 오류, 자동화용 결과는 `report.json`에 기록합니다. 측정 실패, 자료 부족, 검사 요청·문항 수신 실패 시 종료 코드는 0이 아닙니다. 오답만으로 종료 코드를 바꾸지는 않습니다. 성공해도 각 지표의 유효 표본 수를 확인하세요.

```console
speedbench run --url ENDPOINT --workload all --concurrency 1 2 4 --out runs/trial-a --format markdown
speedbench report runs/trial-a --format markdown
```

<a name="results"></a>

## 결과 확인과 공유

[English](usage.md#results) · [위로](#top)

CMD에서 `run --png`는 이미지를 저장한 뒤 일반 실행과 같은 대화형 그래프를 엽니다. `report --png`는 내보내기만 합니다. 자동화할 때는 서버 주소를 지정하고 `--format markdown`을 붙이거나 출력을 파일로 보내세요.

**↑ ↓**로 분야와 동시성을 선택하고 **← →**로 실행 기록을 바꿉니다. **1~4**는 Decode, Prefill, TTFT, Total입니다. **5·6**은 동시 디코딩과 동시 프리필입니다. 하단 **OVERALL AVG**는 동시성별 전체 평균을 고정 표시합니다. `~`와 `≈`는 추정치, `N/A`는 측정 불가, 대시는 해당 없음입니다. [계산 공식](README.ko.md#prefill) 작은 창에서는 평균 영역이 보이도록 화면을 압축합니다. 새 대화형 테스트를 마치고 **Q**로 나와도 CMD에 평균이 남습니다.

**Ctrl+C로 중단하면** 새 요청을 멈추고 완료한 검사와 측정 결과를 `PARTIAL`로 표시한 뒤 종료 코드 130을 반환합니다. 검사 도중 멈추면 완료한 문항만 표시하며 등급은 미완료입니다. 출력 도중 끊긴 요청과 워밍업은 성능 표본에서 제외합니다. 일부 요청만 완료한 회차는 개별 측정에만 포함하며 동시 지표는 `N/A`입니다. 완료된 속도 측정이나 채점할 수 있는 검사 결과가 하나도 없으면 새 보고서를 만들지 않습니다.

실행할 때 `--png`를 주면 부분 결과도 자동 저장합니다. 나중에는 `speedbench report --png`로 최근에 저장된 결과를 내보내거나, 결과 목록에서 해당 기록을 골라 **P**를 누르세요.

| 파일 | 내용 |
| --- | --- |
| `report.json` | 설정, 그룹별 통계, 원본 분량, Hard 그룹별 추출 횟수, 검사 시 문항별 상태 |
| `requests.jsonl` | 보정·워밍업·본측정 기록, 수신 시각과 토큰 수 |
| `summary.csv`, `summary.md` | 비교용 요약 |
| `checks.csv` | 검사를 실행한 경우에만 생성하는 항목별 통과 수와 합계 |
| `summary.png` | 동시성별 평균과 검사 결과가 있을 때 판정 색을 표시하는 이미지 |

**P**로 현재 보고 있는 결과를 내보냅니다. 다음 명령은 순서대로 새 실행, 최신 기록, 선택한 기록, 전체 기록의 PNG를 저장합니다. 다시 내보내면 생성한 이미지만 교체합니다.

```console
speedbench run --workload all --png
speedbench report --png
speedbench report runs/trial-a --png
speedbench report --all --png
```

공개하기 전에 모델 이름·라벨·항목 ID·날짜를 확인하세요. 새 보고서에는 엔드포인트 주소와 API 키를 넣지 않습니다. 이전 보고서에는 주소가 있을 수 있습니다.

<a name="options"></a>

## 전체 옵션

[English](usage.md#options) · [위로](#top)

| 실행 옵션 | 기본값 | 동작 |
| --- | --- | --- |
| `server` 또는 `--url` | 새 실행 시 질문 | IP, 호스트와 포트 또는 API 주소 |
| `--model` | 자동 조회 | 모델 ID를 지정하면 목록 조회 생략 |
| `--workload` | `prose` | Standard 한 분야 또는 `all`. Hard는 전체 혼합 |
| `--hard` | 꺼짐 | 여러 분야와 언어 혼합, 출력 상한 조정 가능 |
| `--input-tokens` | `2048` | Standard는 서버 검증, Hard는 로컬 목표 |
| `--max-output-tokens` | `256` | 추론 포함 출력 상한. Standard는 256으로 고정, Hard는 최소 32. 자연 종료와 1토큰 보정은 허용 |
| `--requests` | `3` | 각 분야와 동시성 조합의 본측정 회차 |
| `--warmup` | `3` | 임의의 5글자 입력, 출력 상한 1토큰인 보정 요청 횟수. 0이면 두 워밍업 생략 |
| `--no-load-warmup` | 꺼짐 | 보정은 유지하고 실부하 워밍업만 생략 |
| `--concurrency` | `1` | 회차당 동시 요청 수. `1 2 4`처럼 입력 가능 |
| `--temperature` | `server` | 생략하면 서버 기본값. 0~2의 숫자를 지정하면 덮어쓰기 |
| `--skip-checks` | 꺼짐 | 기본으로 켜진 [12문항 검사](#checks)를 생략 |
| `--lowram` | 꺼짐 | 첫 원본 준비를 최대 3분할하고 동시 준비 수와 버퍼를 줄임. `prepare-data`에서도 사용 가능 |
| `--seed` | 매번 무작위 | 최초 원본 구간과 각 실행의 표본 선택에 사용. 같은 시험 입력을 재현하려면 원본 해시도 일치해야 합니다. |
| `--timeout` | `3600` | 네트워크 무응답 허용 시간(초). 전체 생성 시간 상한 없음 |
| `--dataset` | `auto` | `auto`, `nvidia`, `demo` |
| `--prompt-file` | 없음 | 사용자 JSONL. `--dataset`과 동시 지정 불가 |
| `--tokenizer` | 자동 | 로컬 `tokenizer.json` 파일 또는 폴더. [선택 순서](#tokenizer) |
| `--no-download-tokenizer` | 꺼짐 | `조직/모델` ID를 Hugging Face로 보내는 자동 다운로드를 끔 |
| `--label` | 없음 | 공유용 실행 이름 |
| `--out` | `runs/` 아래 새 폴더 | 사용한 적 없는 경로 지정 |
| `--png` | 꺼짐 | PNG 저장. `report`도 지원 |
| `--format` | `console` | 터미널용 결과 또는 `markdown` 표. `report`와 `compare`도 지원 |
