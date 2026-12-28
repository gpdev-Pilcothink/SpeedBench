[Quality](README.md) · [한국어](README.ko.md) · [Dataset manifest / 출처](../../speedbench/quality/NOTICES.txt)

# Quality bank versions / 문항 팩 버전

## v1.0.1

기본 문항 팩입니다. 공개 원문 기반 90문항, 조합 18문항, 자체 제작 72문항으로 구성합니다. 지시 준수에서 정답과 조건 3·5·7개를 모두 검사합니다. 코딩은 896개 입력을 사용합니다. 두 버전의 데이터 출처와 BBEH의 비소프트웨어 자료 이용 조건은 [고지](../../speedbench/quality/NOTICES.txt)에 있습니다. `quality --version 1`로 예전 팩을 다시 평가할 수 있습니다.

The default bank contains 90 public-source items, 18 composites and 72 originals. The instruction grader requires the answer and all 3, 5 or 7 constraints. Coding uses 896 inputs. The [notices](../../speedbench/quality/NOTICES.txt) include both versions and the data-specific BBEH license. Use `quality --version 1` for the earlier bank.

## v1 · Preview / 개발판

`--concurrency` now accepts one positive integer. It defaults to 1 and never exceeds the remaining question count. Older reports use C1.

`--concurrency`로 동시 평가 문항 수를 설정합니다. 기본값은 1이며 남은 문항 수까지만 진행합니다. 이전 기록은 C1로 읽습니다.

Quality reports now show one overall accuracy. Report schema 2 omits domain and tier breakdowns. Earlier reports remain readable. The question bank and grading rules are unchanged.

Quality 보고서 형식 2부터 전체 정답률만 표시하고 영역별·단계별 점수는 저장하지 않습니다. 기존 기록은 계속 열 수 있습니다. 문항 팩과 채점 기준은 그대로입니다.

- 180 fixed items, 10 domains and cumulative 100 / 150 / 180 levels.
- 108 selected public items and 72 original items. The [pack notices](../../speedbench/quality/NOTICES.txt) identify the exact archive SHA-256, dataset revisions and item order.
- Tool calls support native and text JSON protocols. Protocol choice is recorded for comparison.
- This is a development bank. Do not compare results across different pack hashes.

10개 영역에서 총 180문항을 고정했습니다. 100 / 150 / 180문항을 누적 평가합니다. 공개 108문항과 자체 제작 72문항의 출처와 버전, 팩 SHA-256을 고지에 기록했습니다. native와 json 도구 호출 방식은 별도 조건입니다. 개발판에서 해시가 달라진 결과는 직접 비교할 수 없습니다.
