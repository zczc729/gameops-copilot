# LLM Prompt Changelog

## 1. Text-to-SQL

### V1 — Baseline

#### 평가 환경

- 평가 일자: 2026-11-25
- Model: `qwen3.5:4b`
- Temperature: 0
- Reasoning Effort: none
- Max Tokens: 1024
- Dataset: `text_to_sql_questions_v1.json`
- Database: PostgreSQL 5433
- 전체 문항: 50
- 응답 가능 문항: 40
- 응답 불가능 문항: 10
- SQL 자동 수정 및 재시도: 미적용

#### 프롬프트 설계

- Schema Context 기반 SQL 생성
- 허용된 분석 View 6개 사용
- SQL 허용 및 금지 문법 명시
- 읽기 전용 SELECT 생성
- JSON 기반 응답 형식
- 지원 범위 밖 질문에 대한 명시적 생성 거부
- 결제 및 환불 집계 예시 제공

#### 평가 결과

| Metric | Score |
|---|---:|
| Generation Success Rate | 100.0% |
| Validation Pass Rate | 87.5% |
| Execution Success Rate | 85.0% |
| Execution Accuracy | 72.5% |
| Rejection Accuracy | 100.0% |
| Overall Accuracy | 78.0% |
| Mean Latency | 6.083s |
| P95 Latency | 8.138s |

#### 카테고리별 정확도

| Category | Correct | Accuracy |
|---|---:|---:|
| Basic | 7/10 | 70% |
| Filter | 10/10 | 100% |
| Group | 5/10 | 50% |
| Temporal Complex | 7/10 | 70% |
| Unsupported | 10/10 | 100% |

#### 실패 유형

| Error Type | Count |
|---|---:|
| Validation Error | 5 |
| Execution Error | 1 |
| Result Mismatch | 5 |
| Generation Error | 0 |
| Unexpected Rejection | 0 |
| Unexpected Generation | 0 |
| Total | 11 |

#### 주요 문제점

1. **허용 SQL 문법 위반**
   - IS NOT NULL 및 IN 사용
   - GROUP BY 대상 원본 컬럼에 불필요한 별칭 지정

2. **Schema Context 활용 오류**
   - 서로 다른 View의 컬럼 혼용
   - 현재 사용자 상태와 이벤트 스냅샷 컬럼 혼동

3. **질문 조건 반영 실패**
   - 요청한 LIMIT 누락
   - 불필요한 필터 및 출력 컬럼 추가
   - 포함해야 하는 데이터를 임의로 제외
   - 집계 함수 누락

4. **날짜 및 시간 처리 오류**
   - 시작 시각과 종료 시각 혼용
   - 종료 날짜 포함 여부 해석 실패
   - 환불 요청일과 완료일 혼용

#### 평가 방법의 한계

Execution Accuracy는 정답 SQL과 생성 SQL의 실제 실행 결과를 비교하는 방식이다. 따라서 의미적으로 잘못된 SQL도 특정 데이터 분포에서 동일한 결과를 반환하면 정답으로 판정될 수 있다.

확인된 거짓 양성 사례:

| Question ID | 문제 |
|---|---|
| sql_012 | 평균 집계 함수 누락 |
| sql_033 | 전투 시작 시각 대신 종료 시각 사용 |
| sql_038 | 환불 완료일 대신 요청일 사용 및 날짜 경계 오류 |

위 3개 사례를 오답으로 재분류할 경우 정답률은 다음과 같다.

- 응답 가능 문항: 26/40 (65.0%)
- 전체 문항: 36/50 (72.0%)

이는 확인된 의미적 오류만 반영한 보조 지표이며, 공식 Execution Accuracy를 대체하지 않는다.

#### 평가 보고서

`data/evaluation/llm_evaluation/text_to_sql_qwen3_5_4b_v1.json`

---

### V2 — Instruction Refinement (Planned)

#### 개선 목적

V1 평가에서 발견된 SQL 문법 위반, 스키마 활용 오류, 집계 조건 누락 및 기간 해석 오류를 개선한다.

#### 개선 예정 사항

- 집계 함수의 NULL 처리 규칙 명확화
- 금지 문법을 대체할 수 있는 허용 문법 안내
- View별 원본 컬럼 사용 규칙 강화
- GROUP BY 및 컬럼 별칭 규칙 보완
- 상위 N개 조회 시 ORDER BY와 LIMIT 사용
- 불필요한 필터 및 출력 컬럼 추가 방지
- KST 기간 경계 처리 명확화
- 이벤트별 시간 컬럼의 의미 구분
- SQL 반환 전 질문 조건 및 문법 확인 지침 추가

#### 실험 통제 조건

프롬프트를 제외한 다음 조건은 V1과 동일하게 유지한다.

- LLM 모델 및 호출 설정
- Schema Context
- 평가 데이터셋
- PostgreSQL 데이터
- SQL Validator
- SQL Executor
- Evaluation Runner 및 Metrics

#### 개선 가설

- Validation Pass Rate 향상
- Execution Success Rate 향상
- Execution Accuracy 향상
- Rejection Accuracy 유지

프롬프트 길이 증가에 따른 SQL 생성 시간 변화도 함께 측정한다.

#### 평가 결과

Pending

#### 평가 보고서

`data/evaluation/llm_evaluation/text_to_sql_qwen3_5_4b_prompt_v2.json` (예정)

#### 평가 해석 시 주의사항

V2는 V1 평가에서 발견한 실패 유형을 바탕으로 개선한다. 따라서 동일한 데이터셋을 이용한 V1과 V2의 비교는 프롬프트 개선 효과를 측정하는 실험이며, 독립적인 일반화 성능 평가로 해석하지 않는다.

### V2 — Instruction Refinement

#### 개선 사항

- SQL 생성 규칙을 스키마, 집계, 필터링, 시간 처리, 그룹 및 정렬의 5개 영역으로 재구성
- 집계 함수의 NULL 처리 규칙 명확화
- View 간 컬럼 혼용 방지 지침 강화
- 불필요한 필터 및 컬럼 별칭 사용 방지
- KST 기간 경계 및 이벤트별 시간 컬럼 구분
- ORDER BY와 LIMIT 사용 규칙 강화
- SQL 생성 예시 2개에서 5개로 확장
- SQL 반환 전 자체 확인 지침 추가

#### 평가 환경

- 평가 일자: 2026-11-25
- Model: `qwen3.5:4b`
- Prompt Version: `v2`
- 프롬프트 이외의 평가 조건은 V1과 동일하게 유지

#### 평가 결과

| Metric | V1 | V2 | Difference |
|---|---:|---:|---:|
| Generation Success Rate | 100.0% | 100.0% | 0%p |
| Validation Pass Rate | 87.5% | 90.0% | +2.5%p |
| Execution Success Rate | 85.0% | 87.5% | +2.5%p |
| Execution Accuracy | 72.5% | 75.0% | +2.5%p |
| Rejection Accuracy | 100.0% | 100.0% | 0%p |
| Overall Accuracy | 78.0% | 80.0% | +2.0%p |
| Mean Latency | 6.083s | 9.671s | +59.0% |
| P95 Latency | 8.138s | 11.399s | +40.1% |

#### 카테고리별 정확도

| Category | V1 | V2 |
|---|---:|---:|
| Basic | 70% | 70% |
| Filter | 100% | 100% |
| Group | 50% | 80% |
| Temporal Complex | 70% | 50% |
| Unsupported | 100% | 100% |

#### 실패 유형 비교

| Error Type | V1 | V2 |
|---|---:|---:|
| Validation Error | 5 | 4 |
| Execution Error | 1 | 1 |
| Result Mismatch | 5 | 5 |
| Total | 11 | 10 |

#### 문항별 변화

- 오답에서 정답으로 개선: 4건 (sql_008, sql_022, sql_026, sql_029)
- 정답에서 오답으로 변경: 3건 (sql_001, sql_032, sql_040)
- 지속된 오답: 7건

#### 의미적 정확성 검토

V1에서 확인된 거짓 양성 3건 중 2건이 개선되었다.

- sql_012: 평균 집계 함수 누락 문제 지속
- sql_033: 전투 종료 시각 대신 시작 시각을 사용하도록 개선
- sql_038: 환불 완료일 기준 조회 및 날짜 경계 처리 개선

| Metric | V1 | V2 |
|---|---:|---:|
| 확인된 거짓 양성 | 3건 | 1건 |
| 수동 보정 정답 수 | 26/40 | 29/40 |
| 수동 보정 정답률 | 65.0% | 72.5% |
| 수동 보정 전체 정답률 | 72.0% | 78.0% |

수동 보정 결과는 확인된 의미적 오류만 반영한 보조 지표이며, 공식 Execution Accuracy를 대체하지 않는다.

#### 남은 문제점

- 금지 SQL 문법인 IN 및 IS NOT NULL 사용
- 존재하지 않는 컬럼 생성
- 불필요한 환불 상태 필터 추가
- 날짜 범위 종료 경계 오류
- 특정 날짜 조회 조건 누락
- 평균 집계 함수 누락
- SQL 생성 시간 증가

#### 최종 채택 결정

**Default Prompt Version: v2**

V2는 V1보다 SQL 생성 시간이 증가하고 기간 및 복합 조건 처리 성능이 하락했다.

그러나 SQL 검증 및 실행 성공률, 그룹별 집계 정확도, 실행 결과 정확도와 확인된 의미적 정확성이 개선되었다. 게임 운영 데이터 분석 Agent에서는 분석 결과의 정확성을 우선하므로 V2를 기본 프롬프트로 채택한다.

V1은 재현성 확보 및 향후 비교 평가를 위해 보존한다.

#### 평가의 한계

- 동일한 50문항을 기반으로 프롬프트를 개선하고 재평가했으므로 독립적인 일반화 성능을 보장하지 않는다.
- 단일 데이터베이스에서 실행 결과를 비교하므로 의미적으로 잘못된 SQL이 정답으로 판정될 수 있다.
- 각 프롬프트 버전을 한 차례씩 평가했으므로 응답 시간 차이를 전적으로 프롬프트 변경의 영향으로 해석할 수 없다.

#### 향후 개선 방향

- 다른 LLM 모델과의 성능 비교
- SQL 생성 실패 시 제한적 재시도
- 날짜 및 시간 조건 처리 개선
- 독립적인 평가 데이터셋 구축
- 의미적 정확성 평가 방식 개선

현재 MVP에서는 추가 프롬프트 튜닝을 중단하고 Agent 통합을 우선한다.

#### 평가 보고서

`data/evaluation/llm_evaluation/text_to_sql_qwen3_5_4b_prompt_v2.json`