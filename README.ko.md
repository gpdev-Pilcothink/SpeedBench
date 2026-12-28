[English](README.md) · **한국어**　|　[사용법](docs/usage.ko.md) · [데이터 추출과 측정 원리](docs/README.ko.md) · [Quality](docs/quality/README.ko.md)

![SpeedBench](docs/assets/speedbench.png)

# SpeedBench

모델이나 추론 엔진을 바꾼 뒤 첫 토큰까지 얼마나 기다려야 할까? 이후 답변은 얼마나 빠르게 이어질까? SpeedBench는 서로 다른 환경에서 이 두 속도를 같은 절차로 비교할 수 있도록 만든 벤치마크입니다.

터미널에서 직접 실행하거나 AI 에이전트와 스크립트에서 명령어로 사용할 수 있습니다. vLLM, SGLang, llama.cpp를 비롯해 OpenAI 호환 스트리밍 Chat Completions를 제공하는 엔드포인트를 지원합니다.

> [!WARNING]
> **컨텍스트가 16,384토큰 이상이면 Standard 8개 분야 전체 측정에 매우 오랜 시간이 걸릴 수 있습니다.** 장문 컨텍스트에서 프리필과 디코딩 속도를 확인하려면 **Hard 모드를 강력히 권장합니다.** 기본 설정에서 Standard 전체는 24건, Hard는 혼합 입력 3건을 측정합니다. 워밍업은 별도입니다.

**분야별 디코딩 속도를 비교할 때는 Standard를 사용하세요.** 서버에서 Thinking을 켠 상태와 끈 상태를 각각 측정하고, 디코딩 속도와 Thinking 비율을 함께 비교하는 것을 권장합니다. 출력 상한 256토큰을 전부 추론에 쓰면 최종 답변이 보이지 않을 수 있습니다. [두 조건을 비교하는 방법](docs/usage.ko.md#thinking)

## Quality v1.0.1로 답변 품질 비교하기

양자화나 추론 설정을 바꾼 뒤 같은 시험을 다시 풀려면 시작 화면에서 **E**를 누르세요. Hard 100문항이 기본이며 Very Hard는 150문항, Extreme은 180문항입니다. 모든 난이도에서 10개 영역을 평가합니다.

~~~console
SpeedBench.exe quality --png
SpeedBench.exe quality --difficulty very-hard --concurrency 4 --png
~~~

`--concurrency`의 기본값은 1입니다. 4로 설정하면 최대 4개 문항을 동시에 풀고, 3개만 남으면 3개만 진행합니다. 이전 평가는 `quality --version 1`로 재현할 수 있습니다. Extreme을 실행하기 전에는 [필요한 컨텍스트 길이](docs/quality/README.ko.md)를 확인하세요.

Windows EXE에는 Quality 문항 팩과 코딩 채점기가 포함되어 있습니다. [실행 옵션과 서버 요구 사항](docs/quality/README.ko.md) · [문항 출처](docs/quality/DATASETS.ko.md) · [채점과 한계](docs/quality/METHODOLOGY.ko.md)

## Windows EXE로 시작하기

[Windows x64용 SpeedBench.exe 다운로드](https://github.com/gpdev-Pilcothink/SpeedBench/releases/download/v1.0.1/SpeedBench.exe) · [SHA-256 체크섬](https://github.com/gpdev-Pilcothink/SpeedBench/releases/download/v1.0.1/SpeedBench.exe.sha256) · [v1.0.1 릴리스 노트](https://github.com/gpdev-Pilcothink/SpeedBench/releases/tag/v1.0.1)

`SpeedBench.exe`를 쓰기 가능한 폴더에 넣고 더블클릭합니다. Python을 따로 설치할 필요가 없습니다. 속도 측정은 **N**, 품질 평가는 **E**를 누른 뒤 안내에 따라 서버 주소를 입력하세요. CMD에서 전체 측정과 PNG 저장을 한 번에 하려면 다음 명령을 실행하세요.

```console
.\SpeedBench.exe run --workload all --png
```

`--png`를 붙여도 CMD에서는 그래프 화면이 열리고 EXE 옆 `runs/실행ID/summary.png`에 이미지도 저장됩니다. **1~4**로 지표를 바꿔도 검사 결과와 전체 평균은 하단에 고정됩니다. [폴더 구조와 EXE 사용법](docs/usage.ko.md#windows)

## Python으로 설치

저장소를 다운로드하거나 복제하고, 프로젝트 폴더에서 터미널을 엽니다. 속도 측정에는 Python 3.10 이상이 필요합니다. Quality는 [Monty를 지원하는 환경](docs/quality/README.ko.md)에서 Python 3.11 이상으로 설치하세요.

```console
python -m pip install .
speedbench
```

## 벤치마크 실행

1. **N**을 누르고 서버 주소를 입력합니다. IP만 입력하면 기본 포트 8000을 사용하고 모델을 자동으로 조회합니다.
2. **Enter**로 Standard 8개 분야를 모두 선택하거나 번호로 한 분야를 고릅니다. Hard는 **H**를 누릅니다.
3. 입력은 기본 2,048토큰입니다. 원하는 길이를 입력할 수도 있습니다. 동시성은 기본 1이며 `1 2 4`처럼 여러 값을 입력할 수 있습니다.
4. 고정 12문항부터 검사하려면 **Enter**, 생략하려면 **N**을 누릅니다.
5. **↑ ↓**로 결과를 선택하고 **1~4**로 지표를 바꿉니다. **5·6**은 동시 처리 속도, **P**는 PNG 저장, **Q**는 종료입니다. 하단에는 동시성별 전체 평균이 고정됩니다.

측정 중 **Ctrl+C**를 누르면 완료한 결과만 요약하고 종료합니다. `--png`를 지정하면 부분 결과 이미지도 저장합니다. 나중에 `SpeedBench.exe report --png`로 가장 최근 결과를 내보낼 수도 있습니다. 완료한 결과가 없으면 새 파일은 생기지 않습니다.

**고정 12문항 검사는 기본으로 켜져 있습니다.** 속도용 자료를 준비하기 전에 매번 같은 MMLU-Redux 2.0 3문항, ARC-Challenge 3문항, GSM8K 6문항을 보냅니다. 콘솔과 PNG에 항목별 정답 수와 합계를 표시합니다. **0–5점 위험 · 6–9점 경고 · 10–12점 통과**이며 일부 요청이 실패하면 회색으로 미완료를 표시합니다. `--skip-checks`로 검사와 표시를 모두 생략할 수 있습니다. [간이 점검](docs/usage.ko.md#checks)으로 양자화 전후 변화를 살펴볼 수 있지만 점수만으로 원인을 특정할 수는 없습니다.

## 폐쇄망에서 사용하기

**인터넷에 연결된 상태에서 Standard 전체와 Hard를 고정 문항 검사까지 한 번씩 완료하면 이후에는 인터넷 없이 내부 LLM 서버로 측정할 수 있습니다.** 측정 없이 미리 준비하려면 아래 명령 하나로 8개 분야·4개 언어·고정 12문항을 받으세요.

```console
.\SpeedBench.exe prepare-data --hard
```

같은 버전의 실행 파일과 `.speedbench/sources/` 폴더를 함께 유지하세요. 입력 길이나 시드를 바꿔도 원본을 재사용합니다. 최초 수신 상한은 Standard 전체 약 1.06GB, Hard 약 1.08GB입니다. 두 모드의 공통 원본은 한 번만 받습니다. [캐시 이동 및 주의사항](docs/usage.ko.md#data)

**JSON만 다운로드가 느렸던 이유**는 [Hugging Face 행 조회 API](https://huggingface.co/docs/dataset-viewer/en/rows)가 한 번에 최대 100행을 반환하기 때문입니다. 페이지마다 응답을 기다리며 HTTP 503이 발생하기도 했습니다. 이제 첫 준비 때 [직접 생성용 Parquet 파일](https://huggingface.co/datasets/nvidia/Nemotron-RL-Instruction-Following-Structured-Outputs-v2/tree/269b4e6f148fbd302b76eadca87ecd6f9ad6a507/direct_generation) 하나(약 197.88MB)를 받아 검증합니다. 문학도 원문 전체(약 5.02MB)를 받고, 나머지 여섯 분야는 필요한 구간만 받습니다.

첫 준비 중 메모리가 부족하면 명령 끝에 [`--lowram`](docs/usage.ko.md#data)을 추가하세요. 공개 원본과 색인은 유지하며, 임시 표본은 Standard의 각 분야 또는 Hard 실행이 끝나면 삭제합니다.

저장된 결과는 서버 없이 볼 수 있습니다. `--dataset demo --skip-checks`를 사용하면 공개 데이터 다운로드를 생략합니다. [입력 길이 확인](docs/README.ko.md#standard)과 12문항 검사에 추가 API 요금이 발생할 수 있습니다.

**컨텍스트 한도**는 최대 출력을 포함해 1M(1,048,576토큰)입니다. 최대 출력이 256이면 Standard 입력은 최대 1,048,320토큰, 채팅 양식용 1,024토큰을 별도로 확보하는 Hard 입력은 최대 1,047,296토큰입니다. 서버 한도는 더 낮을 수 있습니다.

**2,048은 기본 입력값입니다.** `--input-tokens`를 바꾸면 해당 길이에 맞춥니다. Standard 입력에는 태그와 지시문도 포함됩니다. [첫 지문이 길거나 다음 지문 일부만 필요한 경우를 그림으로 보기](docs/README.ko.md#input-fit)

Hard에서 `--max-output-tokens`는 최소 32, 기본 256입니다. 모델은 더 일찍 답변을 마칠 수 있습니다. `--tokenizer`로 모델에 맞는 파일을 지정할 수 있습니다. 로컬 캐시에 없으면 `조직/모델` ID를 Hugging Face에 보내 토크나이저를 받습니다. 비공개 ID를 쓸 때는 `--no-download-tokenizer`로 끄세요. [토크나이저 선택 및 사용 조건](docs/usage.ko.md#tokenizer)

<a name="licenses"></a>

## 데이터 라이선스와 상업적 이용

> [!IMPORTANT]
> **고정 12문항에 쓰는 세 데이터셋은 각각의 라이선스 조건을 준수하면 상업적으로 이용할 수 있습니다.** 문항, 발췌문 또는 가공 자료를 공유할 때는 아래 조건을 확인하세요. 이 안내는 해당 데이터셋에 적용됩니다. 프로그램, 모델, 호스팅 서비스, 그 밖의 입력 자료에는 각자의 이용 조건이 적용됩니다.

| 고정 검사 원본 | 라이선스 | 자료를 공유할 때 지킬 사항 |
| --- | --- | --- |
| [MMLU-Redux 2.0 · Edinburgh DAWG](https://huggingface.co/datasets/edinburgh-dawg/mmlu-redux-2.0) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/deed.ko) | 저작자·출처와 라이선스 링크를 표시하고 기존 권리 고지와 변경 내역을 명시합니다. |
| [ARC-Challenge · AI2](https://huggingface.co/datasets/allenai/ai2_arc) | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/deed.ko) | 출처·라이선스·변경 내역을 표시합니다. 가공한 자료를 공유할 때는 동일하거나 호환되는 라이선스를 적용합니다. |
| [GSM8K · OpenAI](https://huggingface.co/datasets/openai/gsm8k) | [MIT](https://github.com/openai/grade-school-math/blob/master/LICENSE) | 사본 또는 상당 부분을 배포할 때 OpenAI의 저작권 및 이용 허락 고지를 보존합니다. |

SpeedBench는 실행할 때 지정한 행을 받아 질문 형식을 정리하고 정답을 제외한 뒤 모델에 보냅니다. 공유용 PNG에는 문항 본문을 넣지 않고 점수와 측정 결과를 표시합니다. [고정 문항과 채점 방법](docs/README.ko.md#checks)

**Hard의 다국어 데이터** · NVIDIA 다국어 원본에는 CC BY와 CC BY-SA 자료가 섞여 있어 다운로드 구간에는 둘 다 포함될 수 있습니다. **실제 다국어 속도 측정 입력에는 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/deed.ko)으로 명시된 항목만 사용합니다.** 추출 전에 항목과 메타데이터의 라이선스를 모두 확인합니다. 문학과 고정 12문항에는 각각의 출처와 이용 조건이 적용됩니다. [출처와 저작자 표시](docs/README.ko.md#sources)

## 실행 예시

<details>
<summary>Standard·Hard·자동화 실행 예시 펼치기</summary>

Standard 전체 분야를 실행합니다. 기본 입력은 2,048토큰이며 출력은 최대 256토큰입니다.

```console
speedbench run --workload all
```

코드 분야에서 C1·C2·C4를 각각 3회 측정합니다. 실제 측정 요청은 각각 3건·6건·12건이며, 비교 결과를 PNG 한 장에 저장합니다.

```console
speedbench run --workload code --requests 3 --concurrency 1 2 4 --png
```

Hard에서 12문항 검사를 생략하고 장문 혼합 입력의 속도만 측정합니다. 로컬 입력 목표 130,816토큰과 출력 상한 256토큰을 합치면 131,072토큰입니다. 서버의 채팅 템플릿에 필요한 여유 공간도 확인하세요.

```console
speedbench run --hard --input-tokens 130816 --max-output-tokens 256 --concurrency 2 --skip-checks --png
```

자동화할 때는 `ENDPOINT`를 API 기본 주소로 바꿔 실행합니다.

```console
speedbench run --url ENDPOINT --workload all --format markdown
```

</details>

[전체 옵션](docs/usage.ko.md#options) · [데이터 출처](docs/README.ko.md#sources) · [Standard 추출 그림](docs/README.ko.md#standard) · [Hard 추출 그림](docs/README.ko.md#hard) · [계산 공식](docs/README.ko.md#prefill)

<a name="examples"></a>

## 결과 화면 예시

[English](README.md#examples)

아래는 예시 데이터를 사용한 Standard·Hard PNG 보고서와 터미널 결과 화면입니다. 이미지의 출력 상한은 이전 설정인 128토큰이며, 현재 속도 측정의 기본 출력 상한은 256토큰입니다.

### Standard · 8개 분야

한 줄에 한 분야의 결과가 표시됩니다. 고정 12문항 검사 결과는 평균 디코딩과 프리필 위에 한 번만 표시됩니다.

![Example model의 Standard C1 결과 예시. 8개 분야와 고정 문항 점수](docs/assets/example-standard.png)

<details>
<summary>PNG · Hard 동시성 1·2·4 비교</summary>

C1·C2·C4의 결과를 한 장에 표시합니다. 각 단계의 평균은 따로 계산합니다. 두 모드 모두 `--skip-checks`를 사용하면 고정 문항 영역을 생략합니다.

![Example model의 Hard C1·C2·C4 결과 예시. 개별 속도와 동시 처리 속도](docs/assets/example-hard.png)

</details>

<details>
<summary>터미널 · Standard 디코딩 결과</summary>

측정을 마치거나 저장한 기록을 열면 표시되는 결과 화면입니다. 터미널의 글꼴과 창 크기에 따라 표시가 달라집니다.

![Standard 디코딩 화면 예시. 분야별 속도, 고정 문항 점수, 전체 평균](docs/assets/cli/example-cli-standard-1-decode.png)

</details>
