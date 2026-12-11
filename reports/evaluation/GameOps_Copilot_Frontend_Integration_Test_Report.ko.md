# GameOps Copilot Phase 8C 실제 서비스 통합 검증

> 역사적 검증 보고서의 공개판입니다. 보관 원자료와 실행 당시 환경은 기술 문서 인덱스에서 확인할 수 있습니다. [기술 문서와 보관 범위](../../docs/README.md#보관-자료)

실행 ID `20261208_124428_9b1a71770b3c` · 2026-12-08 12:48:59–12:53:20 KST · macOS arm64 로컬 환경

## 1. Executive Summary

**서비스 통합 5/5 통과, Phase 8 완료 보류.** 실제 Google Chrome에서 Production Build를 열고 Vite Preview, FastAPI, LangGraph, 공식 PostgreSQL, Ollama 및 로컬 RAG를 연결했다. 다섯 분석이 HTTP 200으로 완료됐고 기대 Route, 답변의 필수 사실과 출처, 시각화 유형이 모두 일치했다. 같은 실행에서 얻은 최종 Evidence와 KPI·Bar·Table·Line의 값, 단위, 행·열 매핑을 대조했다. RAG 단독의 시각화는 `null`이었다.

실제 Line은 KST 일자, 두 측정값과 연결 선분을 올바르게 표시했다. 첫 점의 마우스 Tooltip이 한 번 실패했고 별도 컴포넌트 검사에서 플롯 경계의 재현 조건을 확인했다. 성공 화면의 전용 Request ID 복사 버튼 누락과 favicon 404도 확인했다. 다섯 Graph에서 실제 생성 호출은 **14회**였다. 운영 소스와 공식 DB, 기존 평가 아티팩트의 무결성을 확인했으며 검증용 서버의 포트는 모두 반환됐다. 실행 요약 (별도 보관) · 실행 메타데이터 (별도 보관)

## 2. 기존 Backend 및 Frontend 검증 Baseline

| 검증 범위 | 기존 결과 |
|---|---:|
| Phase 8A 전체 pytest | 7,757/7,767 통과 |
| Phase 8A API | 182/182 통과 |
| Phase 8A 추가 시각화 회귀 | 142/142 통과 |
| Phase 8A 신규 회귀 | 0건 |
| Phase 8B Vitest | 29/29 통과 |
| Phase 8B Playwright | 14/14 통과 |
| Phase 8B TypeScript, ESLint | TypeScript 오류 0건, ESLint 오류·경고 0건 |
| Phase 8B Production Build | 성공 |

기존 전체 pytest의 Answer V4 관련 실패 1건·오류 8건, Router V3 PoC Xfail 1건은 8A에 기록돼 있다. 8B의 Playwright는 API 계약 fixture로 검증했다. 8C에서는 기존 lockfile과 설치 환경으로 TypeScript 검사를 포함한 Production Build를 실행해 성공했다. 운영 코드가 동일해 전체 pytest와 8B fixture 검증은 재실행 범위에서 제외했다. [Phase 8A 보고서](GameOps_Copilot_Visualization_Implementation_and_Test_Report.ko.md) · [Phase 8B 보고서](GameOps_Copilot_Frontend_Implementation_and_Test_Report.ko.md) · 이번 빌드 로그 (별도 보관)

## 3. 실제 통합 실행 환경

| 계층 | 실행 환경 |
|---|---|
| 브라우저 | Google Chrome 158.0.8127.88 headless, Playwright 1.65.2, 1440×1050 및 390×844, ko-KR, Asia/Seoul |
| Frontend | Node 22.23.2, npm 12.0.2, Vite 8.4.1 Preview `127.0.0.1:4173` |
| API | 프로젝트 `./gameops/bin/python` 3.12.3, FastAPI 0.165.2, Uvicorn 0.55.0, `127.0.0.1:8000`, h11, 단일 Worker, reload 비활성 |
| Agent | LangGraph 1.2.24, 동시 실행 한도 1, SDK 재시도 0, Timeout 120초 |
| DB | PostgreSQL 16.14, `127.0.0.1:5433/gameops`, SQL·RAG 전용 Reader |
| Ollama | 0.40.21, MLX, `127.0.0.1:11435`, 로컬 `gemma4:e4b`, Cloud 비활성, 실제 Context 8,192 |
| Agent 설정 | Router V1, Text-to-SQL V2, Answer V2, Legacy Answer Context, Answer Provenance, 기존 Visualization Builder |
| RAG | 로컬 BGE-M3 및 Qwen3-Reranker-0.6B, MPS, 운영 문서 6개의 임베딩 배열 6×1,024 |

개발 서버와 Preview가 같은 Vite 프록시 맵을 사용하고 대상이 `127.0.0.1:8000`임을 소스에서 확인했다. 이번 실행에서 실측한 프록시는 Preview다. 런타임 SDK는 환경 프록시를 사용하지 않도록 설정됐고, 관측한 Ollama HTTP 전송에도 `trust_env=false`가 기록됐다. 원본 ASGI 앱을 그대로 실행했으며 Playwright는 클릭·입력과 Network 관측을 수행했다. Mock, 요청 가로채기, Graph 교체 및 Dependency Override 사용은 0건이었다. 환경 정보 (별도 보관) · 사전 검증 (별도 보관) · 브라우저 실행기 (별도 보관)

## 4. Preflight 결과

- 공식 Snapshot `gameops-eval-5433-20261127T170148+0900`의 클러스터·DB·컨테이너 식별자와 테이블 24개, 뷰 7개, 시퀀스 19개 지문이 Manifest와 일치했다. 함께 보관된 375,628바이트 덤프의 SHA-256도 일치했다. 공식 Manifest (별도 보관) · 덤프 지문 확인 (별도 보관)
- `gameops_sql_reader`는 허용된 SQL 분석 뷰 6개, `gameops_rag_reader`는 `ops.v_rag_knowledge_documents` 1개만 SELECT할 수 있었다. 두 세션의 기본 및 현재 트랜잭션은 읽기 전용이고 시간대는 Asia/Seoul이다. 추가 역할 멤버십, 승격 권한 및 감사 대상 관계의 쓰기 권한은 없었다. 운영 문서 6개의 본문·메타데이터 지문을 대조했다. Reader 감사 (별도 보관)
- Phase 7 Agent 설정 및 로컬 토크나이저가 일치했다. Gemma digest `eb2177adf7646d15faead94fdad6d3e170dc8015653418a3b7d5d52a6380be5b`를 확인했다. `OLLAMA_NO_CLOUD=1`과 `OLLAMA_CONTEXT_LENGTH=8192`를 적용했으며, 실제 `/api/ps`는 시작 시와 5문항의 Answer 검증 시 모두 8,192를 반환했다. RAG 모델 로드는 오프라인 캐시를 사용했다. 캐시 참조는 각각 `5617a9f61b028005a4858fdac845db406aefb181` 및 `e61197ed45024b0ed8a2d74b80b4d909f1255473`이다. 실제 관측 이벤트 (별도 보관) · 캐시 참조 (별도 보관)
- Chrome의 초기 화면, `/health`와 `/ready`의 HTTP 200 및 `{"status":"ok"}`, `{"status":"ready"}`를 확인했다. API 명세 링크에서 FastAPI의 OpenAPI 3.1 문서와 `POST /api/v1/ask`를 확인했다. 실제 요청의 Vite URL과 Uvicorn 로그 간 연결은 12절에 기록했다. 브라우저 Network (별도 보관) · Backend 로그 (별도 보관)

## 5. 검증 질문 및 선정 근거

질문과 기대값은 12:49:00 KST에 저장하고 SHA-256으로 고정했다. Phase 6의 문항·Ground Truth·구조화된 Evidence와 Phase 7의 실제 API 결과를 검토했다. 기존 네 질문은 원문 그대로 사용했다. 질문 원문과 기대값 (별도 보관) · Phase 6 참조 Evidence (별도 보관) · [Phase 6 보고서](GameOps_Copilot_Final_End_to_End_Regression_Evaluation_Report.ko.md) · [Phase 7 보고서](GameOps_Copilot_API_Smoke_Test_Report.ko.md)

| 질문 | 선정 근거 |
|---|---|
| E2E1_003 | 도전 수와 소비 스태미나의 KPI 순서 및 단위 |
| E2E1_023 | 운영 문서와 SQL을 함께 쓰는 Both, 상위 2개 상품과 LIMIT |
| E2E1_005 | 동일 날짜 차원의 세션 수와 평균 지속 시간, Decimal이 담긴 Table |
| E2E1_016 | 두 공지 비교와 RAG 단독의 `visualization: null` |
| PH8C_LINE_001 | 기존 평가의 일별 문항은 복수 지표를 요청했다. E2E1_005의 시간 구간에서 평균을 제외해 일별 단일 집계를 검증했다. |

Line 질문의 원문은 “2026년 9월 30일 오후 6시부터 10월 1일 오후 6시 직전까지(KST) 시작한 세션의 시작일별 세션 수를 날짜 오름차순으로 알려줘.”였다. 기대값은 `2026-09-30` 60건과 `2026-10-01` 56건이다. 이 값은 E2E1_005 Ground Truth에서 확인한 뒤 추론 전에 SQL Reader로 별도 조회했다. 별도 검증 SQL 1회는 Agent 실행 비용에서 제외했다. Line 검증 SQL과 결과 (별도 보관)

## 6. 실제 분석 결과

| 질문 | HTTP | Route | 시각화 | 의미·출처 | 같은 실행 Evidence 대조 | 화면 |
|---|---:|---|---|---|---|---|
| E2E1_003 | 200 | SQL | KPI | 통과 | 통과 | 통과 |
| E2E1_023 | 200 | Both | Bar | 통과 | 통과 | 통과 |
| E2E1_005 | 200 | SQL | Table | 통과 | 통과 | 통과 |
| E2E1_016 | 200 | RAG | `null` | 통과 | SQL 미요청 및 RAG Evidence 확인 | 통과 |
| PH8C_LINE_001 | 200 | SQL | Line | 통과 | 통과 | 부분 통과 · 첫 점 Tooltip 실패 |

실제 질문 입력과 전송은 모두 Chrome에서 수행했다. `results.json`에는 질문별 원문, Request ID, HTTP 상태, 브라우저 지연, Graph 지연, 가공 전 AskResponse JSON 문자열, 파싱한 응답, Markdown DOM, 복사·화면 검사, 전체 Network 이벤트를 보존했다. 성공 응답 다섯 건의 API 스키마와 Busy 오류 스키마를 검증했다. 실행 결과 원문 (별도 보관) · 대조 결과 (별도 보관)

## 7. 답변 의미 및 출처 검증

- **E2E1_003**은 지정 반개구간에 Android 1.1.0, 버전 ID 5, 메인 1-1 도전 11건과 소비 스태미나 합계 220을 답했다. 실제 SQL과 시스템 출처가 `ops.v_stage_attempt_details`로 일치했다.
- **E2E1_023**은 픽업 배너와 별도로 판매한 아데나 픽업 소환 패키지를 식별했다. 지정 기간 성공 결제액 상위 2개는 `ADENA_GACHA_PACK` 66,000원과 `DIAMOND_MEDIUM` 23,800원이었다. SQL은 금액 내림차순과 상품 코드 오름차순을 실행했다. 응답에 표시한 RAG 문서 키 `patch-note-2026-09-26-adena-release`는 실제 근거 1이고 SQL 출처는 `ops.v_commerce_events`였다.
- **E2E1_005**는 지정된 KST 24시간 구간 안의 세션을 60건·1,892.8833333333333333초와 56건·2,221.3392857142857143초로 보고했다. 시작 이상·종료 미만 조건과 `ops.v_session_details`를 명시했다. 실제 SQL은 PostgreSQL의 `AVG(duration_seconds)`를 사용했다.
- **E2E1_016**은 9월 27일의 자동 전투 상황 표시 개선과 9월 28일 iOS 1-3 전투 연출 리소스 처리 순서 수정을 구분했다. 답변의 근거 2는 `patch-note-2026-09-27-early-stage-tuning`, 근거 1은 `incident-2026-09-28-ios-crash-fixed`였다. 근거 3은 최초 장애 안내로 쓰였다.
- **PH8C_LINE_001**은 KST 반개구간 안에서 9월 30일 60건, 10월 1일 56건과 `ops.v_session_details`를 정확히 보고했다.

이 판정은 HTTP 상태와 별도로, 저장된 실제 최종 답변을 사전 확정 필수 사실, 이번 실행의 SQL 및 RAG 근거에 대조한 결과다. 의미 검토 기록 (별도 보관) · 같은 실행의 최종 Evidence (별도 보관)

## 8. Visualization 정확성

CPython `sys.monitoring`으로 기존 Phase 7 관측기를 확장했다. Graph가 반환한 `answer_evidence`에서 실제 SQL, 최종 포함 행, 컬럼·단위 메타데이터, RAG 출처를 기록했다. API 계약에 필드를 추가하지 않았다. Request ID별로 같은 실행 Evidence와 AskResponse를 직접 대조하고, 별도로 API와 DOM을 비교했다. 관측기 (별도 보관) · 정확성 대조 (별도 보관)

| 유형 | Evidence → API → 화면 확인 |
|---|---|
| KPI | SQL 열 순서대로 11건수, 220 스태미나. 1행, WHERE 있음, 명시 LIMIT 없음. |
| Bar | SQL 순서대로 `ADENA_GACHA_PACK` 66,000 KRW, `DIAMOND_MEDIUM` 23,800 KRW. 2행, WHERE 있음, LIMIT 2. 두 축과 두 막대 Tooltip, 차트 데이터 표를 확인했다. 별도 순위나 구성비 계산은 화면에 추가되지 않았다. |
| Table | KST 두 날짜, 60 및 56건, 고정 정밀도 문자열 `1892.8833333333333333`, `2221.3392857142857143`를 SQL, JSON, DOM에서 동일하게 확인했다. 2행, WHERE 있음, 명시 LIMIT 없음. |
| Line | 실제 KST 9월 30일 60, 10월 1일 56. SQL·API·화면 순서가 같다. `segment_start`는 `[true, false]`였고 SVG에는 점 2개를 잇는 선분 1개가 있었다. 첫 점 Tooltip만 실환경에서 미표시됐다. |
| RAG | 같은 실행의 SQL 상태 `not_requested`, HTTP `visualization: null`, DOM 시각화 패널 0개. |

네 SQL 응답의 조회 뷰, 행 수, WHERE 여부, LIMIT, 해당 단위가 실행 SQL과 일치했다. 범위 안내 문구와 Markdown의 SQL Provenance를 확인했다. Graph의 최종 답변 SHA-256은 HTTP 답변과 5/5 일치했다. KPI 0값, Line 누락 일자, Bar 동률은 이번 실환경 결과에 없었다. [실제 API 계약](../../docs/VISUALIZATION_API_CONTRACT.md) · 관측 및 대조 기록 (별도 보관)

## 9. 실제 UI 렌더링

데스크톱과 390px 폭에서 동일한 응답을 검토했다. 한국어 질문·답변, Markdown 표, SQL 출처, 상위 상품 코드와 시각화 제목·단위가 읽을 수 있는 형태로 표시됐다. 390px에서 다섯 결과 모두 문서 폭은 390px였다. Table의 SQL 표 안쪽 가로 스크롤은 62px 움직였고, Decimal 전체 값을 DOM에서 확인했다. Bar와 Line의 489px 캔버스는 326px 내부 스크롤 영역을 사용했다. Markdown 표는 좁은 폭에서 긴 Decimal을 줄바꿈하므로 정밀도는 유지되지만 한눈에 읽기는 어렵다. [Bar 데스크톱](../../docs/screenshots/sql-rag-bar.png) · Table 좁은 화면 (별도 보관) · Line 좁은 화면 (별도 보관)

일부 Both·RAG 답변에서 모델이 반환한 `**`가 그대로 보였다. 응답 원문과 Clipboard가 일치했으며 한글 조사나 따옴표와 붙은 강조 구문의 표시 문제로 관찰했다. Both 원문과 DOM (별도 보관) · RAG 좁은 화면 (별도 보관)

## 10. 사용자 입력 및 상태 관리

- 대표 질문을 선택하면 원문이 입력되고 질문창에 포커스가 이동했다. 공백과 1,001자에서는 전송이 비활성화됐고, 1,000자는 전송 가능한 상태였다. 입력 검증 중 Ask 요청은 0건이었다.
- 각 Graph 실행 중 전송 버튼과 입력창이 비활성화되고 실시간 경과 초가 표시됐다. 대기 문구는 서버 응답 대기 상태를 표시했다. 첫 Graph 실행 중 40ms 브라우저 타이머가 약 42.3ms에 실행됐고 실제 Health·Ready는 각각 HTTP 200이었다.
- 다섯 요청 본문에는 해당 질문의 `question` 필드만 있었다. 다섯 답변이 기록에 등록됐고, 새 분석 후 기존 결과를 다시 열 때 Ask 요청 수가 유지됐다. 기록 초기화 뒤 완료 기록과 선택 결과가 사라졌다.
- 다섯 답변 복사는 Markdown 원문과 일치했다. Busy의 전용 Request ID 복사는 응답 UUID와 일치했다. 성공 화면의 ID는 텍스트로 표시됐고 전용 복사 버튼은 다섯 건 모두 0개였다.

입력·상태·복사 기록 (별도 보관) · 로딩 화면 (별도 보관)

## 11. 동시 요청과 오류 처리

첫 질문의 Graph가 시작된 뒤 **1,538.328ms** 지점에 별도 Chrome 컨텍스트의 Ask가 서버에 진입했다. 해당 요청은 브라우저에서 **50.530ms**, HTTP **503 AGENT_BUSY**였다. 서버의 Ask 진입·종료가 모두 선행 Graph 실행 구간 안에 있었고 후속 요청의 Graph 시작은 0회였다. 준비 상태를 유지한 채 오류 문구, 질문 보존, 요청 ID 및 복사 동작을 확인했다. 첫 클릭 입력에는 실제 빠른 더블클릭을 사용했고, 로딩 상태의 버튼 비활성화와 기본 컨텍스트의 Ask 1회만 확인했다. 첫 클릭 뒤 레이아웃이 이동하므로 두 번째 물리 클릭이 같은 버튼을 맞혔는지는 별도로 계측하지 않았다. Busy 관측 (별도 보관) · Busy 화면 (별도 보관)

모든 Graph 반환 뒤 이번 Uvicorn을 정상 종료하고 Preview가 반환한 실제 **502 Bad Gateway**를 확인했다. Health·Ready 연결 실패, 서버 분석이 계속될 수 있다는 오류 안내, 입력 보존 및 자동 재요청 없음이 확인됐다. Busy 세션도 다섯 분석 전체 동안 후속 Ask가 없었다. TCP 강제 중단과 Lock 유지의 실측 근거는 Phase 7 기록을 사용했다. 종료 후 결과 (별도 보관) · Vite 프록시 로그 (별도 보관) · 연결 실패 화면 (별도 보관)

## 12. Request ID 추적

브라우저의 Ask 경로는 `http://127.0.0.1:4173/api/v1/ask`이고 Preview는 Uvicorn `127.0.0.1:8000`으로 전달했다. 브라우저에서 관측한 FastAPI 응답 ID 42개가 모두 고유 UUID v4이고, 같은 ID와 HTTP 상태가 Uvicorn의 완료 로그에 있다. 성공 5건과 Busy 1건은 헤더와 응답 바디, 화면 ID가 일치했다. Service Worker 응답은 0건이었다. 브라우저 Network (별도 보관) · Uvicorn 로그 (별도 보관)

| 질문 | Request ID |
|---|---|
| E2E1_003 | `[비공개 요청 ID]` |
| E2E1_023 | `[비공개 요청 ID]` |
| E2E1_005 | `[비공개 요청 ID]` |
| E2E1_016 | `[비공개 요청 ID]` |
| PH8C_LINE_001 | `[비공개 요청 ID]` |
| Busy | `[비공개 요청 ID]` |

## 13. 실제 실행 시간

| 질문 | Graph (응답 ms) | Graph (관측 ms) | Chrome HTTP (ms) |
|---|---:|---:|---:|
| E2E1_003 | 35,380 | 35,379.623 | 35,409.949 |
| E2E1_023 | 64,540 | 64,540.352 | 64,812.993 |
| E2E1_005 | 19,787 | 19,787.385 | 19,825.991 |
| E2E1_016 | 67,358 | 67,358.653 | 67,496.120 |
| PH8C_LINE_001 | 18,988 | 18,988.754 | 19,031.916 |
| 합계 | 206,053 | 206,054.767 | 206,576.969 |

Graph 관측치는 Python 단조 시계의 `invoke` 진입·반환 차이다. Chrome HTTP는 Playwright에서 요청 이벤트부터 응답 본문을 읽을 때까지의 시간으로 Preview 프록시와 응답 직렬화를 포함한다. API 시작에서 HTTP 수신 가능까지 약 25.835초가 걸렸다. 실측 이벤트 (별도 보관) · Chrome 타이밍 원자료 (별도 보관)

## 14. 실제 모델 호출 횟수

| 구분 | Router | SQL Generation | Answer Generation | 합계 |
|---|---:|---:|---:|---:|
| SDK HTTP 전송 실측 | 5 | 4 | 5 | **14** |
| 완료 경로 기반 추정 | 5 | 4 | 5 | **14** |

Ollama `/v1/chat/completions` 14건은 모두 HTTP 200이었다. 앱 시작과 Answer 단계의 빈 메시지 모델 로드용 native `POST /api/chat` 6회, 런타임 GET `/api/version` 11회와 `/api/ps` 11회는 생성 횟수에서 분리했다. Graph에서 실제 SQL은 4회, RAG 검색은 2회였다. Graph 반환에서 시각화 반환까지 추가 생성·SQL·RAG 시작은 각각 0회였고 Builder는 네 SQL 포함 결과에 한 번씩 호출됐다. 읽기 전용 Line 검증 SQL 1회와 DB 무결성 감사 조회는 별도다. 호출 계측 (별도 보관) · 집계 (별도 보관)

## 15. 보안 및 데이터 무결성

- 공식 DB의 동일 클러스터·DB와 테이블 24개, 뷰 7개, 시퀀스 19개를 전후 대조해 지문 변경 0건을 확인했다. 두 Reader의 권한과 읽기 전용·KST 설정도 종료 뒤 동일했고, 공식 덤프 SHA-256이 유지됐다. DB 쓰기 또는 권한 변경 명령은 실행하지 않았다. 사전 DB 감사 (별도 보관) · 사후 감사와 종료 (별도 보관)
- 프로젝트에서 Git 메타데이터를 사용할 수 없어 운영 백엔드·프런트엔드 코드, 설정, 테스트, 기존 평가·보고서 및 상태 문서 등 보호 파일 797개의 전후 SHA-256을 비교했다. 차이는 0건이다. `.env`는 변경 비교에만 포함했고 내용과 해시는 산출물에 저장하지 않았다. Phase 8C 실행 기록과 이 보고서를 새로 추가했다. 보호 파일 지문 (별도 보관) · 변경 결과 (별도 보관)
- 5개 Graph가 모두 반환한 뒤 Uvicorn은 SIGINT로 정상 Shutdown 로그와 종료 코드 0을 남겼다. Playwright의 Chrome 종료 호출이 반환됐고 실행기 종료 코드는 0이었다. Preview는 SIGINT를 받아 시그널 종료 `-2`, Ollama는 종료 코드 0이었다. 사용 포트 8000·4173·11435는 반환됐고 기존 5433·11434 리스너는 그대로 남았다. 두 DB Engine의 `dispose` 반환과 native HTTPX 클라이언트 닫힘을 관측했다. SDK 클라이언트 및 개별 RAG 객체의 종료는 별도로 관측하지 않았다. 종료 기록 (별도 보관) · 포트 확인 (별도 보관)

## 16. 실제 화면 스크린샷

| 화면 | 데스크톱 | 좁은 화면 |
|---|---|---|
| 초기 | [초기 화면](../../docs/screenshots/workspace.png) | |
| 로딩 | 실제 Graph 대기 (별도 보관) | |
| KPI | [KPI](../../docs/screenshots/kpi.png) | KPI (별도 보관) |
| Bar | [Bar](../../docs/screenshots/sql-rag-bar.png) · Tooltip (별도 보관) | Bar (별도 보관) |
| Table | [Table](../../docs/screenshots/table.png) | Table (별도 보관) |
| RAG | RAG (별도 보관) | RAG (별도 보관) |
| Line | [Line](../../docs/screenshots/line.png) | Line (별도 보관) |
| Busy | Busy (별도 보관) | Busy (별도 보관) |
| Backend 종료 후 | 연결 실패 (별도 보관) | |

총 16개 PNG의 저장 여부와 이미지 형식, 가로 해상도를 확인했다. 스크린샷 목록과 실행 데이터 (별도 보관)

## 17. 발견된 결함

| 위험도 | 관측과 재현 조건 | 영향과 권장 수정 방향 |
|---|---|---|
| **중간 · 수정 후 재검증** | 실제 Line의 첫 점 중앙에 마우스를 올렸을 때 Tooltip이 5초 안에 표시되지 않았다. 같은 API 데이터를 실제 React 차트에 입력한 별도 검사에서 첫 점이 플롯 좌상단 경계에 있고 화면 좌표가 소수 픽셀일 때 중앙 hover 실패를 재현했다. 검사 좌표에서 0.75px 이동한 위치의 중앙은 실패했고 플롯 안쪽 2px로 이동하면 날짜·60건 Tooltip이 나타났다. | Recharts의 포인터 좌표 반올림과 플롯 경계 판정이 결합하는 조건과 부합한다. 차트 안쪽 여백 또는 끝점 포인터 처리를 조정하고, 인접 일자의 최댓값이 첫 점인 사례에서 끝점 중앙·키보드·좁은 화면을 검증한다. 차트 데이터 표와 Graph 수치에는 영향이 없었다. |
| **낮음 · 요구 기능 누락** | 성공 결과 다섯 건 모두 Request ID 텍스트가 있고 전용 복사 버튼은 0개였다. Busy 오류에서는 같은 작업이 가능했다. | 정상 분석 문의에서 동일한 한 번 클릭 복사를 제공하려면 기존 복사 컴포넌트를 성공 메타데이터에 연결하고 UUID 일치로 확인한다. |
| **낮음 · 자산 요청 오류** | 두 Chrome 컨텍스트 최초 접속에서 `/favicon.ico`가 각각 HTTP 404를 냈다. `frontend/index.html`에 favicon 링크가 없다. | 탭 아이콘 및 Console 오류에 영향이 있다. 기존 브랜드와 맞는 favicon 자산을 명시하고 Production Preview에서 200을 확인한다. |

페이지 예외와 애플리케이션 JavaScript Console 오류는 0건이었다. 확인된 브라우저 Console 오류 6건은 favicon 404 2건, 의도한 Busy 503 1건과 종료 후 프록시 502 3건이다. 좁은 화면의 Markdown 숫자 줄바꿈, 일부 모델 강조 구문, 긴 가로 차트의 스크롤 발견성은 선택 개선 사항이다. Console 원자료 (별도 보관) · 서비스 호출 0건의 Line 진단 (별도 보관)

## 18. 검증 한계

- Line의 날짜 범위에 누락 일자가 없었다. 누락 구간의 선분 분리와 0 대입 금지의 실제 통합 판정은 미검증이다. 8B 합성 테스트는 별도 근거로 유지한다.
- 실제 KPI의 두 값은 모두 양수였다. Bar 두 상품의 금액도 달라 동률 정렬 조건은 SQL에서만 확인했다.
- 초기·중복·오류 검사는 실제 Chrome headless의 로컬 단일 Worker 환경에서 수행했다. 배포 환경, 실제 모바일 기기, 네트워크 단절 후 TCP Lock 유지의 신규 실측은 범위 밖이다.
- Tooltip의 경계 분석은 저장된 실제 응답을 사용해 컴포넌트를 별도로 연 결과다. 실제 통합에서 생긴 실패를 설명하는 보조 근거이며 추가 서비스 요청과 추론 호출은 0건이다.
- 성공 결과의 전용 Request ID 복사 동작은 UI에 해당 조작이 없어 검증할 수 없었다. 브라우저 자체 텍스트 선택과 복사는 실측 범위에서 제외했다.

실행 및 제약 기록 (별도 보관)

## 19. 수용 기준별 판정

| 수용 기준 | 판정 |
|---|---|
| 실제 Frontend–Backend 연결 및 API 계약 | 통과 · Chrome Network와 Uvicorn 로그 연결, 성공 스키마 5/5 |
| SQL / RAG / Both, 답변과 Provenance | 통과 · 기대 Route 및 의미 검증 5/5 |
| 실제 KPI / Bar / Table 렌더링 | 통과 · 값, 단위, 순서, LIMIT과 Decimal 일치. KPI 0값은 미검증 |
| Line 실제 실행 및 지원 | 부분 통과 · 점·일자·값·선분 정확, 첫 점 Tooltip 실패. 누락 일자는 미검증 |
| RAG `visualization: null` | 통과 |
| 원본 값·단위, 범위·출처 | 통과 · 이번 실행의 Evidence와 직접 대조 |
| Request ID 일치 | 통과 · 5개 성공과 Busy의 헤더·바디·화면 일치 |
| 복사, 중복 및 Busy | 부분 통과 · 답변 5개와 Busy ID 복사 성공, 성공 ID 전용 복사 없음. 기본 중복 전송 0건, Busy 후속 Graph 0회 |
| Loading, 실제 경과 시간, 분석 기록 | 통과 |
| 오류 처리·질문 보존·자동 재시도 없음 | 통과 · Busy와 실제 종료 후 연결 실패 |
| Agent 운영 구성 및 Context 8,192 | 통과 |
| 신규 운영 결함 및 회귀 없음 | 미충족 · Line Tooltip과 favicon 404 실환경 발견. 8A/8B 전체 회귀는 해당 기준의 기존 기록 참조 |
| 운영 소스, 공식 DB, 기존 평가 산출물 무결성 | 통과 · 전후 지문 일치 |
| 정상 프로세스 종료와 사용 포트 반환 | 통과 · API Shutdown과 독립 포트 확인 |

## 20. Phase 8 완료 가능 여부

**완료 보류.** 실제 서비스에서 SQL·RAG·Both 호출, KPI·Bar·Table·Line 생성과 수치 보존까지 검증했다. 선 차트의 경계 Tooltip 재현을 확인했으므로 UI 수정과 재검증 뒤 Phase 8 완료를 판단할 수 있다. 성공 화면의 Request ID 전용 복사 요구도 함께 확인해야 한다. `CURRENT_STATUS.md`의 완료 표기는 독립적인 결과 검토를 위해 유지했다.

원자료의 JSON, JSONL, 로그, 실행 스크립트와 실제 스크린샷을 고유 실행 디렉터리에 보존했다. 실행 결과 (별도 보관) · 최종 요약 (별도 보관) · 런타임과 종료 (별도 보관) · 동일 실행 Evidence (별도 보관)
