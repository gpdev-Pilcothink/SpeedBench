[English](README.md) · **한국어**　|　[SpeedBench](../../README.ko.md) · [출처](DATASETS.ko.md) · [채점 방법](METHODOLOGY.ko.md) · [라이선스](LICENSES.md) · [변경 이력](CHANGELOG.md)

# Quality v1.0.1 사용법

기본 문항 팩은 **v1.0.1**입니다. 기존 v1 점수와 비교할 때는 `SpeedBench.exe quality --version 1 --png`로 같은 팩을 선택하세요.

> [!IMPORTANT]
> Extreme의 최장 본문은 o200k_base 기준 61,932토큰입니다. 기본 출력 예산 8,192토큰을 더하면 채팅 양식을 넣기 전부터 70,124토큰이 필요할 수 있습니다. 65,536토큰 서버에서는 해당 요청이 실패할 수 있습니다.

Quality는 모델, 양자화, 추론 설정을 바꾸기 전후에 같은 10개 영역을 평가합니다. `run`의 속도 측정과 12문항 Fixed Checks는 별도로 실행됩니다. `run --hard`는 장문 혼합 입력을 쓰는 속도 테스트이고, `quality`의 Hard는 100문항 평가입니다. [출제 기준과 검증 범위](METHODOLOGY.ko.md#tiers)를 확인하세요.

## 시작하기

[Windows x64용 SpeedBench.exe](https://github.com/gpdev-Pilcothink/SpeedBench/releases/download/v1.0.1/SpeedBench.exe)를 내려받아 쓰기 가능한 폴더에 두고 실행하세요. **E**로 Quality를 열고 난이도, 도구 호출 방식, 동시 문항 수를 선택한 뒤 서버 주소를 입력합니다. Python에서는 3.11 이상과 Monty 1.7.0용 배포 파일을 제공하는 환경에서 프로젝트 폴더를 열고 `python -m pip install .`을 실행합니다. 아래 명령에서 `SpeedBench.exe` 대신 `speedbench`를 사용하면 됩니다.

~~~console
SpeedBench.exe quality --png
SpeedBench.exe quality --difficulty very-hard --concurrency 4 --png
SpeedBench.exe quality --difficulty extreme --concurrency 10 --png
~~~

명령에서 서버를 생략하면 콘솔에서 주소를 묻습니다. 자동화할 때는 `quality` 바로 뒤에 서버 주소를 넣거나 `--url`로 지정하세요. IP만 입력하면 포트 8000을 사용합니다. 인증키가 필요하면 환경 변수 `SPEEDBENCH_API_KEY`를 사용합니다.

| 난이도 | 총 문항 | 영역당 | 구성 | 색상 |
| --- | ---: | ---: | --- | --- |
| Hard | 100 | 10 | 1~100번 | 주황 |
| Very Hard | 150 | 15 | Hard + 50 | 빨강 |
| Extreme | 180 | 18 | Very Hard + 30 | 보라 |

모든 문항은 고정된 순서로 실행됩니다. 같은 버전에서 상위 난이도의 앞부분은 하위 난이도와 완전히 같습니다. 문항 일부만 선택하거나 임의로 섞는 옵션은 없습니다. 장문과 여러 차례의 도구 호출이 포함돼 문항 수보다 실제 요청 수가 많을 수 있습니다.

## 여러 문제를 동시에 풀기

`--concurrency 4`는 최대 4문항을 함께 평가합니다. 먼저 끝난 자리에 바로 다음 문항을 넣습니다. 남은 문제가 총 3개라면 3개까지만 진행합니다. 이미 2개가 진행 중이면 1개만 더 시작합니다. `1000`을 입력해도 Hard는 최대 100개, Very Hard는 150개, Extreme은 180개입니다. 각 문항은 한 번씩만 풉니다.

`Completed`는 처리가 끝난 문항 수, `Active`는 현재 진행 중인 문항 수입니다. 결과의 `C4`는 동시에 진행할 수 있는 문항 수의 상한입니다. 서버가 실제로 병렬 처리하는 양은 서버 설정과 여유 메모리에 따라 달라집니다. 동시성 필드가 없는 이전 기록은 `C1`로 읽습니다. 비교할 때는 같은 동시성을 사용하세요.

## 실행 옵션

| 옵션 | 기본값 | 동작 |
| --- | --- | --- |
| `--version` | `1.0.1` | 문항 팩을 선택합니다. 앱 버전은 `SpeedBench.exe --version`으로 확인합니다. |
| `--difficulty` | `hard` | `very-hard` 또는 `extreme`을 선택할 수 있습니다. |
| `--concurrency` | `1` | 동시에 평가할 최대 문항 수입니다. 양의 정수 하나를 지정합니다. |
| `--model` | 자동 조회 | `/v1/models`의 첫 모델을 사용합니다. 조회에 실패하면 중단합니다. 직접 지정하면 조회를 생략합니다. |
| `--temperature` | `server` | 기본은 요청에 포함하지 않습니다. 지정 범위는 0~2입니다. |
| `--tool-mode` | `native` | OpenAI 형식의 도구 호출을 사용합니다. 텍스트 전용 서버는 `json`으로 실행하세요. |
| `--max-output-tokens` | `8192` | 모델이 한 번 응답할 때의 상한입니다. 추론 토큰이 이 예산에 포함될 수 있습니다. |
| `--timeout` | `3600` | 한 문항의 모든 모델 응답을 기다리는 전체 시간 한도입니다. 단위는 초입니다. |
| `--png` | 꺼짐 | 결과 폴더에 `summary.png`를 저장합니다. |
| `--format` | `console` | `markdown` 또는 `json`으로 집계 결과를 표준 출력에 보낼 수 있습니다. 진행 표시는 표준 오류로 보냅니다. |
| `--out` | `runs/실행ID` | 새 폴더를 지정합니다. 기존 결과는 덮어쓰지 않습니다. |

## 서버와 컨텍스트

- OpenAI 호환 `/v1/chat/completions`를 사용합니다. 실행 시 문제 다운로드, 별도 심사 모델, 엔진 로그, 토큰화 API가 필요하지 않습니다. EXE에는 문제 팩과 코드 실행기가 포함됩니다. 폐쇄망에서는 접근 가능한 내부 추론 서버가 필요합니다.
- `native`는 함수 호출, 에이전트, 가상 터미널 영역에서 `tools`와 스트리밍 `tool_calls`를 사용합니다. 서버가 이를 지원하지 않으면 `--tool-mode json`으로 전 영역을 다시 평가하세요. 도중에 자동으로 방식을 바꾸지 않습니다. 두 모드의 점수는 따로 비교하세요.
- 입력은 자르지 않습니다. o200k_base로 센 단일 과제 본문 최대치는 Hard 약 13,781토큰, Very Hard 약 29,720토큰, Extreme 약 61,932토큰입니다. 채팅 양식, 도구 명세, 앞선 대화, 출력 예산이 추가됩니다. 토크나이저마다 다르므로 이 수치를 서버의 최소 컨텍스트로 간주하면 안 됩니다.
- 서버가 짧은 컨텍스트만 허용하면 HTTP 오류가 발생할 수 있습니다. 출력 상한만 줄이면 추론 중 답변이 끊길 수 있습니다. 비교할 두 실행에서 설정을 같게 유지하세요.

## 저장과 공유

EXE 옆 또는 Python 실행 폴더 아래 `runs/실행ID/`에 저장됩니다. **← →**로 기록을 이동하고 **P**로 이미지를 저장합니다. **Ctrl+C**를 누르면 끝난 문항만 집계합니다. 첫 문항이 끝나기 전에는 새 결과를 남기지 않습니다.

~~~console
SpeedBench.exe report --png
SpeedBench.exe report --all --png
~~~

`report --png`는 가장 최근 기록을 사용합니다. 특정 기록은 `report` 뒤에 그 폴더를 지정하세요. `compare` 뒤에 두 폴더를 주면 동일한 팩과 설정으로 끝까지 완료한 Quality 결과를 비교합니다. 종료 코드는 완료 0, 요청 오류 또는 미완료 1, 사용자 중단 130입니다.

| 파일 | 포함 내용 |
| --- | --- |
| `report.json` | 모델 표시명, 팩 해시, 설정, 소요 시간, 전체 정답률(`accuracy_percent`), 전체 집계와 오류 수 |
| `summary.md` | 공유용 요약 |
| `quality-titles.txt` | 처리한 문항의 번호, 영역, 제목만 기록 |
| `summary.png` | 선택 저장. 선택한 난이도의 전체 정답률과 정답 수, 실행 조건 |

콘솔·PNG·보고서에는 전체 정답률만 표시합니다. 기존 기록을 다시 열거나 PNG로 내보낼 때도 같은 규칙을 적용합니다. 오류로 채점할 수 없거나 중단한 결과는 `INCOMPLETE`로 표시하며 `accuracy_percent`는 `null`입니다. 모델이 형식에 맞지 않는 답을 보내면 오답입니다. [상세 기준과 난이도 구분](METHODOLOGY.ko.md)

SpeedBench는 문항별 정오답, 입력 본문, 모델 응답, Thinking, 도구 호출 내역, API 키, 서버 주소를 결과 파일에 저장하지 않습니다. 공유하기 전 모델 표시명에 민감한 정보가 없는지 확인하세요. 추론 서버는 원문을 받으며 서버의 로그 정책은 별도로 적용됩니다. 바이너리 팩은 평문 수집을 줄이기 위한 압축 형식입니다. 복원과 학습 데이터 오염을 완전히 막을 수는 없습니다.
