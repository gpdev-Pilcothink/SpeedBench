[English](DATASETS.md) · **한국어**　|　[사용법](README.ko.md) · [채점](METHODOLOGY.ko.md) · [라이선스](LICENSES.md)

# Quality v1.0.1 문항 출처

**공개 원문 기반 90문항, 공개 자료를 조합한 18문항, 자체 제작 72문항**입니다. 각 영역의 Hard 10문항, Very Hard 추가 5문항, Extreme 추가 3문항을 각각 선발한 뒤, 같은 단계 안에서 10개 영역을 순환합니다. 시험 중에는 추첨하지 않습니다.

[문항 팩 출처 고지](../../speedbench/quality/NOTICES.txt)에는 데이터셋 리비전, 파일명, 원본 문항 ID, 변경 사항과 라이선스가 있습니다. 목록은 영역 안에서의 출제 순서입니다. 각 단계에 추가하는 문항과 난이도 검증에 사용한 근거는 [채점 및 난이도](METHODOLOGY.ko.md#tiers)를 참고하세요.

## 공개 원문 기반 90문항

| 영역 | Hard 10문항 | Very Hard 5문항, Extreme 3문항 |
| --- | --- | --- |
| 수학 | [Toloka U-MATH](https://huggingface.co/datasets/toloka/u-math)에서 그림이 필요 없는 극값·급수·적분 등 | [ByteDance Seed BeyondAIME](https://huggingface.co/datasets/ByteDance-Seed/BeyondAIME)의 정수 정답형 문제. 부등식, 해석, 계수와 최적화 문제를 선별 |
| 과학 | [Eureka-Lab PHYBench](https://huggingface.co/datasets/Eureka-Lab/PHYBench)의 역학·전자기·광학·열역학 | [Yale PHYSICS-Verified](https://huggingface.co/datasets/yale-nlp/physics-verified)의 물리학 박사 자격시험 문제. 그림 없이 수치로 채점할 수 있는 항목을 선별 |
| 논리 | [BBEH](https://huggingface.co/datasets/BBEH/bbeh)의 시간 계산, 진실·거짓, 일정, 사물 속성, 개수, 순서 제약 | 같은 여섯 유형 안에서 작업 단계와 처리해야 할 관계 수를 기준으로 재선별. 지시 준수에 쓰는 원본 ID는 제외 |
| 추상 추론 | [ARC-AGI-2 공개 평가 그리드](https://huggingface.co/datasets/Ardea/arc_agi_v2) | 이전의 같은 18문항을 유지. [사람 평가 데이터](https://huggingface.co/datasets/arcprize/arc_agi_2_human_testing)와 [두 번째 미러](https://huggingface.co/datasets/eturok/ARC-AGI-2)로 대조 |
| 코딩 | [HumanEval+](https://huggingface.co/datasets/evalplus/humanevalplus)의 함수 10개, 함수당 고정 입력 64개 | [DeepMind CodeContests](https://huggingface.co/datasets/deepmind/code_contests) 시험 세트의 Codeforces 문제 8개, 문제당 검산한 입출력 32쌍 |

형식을 명확히 하기 위해 원문 뒤에 단위, 답안 표현 또는 함수 인터페이스를 안내합니다. 출처가 제공한 평가기, 외부 제출 코드, 논문 리더보드 점수는 수록하지 않습니다.

## 지시 준수 18문항

[Google IFEval](https://huggingface.co/datasets/google/IFEval)의 형식 규칙 유형을 [BBEH](https://huggingface.co/datasets/BBEH/bbeh)의 별도 18문항에 적용했습니다. 원문의 계산·판단과 정답 순서를 보존하고, 답변 형식만 SpeedBench의 규칙으로 대체합니다. 단어 정렬 8문항, 관계 탐색 5문항, 날짜 계산 2문항, 진실·거짓 3문항입니다.

선택한 규칙 유형은 제목, 글머리표, 강조, 대괄호, 맺음말, 대소문자, 쉼표 금지, 인용부호 등입니다. 규칙 유형이 같아도 구체적인 위치, 횟수와 표기는 SpeedBench가 지정합니다. 세부 조건을 조합한 자체 평가이므로 원본 IFEval 또는 BBEH 점수로 표기하지 마세요.

## 자체 제작 72문항

| 영역 | 역량을 참고한 데이터셋 | SpeedBench에서 제작한 문항 |
| --- | --- | --- |
| 장문 | [OpenAI MRCR](https://huggingface.co/datasets/openai/mrcr) | 유사한 ID가 많은 문서에서 경로, 수정 이력, 무효 처리, 원장 결합, 정렬 조건을 해결 |
| 함수 호출 | [Berkeley BFCL](https://huggingface.co/datasets/gorilla-llm/Berkeley-Function-Calling-Leaderboard) | 필수 자료 조회와 변경, 공동 비용·한도 최적화, 승인, 제안 철회와 재배정 |
| 에이전트 | [Scale AI MCP-Atlas](https://huggingface.co/datasets/ScaleAI/MCP-Atlas) | 자원과 예산을 지키며 예약·확정. 일부 작업이 철회되면 취소하고 대체 수단으로 복구 |
| 터미널 | [Terminal-Bench 2.0 과제 데이터](https://huggingface.co/datasets/harborframework/terminal-bench-2.0) | 메모리의 가상 파일을 병합·집계·이관하고, 허용 목록과 제외 목록을 대조해 최종 파일 트리를 완성 |

위 네 자료는 측정할 역량을 정할 때만 참고했습니다. 과제 원문, 도구 구현, 채점 코드, 풀이, 운영체제 이미지는 가져오지 않았습니다. 새 문항 설계와 검증 코드 작성에 AI를 사용했습니다. [검증 범위와 한계](METHODOLOGY.ko.md#verification)를 함께 읽어 주세요.

## v1 재현

`quality --version 1`은 v1의 기존 180문항·채점 경로와 해시를 유지합니다. v1은 U-MATH, PHYBench, BBEH, ARC-AGI-2, [OpenAI HumanEval](https://huggingface.co/datasets/openai/openai_humaneval), Google IFEval에서 각각 18문항을 사용하며 자체 제작 영역은 72문항입니다. 이전 기록은 v1 점수로 유지합니다. 질문과 답안을 학습 데이터에 넣지 마세요.
