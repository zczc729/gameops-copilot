# GameOps Copilot Phase 8 · 결정론적 시각화 구현 및 검증 보고서

> 역사적 검증 보고서의 공개판입니다. 보관 원자료와 실행 당시 환경은 기술 문서 인덱스에서 확인할 수 있습니다. [기술 문서와 보관 범위](../../docs/README.md#보관-자료)

검증일 **2026-12-08 (Asia/Seoul)**

## 1. Executive Summary

기존 LangGraph가 최종 답변에 사용한 SQL 행을 바탕으로 `POST /api/v1/ask`에서 **KPI·Bar·일별 Line·집계 Table** 중 하나를 반환한다. 시각화가 생략되면 성공 응답의 `visualization`은 `null`이다. Phase 6 보관 실행 **30건**에서 **KPI 1·Bar 1·Table 2**를 생성했다. 생성된 **4/4**의 원본 수치·행 매핑·집계·단위·SQL View 출처가 일치했다. 전체 30건의 반복 출력과 근거 불변성을 확인했고 예외는 0건이었다. Line은 합성 테스트 및 FastAPI 응답 예시에서 검증했다.

신규 자동화 **142/142**, API **182/182** 결과를 확인했다. 전체 회귀와 역사적 기준 비교는 19절에 기록한다. Frontend는 이 응답 계약으로 개발을 시작할 수 있다. Phase 8 전체 판정에는 Frontend와 실제 서비스 통합 검증이 남아 있다. [Frontend 계약](../../docs/VISUALIZATION_API_CONTRACT.md)

## 2. 작업 목적 및 범위

운영 분석 화면에 답변과 같은 SQL 근거를 표시한다. 백엔드 후처리, 응답 모델, FastAPI 연동, 단위·통합 테스트와 오프라인 아카이브 재사용까지 수행했다. 구현 이전에 프로젝트 상태·스키마·시드, Phase 6 E2E와 Provenance, Evidence Processing 비교, Phase 7 감사·회귀·Smoke Test를 확인했다. Frontend 및 모델 추론은 이번 검증 범위에서 제외했다. 프로젝트 맥락 (별도 보관) · [DB 스키마](../../db/schema.sql) · [Phase 7 회귀 보고서](GameOps_Copilot_API_Remediation_and_Regression_Report.ko.md)

## 3. 기존 Evidence 구조 분석

`SQLExecutor`는 검증 및 정규화를 끝낸 `executed_sql`과 DB 드라이버가 반환한 값을 `SQLExecutionResult`에 저장한다. 최대 500행과 직렬화 크기 제한으로 행이 제외되면 `truncated`를 기록한다. `AnswerContext`는 원본 행의 순서를 유지하며 실제 입력 예산에 들어가는 행을 선택하고 `original_row_count`, `included_row_count`, `context_truncated`를 남긴다.

Answer Node가 반환하는 `ProcessedAnswerEvidence`에는 준비된 SQL·RAG 근거, SQL 투영 메타데이터와 전달 완전성, 파생 계산, RAG 메타데이터가 들어 있다. 기존 Evidence Validator가 컨텍스트와 근거의 대응을 확인한 뒤 답변 생성이 시작된다. 답변의 SQL 출처는 같은 준비 근거의 실행문을 사용해 추가된다. 따라서 시각화에서 최종 구조화 근거를 선택하면, Executor에 있었지만 답변에 전달되지 않은 행을 섞는 오류를 막을 수 있다. 사용자에게 제공된 답변 문자열은 시각화의 입력으로 읽지 않는다. [Executor](../../src/sql_tool/sql_executor.py) · [Answer Context](../../src/agent/answer_context.py) · [Answer Node](../../src/agent/answer_node.py) · [Provenance](../../src/agent/answer_provenance.py)

## 4. 결정론적 시각화 아키텍처

```text
LangGraph.invoke
  ├─ final_answer ────────────────────────────┐
  └─ answer_evidence → Visualization Builder ┤
                                              v
                               AgentResult → AskResponse
```

LangGraph의 invoke가 끝난 뒤 Service에서 독립 Builder를 호출한다. 실행된 SQL에 연산·대상·출처가, payload에 자료형과 값이 들어 있으므로 이 단계를 Python 규칙으로 처리한다. 모델을 호출하면 이미 확인할 수 있는 값이나 라벨을 다시 해석하게 되고, 출력 변동과 호출 비용이 생긴다. Builder는 메모리에서 SQL AST와 선택된 행을 검토하며 같은 입력의 출력은 정렬 규칙까지 같다.

## 5. 입력 및 출력 데이터 계약

| 구분 | 구현 |
|---|---|
| 입력 | `ProcessedAnswerEvidence \| None`. `PreparedSQLEvidence.status, query, payload`와 `sql_completeness, sql_metadata`를 사용한다. |
| SQL payload | `columns`와 `rows`의 대응 및 두 잘림 플래그, 포함/반환 행 수를 확인한다. |
| Builder 결과 | Pydantic 시각화 1개 또는 내부 `OmissionReason`. API는 생략 사유를 직렬화하지 않는다. |
| 공통 출력 | 유형, 제목, 출처 View 1개, `scope.row_count`·`has_filters`·`sql_limit`. |
| 범위 해석 | `row_count`는 시각화에 사용한 SQL 결과의 행 수다. 명시 LIMIT는 원래 쿼리 범위에 속한다. `has_filters`는 WHERE의 존재 여부를 전달한다. |
| 크기 | 최대 50행, 최대 6개 측정값, 범주 키 최대 64자. |

## 6. 시각화 유형별 선택 정책

| 유형 | 생성 조건과 데이터 순서 |
|---|---|
| KPI | GROUP BY 없이 SQL 집계만 한 행에 있으며 모든 값이 유효해야 한다. `COUNT(*)`, 검증 가능한 컬럼의 COUNT와 승인된 SUM·AVG·MIN·MAX를 지원한다. 측정값은 SELECT 순서다. |
| Bar | 승인된 범주 컬럼 1개를 그룹화하고 검증된 집계 1개가 있다. 좌표가 안전하고 범주 키가 고유하면 SQL 반환 순서를 따른다. SQL LIMIT가 있어도 `sql_limit`를 표시하고 반환 범주만 그린다. |
| Line | KST 일자 컬럼 1개를 그룹화한 집계 1개, 고유 날짜 2개 이상, 안전한 좌표가 필요하다. 일자 오름차순으로 정렬하고 연속되지 않은 구간은 `segment_start`를 표시한다. |
| Table | 같은 단일 그룹에서 복수 집계, 소수 정밀도 때문에 좌표 변환이 어려운 값, 또는 하루 관측만 있는 경우에 사용한다. 범주 순서와 측정값의 열 대응을 유지한다. 날짜는 Line과 같은 순서를 사용한다. |
| Donut | 보류했다. 단일 범주의 상호 배타성, 합산 가능성, 전체 분모와 범위는 이 MVP의 실행 SQL·메타데이터로 일반적으로 증명할 수 없다. |

단일 그룹의 컬럼은 소스 View·정의까지 확인한다. 예를 들어 상품 코드는 커머스 View의 `product_code`, 플랫폼은 해당 View의 승인된 `platform`, 세션 시작일은 서울 시간대로 정의된 `started_day_kst`다. 커머스 금액은 WHERE의 필수 AND 조건이 `payment/succeeded` 또는 `refund/completed`를 보장할 때 해당 금액 레이블을 부여한다. 다른 기간 범위나 임의 조건은 제목에 추론해 넣지 않는다. COUNT의 기준은 View의 행 단위 또는 허용된 COUNT의 원본 컬럼에 따른다. 고유 접속 사용자 수는 DISTINCT로 표시하고, 기간이나 플랫폼을 넘겨 합친 숫자를 산출하지 않는다. [정적 SQL 의미](../../src/agent/semantic_metadata.py) · [Builder 정책](../../src/visualization/builder.py)

## 7. 시각화 제외 정책

- SQL이 미요청·거부·생성 실패·검증 실패·실행 실패였거나 최종 SQL 근거가 제공되지 않은 경우
- 실제 0행, Executor 또는 Answer Context 잘림, 불완전한 카운트, 중복 또는 누락된 열·키, 행·측정값 상한 초과
- 상세 결과, 승인되지 않은 WHERE 컬럼, 결과에 포함되지 않은 정렬 기준, 서브쿼리, 복합 그룹, 알려지지 않은 집계·단위·시간 단위
- 원본 NULL, Boolean, 숫자처럼 보이는 문자열, NaN 또는 Infinity, JavaScript 지원 범위 초과, 부적합한 범주 코드와 날짜

빈 모집단의 `COUNT(*) = 0`은 실제 집계 결과로 출력할 수 있다. 같은 결과에 원본 NULL 집계가 섞이면 시각화 전체를 생략해 일부 열만 빠진 분석으로 표시되는 상황을 막는다. [제외 조건 테스트](../../tests/visualization/test_builder.py)

## 8. 수치 정밀도 및 JSON 직렬화 정책

- 정수와 원본 유한 부동소수점은 절대값 `2**53 - 1` 이내에서 JSON number로 반환한다. COUNT는 음수가 아닌 실제 정수만 허용한다. Boolean은 제외한다.
- PostgreSQL `numeric`에서 온 `Decimal`은 KPI/Table에서 원본의 문자열 표현을 사용한다. 소수 자릿수와 지수를 유지하며 최대 80자, 지수 절대값 999 이내, 수치 절대값은 같은 안전 범위로 제한한다.
- Bar/Line 좌표용 Decimal은 Float 변환 역변환 `Decimal.from_float`가 원본과 정확히 같을 때만 숫자로 전달한다. `0.125`는 좌표를 사용할 수 있으며, `0.1`이나 긴 AVG는 정확한 문자열 Table을 사용할 수 있다. JavaScript에서 원래 IEEE 754 값이 그대로 유지되는 Python Float도 지원한다.
- `date`는 `YYYY-MM-DD`로 직렬화하고 실제 KST 일자 컬럼에만 사용한다. `datetime`은 시간 단위 또는 시각의 의미가 섞이지 않도록 Line 차원에서 제외한다.
- 단위 환산, 반올림에 의한 좌표 보정, 결측값 대입, 집계 재계산을 수행하지 않는다.

## 9. 실제 Production Code 구현

| 변경 | 파일 |
|---|---|
| 시각화 패키지 추가 | [__init__.py](../../src/visualization/__init__.py) |
| 응답 계약과 검증기 | [models.py](../../src/visualization/models.py) |
| SQL 근거 및 시각화 선택 | [builder.py](../../src/visualization/builder.py) |
| Graph 바깥 후처리 | [agent_service.py](../../src/services/agent_service.py) |
| FastAPI 정상 응답 및 경로 | [schemas.py](../../src/api/schemas.py) · [routes.py](../../src/api/routes.py) |

## 10. 핵심 함수 및 데이터 모델

`build_visualization`은 완료 상태와 payload의 행 수를 먼저 확인한다. 이후 현재 코드의 SQL SELECT 파서와 컬럼 해석 함수를 재사용해 단일 소스와 단일 그룹을 판단한다. 각 실행 Projection을 `SQLProjectionMetadata`와 같은 순서로 대조하고, 현재 답변의 출처 구성 함수를 재사용한다. 레이블은 실행이 확인된 연산과 뷰·원본 컬럼에서 정한다. 임의 별칭은 API에 싣지 않는다.

`Visualization`은 `type`을 discriminator로 쓰는 Pydantic V2 Union이다. 각 모델에서 strict 모드와 추가 필드 금지를 적용하고 필수 필드, 단위, 숫자 범위, 행 수, 고유 키와 날짜 순서, Line 선분 표시, Table 열 길이를 검증한다.

## 11. AgentService 연동

`AgentService.run`은 기존 Lock 안에서 Graph를 한 번 invoke한다. SQL/Both 결과의 `answer_evidence`를 같은 Lock 안에서 후처리하고 RAG는 생략한다. 예상된 생략은 정상 결과로 처리한다. 예상 밖 Builder 예외는 `visualization_build_failed`와 경로만 기록한 뒤 원래 답변을 반환한다. `elapsed_ms`는 기존과 같은 Graph 실행 시간을 계측한다. 실제 HTTP 응답 지연에는 Builder와 직렬화 시간이 더해질 수 있다. 동시 요청은 Builder 실행 중에도 기존 503 `AGENT_BUSY`를 받는다.

## 12. API 응답 계약 변경

기존 `request_id`, `status`, `route`, `answer`, `elapsed_ms`를 유지하고 필수 nullable `visualization`을 확장했다. FastAPI OpenAPI가 성공 스키마에서 네 유형을 생성하며 오류 응답은 동일한 `ErrorResponse`를 사용한다. `answer`와 `X-Request-ID` 동작은 기존 API 테스트와 새 통합 테스트로 확인했다. [TypeScript 타입과 HTTP 예시](../../docs/VISUALIZATION_API_CONTRACT.md)

## 13. 보안 및 데이터 노출 제한

Builder는 RAG 내용을 호출하거나 응답에 담지 않고, SQL 원문·조건값·LLM 별칭·전체 AgentState·상세 행도 내보내지 않는다. 소스 View·범주·측정값의 원본 열 이름과 집계 결과만 범위를 확인해 반환한다. 사용자를 식별하는 컬럼 기준의 필터, 그룹, 상세 출력과 비공개 집계식에 의한 정렬은 제외한다. `COUNT(DISTINCT user_id)`처럼 집계 의미가 확인되는 결과는 정수만 전달한다. 로그에는 예외 메시지나 질문을 넣지 않는다. 이 정책의 범위는 시각화에 추가되는 데이터다.

## 14. 기존 Agent 기능 보존

Router V1, SQL V2, Answer V2, Legacy Answer Context, Gemma 4 E4B, BGE-M3, Qwen3-Reranker-0.6B, LangGraph 구성, Evidence Processing·Validation·Provenance, Context Window 8,192 구성과 Reader 경계를 유지했다. Graph·SQL·RAG 실행을 추가하거나 재시도하는 경로를 도입하지 않았다. 신규 API 테스트는 호출당 Fake Graph invoke 1회를 확인했다. Phase 7 보존 목록의 기존 소스·DB 파일 180개 중 해시 변경은 Service와 API 파일 3개뿐이었다. 시각화 사용으로 SQL 또는 최종 답변의 의미적 정확성이 향상됐다는 결론은 이 검증 범위 밖이다.

## 15. 자동화 테스트 설계

- [Builder 테스트](../../tests/visualization/test_builder.py)는 지원 연산과 범주, 정렬과 간격, Top-N, NULL/수치의 제외, 민감한 필터와 원본 불변성을 검사한다.
- [모델 테스트](../../tests/visualization/test_models.py)는 네 유형의 JSON 왕복, 유효성 검증, 제한과 discriminator를 검사한다.
- [API 통합 테스트](../../tests/api/test_visualization.py)는 SQL·RAG·Both, 내·외부의 생략 처리, 원래 답변과 UUID, 안전한 로그, Builder 실행 중 Lock과 회복, OpenAPI를 검증한다.
- 기존 [엔드포인트](../../tests/api/test_endpoints.py)·[스키마](../../tests/api/test_schemas.py)·[OpenAPI](../../tests/api/test_openapi.py) 테스트의 정상 응답 필드 기대값을 확장했다. 기존 오류·보안·동시성 테스트를 유지했다.

신규 Builder·모델 **135건**, 신규 API **7건**, 기존 API **175건**이다. DB와 모델이 필요 없는 통합 실행에서 합계 **317/317**이 통과했다.

## 16. 실제 보관 Evidence 기반 검증

Phase 6 `20261207_152412_442b16a3ce9d`의 `results.json` 30개 레코드를 읽었다. 29개는 보관된 최종 Evidence를 Python dataclass로 역직렬화했다. 1개는 실제 실행에서도 최종 Evidence가 없어 `None`으로 확인했다. 보관된 SQL 성공 케이스에서는 선택된 행이 Executor의 실제 반환 행 prefix와 일치하는지, 실행 SQL과 크기·잘림 기록이 맞는지를 대조했다. 값은 저장된 타입 태그를 따라 Decimal·date·datetime으로 복원했다. SQL 답변 문자열을 파싱하거나 재구성한 수치를 넣지 않았다.

Phase 7 Smoke `20261208_112833_8ae86db38fb6`에는 HTTP 응답 및 출처 관측이 있으나 Builder 입력으로 쓸 최종 SQL payload가 없다. 대표 KPI·Bar·Table 검증에는 Phase 6 구조화 근거를 사용했다. 합성 Line fixture는 모델·API 검증에 사용했으며 실제 보관 성과 집계에서 제외했다.

```sh
PYTHONDONTWRITEBYTECODE=1 ./gameops/bin/python -m scripts.evaluate_visualization
```

[오프라인 실행기](../../scripts/evaluate_visualization.py) · Phase 6 보관 실행 (별도 보관) · Phase 7 Smoke 산출물 (별도 보관)

## 17. 유형별 생성 및 미생성 결과

| 문항 | 유형 | 반환값·의미 확인 |
|---|---|---|
| `E2E1_003` | KPI | 도전 **11건**, 소비 스태미나 합계 **220**. `ops.v_stage_attempt_details`. |
| `E2E1_005` | Table | 9월 30일 **60건 / 1892.8833333333333333초**, 10월 1일 **56건 / 2221.3392857142857143초**. `ops.v_session_details`, KST. 단위가 다른 두 집계를 같은 행에 보존했다. |
| `E2E1_008` | Table | Android **11 / 8 / 98.000000초**, iOS **12 / 8 / 29.000000초**. 강제 종료 건수·재접속 기록 건수·최소 재접속 시간, `ops.v_crash_event_details`. |
| `E2E1_023` | Bar | `ADENA_GACHA_PACK` **66,000 KRW**, `DIAMOND_MEDIUM` **23,800 KRW**. `ops.v_commerce_events`, 명시 LIMIT 2, 반환 순서 유지. |

생성 통계는 **4/30**, KPI 1·Bar 1·Line 0·Table 2다. 수치·행 범주 대응·출처·집계 및 단위·JSON 왕복은 항목별 **4/4**였다. 생성된 네 건의 제목·단위·유형·범위를 보관 SQL과 수동으로 비교한 결과, 검증 표본에서 의미적으로 부적절한 시각화는 **0건**이었다. 반복 시 결과 일치와 입력 불변성은 각각 **30/30**이었다.

| 미생성 사유 | 건수 | 확인 사례 |
|---|---:|---|
| SQL 미요청 | 9 | `E2E1_016` 등 RAG 단독 |
| SQL 생성 거부 | 8 | `E2E1_004` 등 |
| 미지원 복합 그룹 | 3 | `E2E1_001`, `E2E1_002`, `E2E1_025` |
| 최종 Evidence 없음 | 1 | `E2E1_017` |
| SQL 실행 실패 | 1 | `E2E1_022` |
| 조회 0행 | 1 | `E2E1_006` |
| Executor·Context 둘 다 잘림 | 1 | `E2E1_009`, 반환 500행 중 답변에 216행 |
| 무집계 상세 조회 | 1 | `E2E1_024`, 개별 결제 행 |
| NULL 집계 포함 | 1 | `E2E1_027`, 고유 사용자 0과 최댓값 NULL |
| **합계** | **26** | |

## 18. 처리 시간 및 비용

Phase 6 보관 입력 30개에 대한 Builder 1차 호출 계측이다. 파일 읽기, 직렬화, 반복 호출과 사후 대조는 제외했다. 신규 추론·SQL 조회·RAG 검색은 각각 **0회**였다.

| 호출 | 합계 | 중앙값 | p95 | 최댓값 |
|---:|---:|---:|---:|---:|
| 30 | 29.88 ms | 0.0018 ms | 1.02 ms | 23.34 ms |

한 번의 프로세스에서 측정한 표본이며 초기화 비용을 포함한다. RAG·거부 등 즉시 생략하는 입력도 포함되어 전체 중앙값은 차트를 생성하는 요청만의 중앙값과 다르다.

## 19. 전체 Regression 결과

Python은 프로젝트 `./gameops/bin/python`을 사용했다. 기존 pytest 가드가 임시 DB를 생성하도록 PostgreSQL **16.14** tmpfs 컨테이너의 IPv6 루프백을 사용했다. Reader Provenance와 Deterministic Compute에는 별도의 임시 컨테이너와 기존 Reader 프로비저닝·합성 시드를 적용했다. 공식 평가 DB와 기존 개발 DB에 접속하거나 데이터를 수정하지 않았다.

| 범위 | 수집 | 통과 | 실패 | 오류 | Xfail | Skip |
|---|---:|---:|---:|---:|---:|---:|
| 신규 Visualization 모델·Builder | 135 | 135 | 0 | 0 | 0 | 0 |
| API 전체 | 182 | 182 | 0 | 0 | 0 | 0 |
| 기존 Agent·Client·Context·평가 도구 | 996 | 986 | 1 | 8 | 1 | 0 |
| Phase 7 전체 기준 | 7,625 | 7,615 | 1 | 8 | 1 | 0 |
| Phase 8 전체 `tests/` | **7,767** | **7,757** | **1** | **8** | **1** | **0** |

전체 실행은 **234.03초**, 종료 코드 1이다. Phase 7의 전체 JUnit과 대조해 기존 ID 7,625개의 결과 분류가 모두 동일함을 확인했다. 추가된 ID 142개가 통과했고, 기존 ID의 제거와 신규 회귀는 0건이다. 테스트 DB와 컨테이너 두 개를 실행 뒤 정리했다.

`tests/test_answer_prompt_context_benchmark.py`의 기존 실패 1건은 `test_archived_response_tampering_is_rejected`다. 예상한 응답 변조 검사보다 앞선 `Historical source or Evidence Processing implementation differs.` 검사에서 중단된다. 같은 파일의 준비 fixture가 오류 8건의 원인이다.

- `test_fixed_sample_reuses_36_responses_and_historical_judgments`
- `test_full_message_measurement_and_pair_controls`
- `test_execution_plan_reproducible_and_alternates`
- `test_runtime_uses_empty_messages_and_checks_historical_window`
- `test_live_capture_saves_length_and_http_failures_then_continues`
- `test_cli_saves_new_run_without_opening_generation_client[False-True-blocked]`
- `test_cli_saves_new_run_without_opening_generation_client[True-True-blocked]`
- `test_cli_saves_new_run_without_opening_generation_client[False-False-preflight_completed]`

기존 Xfail은 `tests/test_router_response_format_poc.py::test_router_v3_matches_historical_poc_bytes`의 역사적 Router V3 PoC 바이트 불일치다. [Phase 7 기준 테스트 및 원인](GameOps_Copilot_API_Remediation_and_Regression_Report.ko.md#13-전체-regression-결과)

## 20. 발견된 결함과 해결 방법

기존 OpenAPI 계약 테스트가 정확한 성공 응답 필드 집합을 검사해 새 필드를 처음에 거부했다. 성공 스키마에서 필수 nullable 필드를 명시하고 기존 테스트의 기대 필드 집합을 확장했다. 모델 단위 테스트와 실제 HTTP 테스트에서 올바른 discriminator와 `null` 직렬화를 확인했다.

현재 SQL Validator가 `DATE_TRUNC`에 해당하는 AST 함수와 계산식 GROUP BY를 허용하지 않는 것을 실행으로 확인했다. 시간 단위 시각화를 위해 운영 검증 범위를 넓히면 기존 SQL 실행 경계가 바뀐다. 따라서 KST 일자 컬럼을 그대로 사용하는 구현으로 범위를 정했다. 별칭·값의 문자열 형태만으로 시간을 추정하지 않는다.

## 21. 수용 기준별 판정

| 기준 | 판정 및 근거 |
|---|---|
| 원본 수치·출처·집계·단위 보존 | 통과. 보관 근거에서 생성한 4/4가 일치했다. |
| 결정론과 근거 불변성 | 통과. 30/30에서 두 번의 출력이 같았고 전후 근거가 같았다. |
| 미지원·잘린 결과·비정상 수치 제외 | 통과. 보관 샘플과 별도 경계 테스트로 확인했다. |
| 부적절한 시각화 0건 | 검증된 보관 출력 4건과 신규 자동화 범위에서 통과했다. |
| 추가 모델·SQL·RAG 실행 0 | 통과. Builder는 보관 데이터로 실행했으며 Fake Graph 호출 1회를 별도 확인했다. |
| 원래 답변·Graph 실행·Request ID | 통과. 기존 및 신규 API 검증에서 확인했다. |
| 성공·오류 계약과 Lock | 통과. 성공 응답의 필드를 추가했고 공통 오류와 Builder 실행 중 503을 확인했다. |
| 자동화 및 신규 회귀 | 통과. 신규 142/142 통과, Phase 7 전체 기준과 비교한 신규 회귀 0건. |
| 보관 평가 무결성 | Phase 6·7 대표 실행 17개 파일의 작업 전후 SHA-256을 비교했다. Phase 7의 평가 데이터 목록 257개도 기존 해시와 일치했다. Phase 6 Manifest에서 `CURRENT_STATUS.md`의 불일치는 작업 시작 때 이미 존재했다. 이 작업은 상태 문서와 Manifest를 수정하지 않았다. |
| 운영 및 공식 평가 DB 변경 | 0건. 모든 DB 테스트는 새 컨테이너의 임시 DB와 합성 시드에 한정했다. |
| 실제 서비스 통합 | 미검증. 모델·실제 서비스 기동·Frontend 참조 렌더링은 후속 범위다. |

## 22. 현재 한계 및 향후 확장 방향

시간 단위 Line에는 검증 가능한 시간 버킷 컬럼과 시간대 계약이 필요하다. 실제 누락 날짜는 인터페이스의 선분 분리로 표현한다. 다중 그룹, 복합 지표, 분모와 범주 배타성이 증명되지 않는 Donut은 현재 범위에서 보류한다. 더 많은 조회 결과를 지원하려면 차트 생성 비율보다 서비스가 승인한 범주·집계 및 민감도 정책부터 확정해야 한다.

시각화는 SQL이 실제로 반환한 결과를 전달한다. 잘못 선택된 기간·필터·집계와 같은 질문 의도 불일치는 시각화가 적용된 뒤에도 별도 E2E 의미 평가의 대상이다. 이번 보관 샘플의 결과를 전체 운영 질문으로 일반화할 수 없다.

## 23. Frontend 개발 연동 가이드

타입이 없으면 기존 답변을 렌더링하고, 타입이 있으면 `visualization.type`으로 분기한다. 정확한 Decimal 문자열은 표시 데이터로 유지하고 좌표에는 Bar/Line의 숫자만 전달한다. Line의 `segment_start` 기준으로 Recharts의 선분을 나누며 누락일을 보간하지 않는다. `scope.sql_limit`가 있으면 조회 제한으로 표기하고 구성비·합계·새 순위를 계산하지 않는다. 각 시각화에서 `source_views` 및 측정 단위를 표시한다. [Frontend 계약](../../docs/VISUALIZATION_API_CONTRACT.md)

## 24. 최종 판정

**시각화 백엔드 구현 및 오프라인 검증을 완료했다.** 보관 근거에서 출력된 결과가 실제 SQL 값과 출처에 일치했고 FastAPI 응답 경로와 실패 시 답변 보존을 검증했다. Phase 8 전체는 Frontend 개발과 실제 서비스 통합 검증 이후에 판정한다.
