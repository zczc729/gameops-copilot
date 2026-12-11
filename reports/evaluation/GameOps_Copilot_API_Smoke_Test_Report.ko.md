# GameOps Copilot Phase 7-10C 실환경 API 스모크 테스트

> 역사적 검증 보고서의 공개판입니다. 보관 원자료와 실행 당시 환경은 기술 문서 인덱스에서 확인할 수 있습니다. [기술 문서와 보관 범위](../../docs/README.md#보관-자료)

2026년 12월 8일 KST · macOS arm64 · 프로젝트 `gameops` Python 3.12.3  
실행 ID `20261208_112833_8ae86db38fb6`

## 1. Executive Summary

**실제 API 통합 PASS · 생성 전송 계측 제한 1건.** 2026년 12월 8일 11:28:33~11:32:58 KST에 Graph 5회를 시작했고 5회 모두 종료했다. SQL·RAG·Both와 Recovery가 HTTP 200을 반환했다. 네 응답의 필수 사실과 출처가 Phase 6 Ground Truth 및 실제 준비 근거와 일치했다. 선행 실행 중 두 번째 Ask는 503이었고, Health와 Ready는 모두 200이었다. 실제 TCP가 닫힌 뒤에도 첫 Graph가 끝날 때까지 추가 실행이 거부됐다.

실제 Startup과 다섯 요청의 Answer 단계에서 Context 8,192를 확인했다. 생성 HTTP 전송의 직접 집계는 `NOT_TESTED`다. 성공적으로 끝난 파이프라인에서 Router 5회, SQL Generation 3회, Answer 5회로 추정한다. Startup·Shutdown과 포트 반환이 확인됐고, 공식 DB 지문과 보호 파일 649개의 실행 전후 차이는 0건이었다. Phase 7 완료 승인에는 독립 최종 검토가 필요하다.

## 2. 검증 목적 및 범위

공식 평가 PostgreSQL과 운영 모델을 연결한 FastAPI 앱을 Uvicorn 단일 Worker에서 실행했다. 실제 HTTP/1.1 TCP 연결로 기본 계약, SQL·RAG·Both 경로, 동시 요청, 연결 종료 후 Lock 보존 및 회복을 검증했다. Phase 6의 30문항 중 이전 종합 판정이 통과한 5문항을 원문 그대로 사용했다. 평가 질문, 정답, SQL 또는 출처를 프롬프트에 덧붙이지 않았다.

실행기는 CPython 3.12 `sys.monitoring`으로 소스 수정이나 의존성 교체 없이 Graph 진입·종료와 Uvicorn h11의 연결 종료를 기록한다. 액세스 로그와 답변을 제외한 관측 파일에는 요청 ID, 시각, 타입, 경로, 출처 키 및 상태만 남긴다. 실제 질문과 HTTP 응답 본문은 평가 전용 경로에 보존했다. 스모크 실행기 (별도 보관) · [런타임 관측기](../../scripts/api_smoke_observer.py)

## 3. Phase 7 오프라인 검증 결과

아래는 Phase 7-10B의 검증 기록이다. 이번 실행에서는 전체 및 부분 pytest 묶음을 반복 실행하지 않았다.

| 범위 | 수집 | 통과 | 실패 | 오류 | Skip | Xfail |
|---|---:|---:|---:|---:|---:|---:|
| API 수정 후 | 175 | 175 | 0 | 0 | 0 | 0 |
| 기존 Agent | 996 | 986 | 1 | 8 | 0 | 1 |
| SQL Tool·SQL 응답 | 298 | 298 | 0 | 0 | 0 | 0 |
| RAG | 92 | 92 | 0 | 0 | 0 | 0 |
| 전체 | 7,625 | 7,615 | 1 | 8 | 0 | 1 |

Agent의 실패 1건과 오류 8건은 Answer V4 보관 평가의 해시 보호 검사다. Xfail 1건은 Router V3 PoC 계약에 해당한다. [구현 감사](GameOps_Copilot_API_Implementation_Audit_and_Test_Report.ko.md) · [수정 및 회귀 검증](GameOps_Copilot_API_Remediation_and_Regression_Report.ko.md)

## 4. Phase 7-10B Production Code 변경 확인

`[검증 당시 로컬 경로]`의 사본 7개를 실제 코드와 `git diff --no-index`로 비교했다. 저장소에 Git 메타데이터가 없어 Phase 6의 소스 해시와 이번 시작·종료 지문을 함께 사용했다. Phase 6 기준 추적 소스에서 달랐던 파일은 `answer_node.py`, `graph.py`, `llm_client.py`로 10B의 의도된 변경에 해당한다. 실제 Agent의 Router → SQL/RAG → Answer 연결과 Graph 1회 호출 구조를 확인했다.

| 코드 | 추가 / 삭제 | 확인 내용 |
|---|---:|---|
| `src/api/config.py` | 24 / 4 | Ollama URL 입력 검증 |
| `src/api/exceptions.py` | 58 / 17 | 유효한 오류 헤더와 본문 전송 규칙 |
| `src/api/main.py` | 1 / 5 | 정제된 500 응답을 미들웨어에서 반환 |
| `src/api/lifespan.py` | 2 / 0 | SDK 환경 프록시 해제 및 Context 설정 전달 |
| `src/agent/llm_client.py` | 21 / 7 | 선택적 직접 연결과 Client 정리 |
| `src/agent/graph.py` | 2 / 0 | Answer Node Context 전달 |
| `src/agent/answer_node.py` | 6 / 0 | 운영 Context 검사 |

변경 전·후 해시 및 운영 설정 (별도 보관) · [Phase 6 최종 평가](GameOps_Copilot_Final_End_to_End_Regression_Evaluation_Report.ko.md) · 현재 상태 (별도 보관) · [README](../../README.md) · 프로젝트 컨텍스트 (별도 보관)

## 5. 실제 실행 환경 및 Preflight

| 항목 | 실제 확인 |
|---|---|
| 공식 DB | `127.0.0.1:5433/gameops`, PostgreSQL 16.14, `Asia/Seoul` |
| 공식 Snapshot | `gameops-eval-5433-20261127T170148+0900`. 공식 컨테이너 ID·클러스터 ID, 테이블 24개·뷰 7개·시퀀스 19개 지문 및 목록 일치. 백업 dump SHA-256도 Manifest와 일치 |
| SQL Reader | `gameops_sql_reader`. 현재·기본 읽기 전용. 상승 권한·역할 멤버십 없음. SQL 뷰 6개만 SELECT 허용 |
| RAG Reader | `gameops_rag_reader`. 현재·기본 읽기 전용. 상승 권한·역할 멤버십 없음. `ops.v_rag_knowledge_documents`만 SELECT 허용. 운영 문서 6개 본문·메타데이터 지문 일치 |
| Ollama | 전용 `127.0.0.1:11435`를 `OLLAMA_CONTEXT_LENGTH=8192`와 `OLLAMA_NO_CLOUD=1`로 기동. 기존 11434 서버는 조회 시 로드 모델 0개 |
| Gemma | `gemma4:e4b` · Ollama 0.40.21 · MLX · digest `eb2177adf7646d15faead94fdad6d3e170dc8015653418a3b7d5d52a6380be5b` |
| API 환경 | `GAMEOPS_OLLAMA_SERVER_URL=http://127.0.0.1:11435`, `GAMEOPS_LLM_TIMEOUT=120`, `GAMEOPS_LLM_MAX_RETRIES=0`, `GAMEOPS_MAX_CONCURRENT_REQUESTS=1` |
| RAG 구성 | `BAAI/bge-m3`, `Qwen/Qwen3-Reranker-0.6B`, MPS, batch 2, top-k 3. 기존 Hugging Face 모델 캐시를 오프라인으로 사용 |
| 생성 구성 | Router V1 / SQL Generation V2 / Answer V2, 단계별 Temperature 0, reasoning `none`, Max Tokens 512 / 1,024 / 2,048. Phase 6 프롬프트 해시 일치 |
| 답변 Context | Legacy Context, 시스템 SQL Provenance, 입력 예산 6,080 토큰 |

Snapshot Manifest (별도 보관) · 실제 Preflight 관측 (별도 보관)

## 6. Startup 검증

Uvicorn은 `127.0.0.1:8000`에서 Worker 1개와 h11을 사용해 실행했다. 운영 진입점은 `src.api.main:app`이며 reload는 비활성 상태였다. 프로세스 시작 요청에서 `Uvicorn running on` 관측까지 **26,279.831ms**였다. 이 시간에는 Python import와 모델 로딩이 포함된다. 시작 로그에 `Application startup complete`가 기록됐다.

BGE-M3 모델 로딩 5,768.965ms, Qwen3 Reranker 로딩 2,041.327ms, 문서 임베딩 2,510.712ms, RAG 서비스 초기화 전체 10,333.212ms, Graph 컴파일 2.575ms를 각각 관측했다. RAG 모델 두 종과 문서 인덱스, Graph를 각각 한 번 초기화했다. 인덱스 벡터 shape은 `[6, 1024]`였다. 이후 Answer 요청의 Ollama 빈 메시지 호출은 기존 모델 확보 경로다. Uvicorn 로그 (별도 보관) · 런타임 관측 (별도 보관)

## 7. Health / Ready / OpenAPI 검증

| 요청 | 실제 HTTP | 응답 및 검증 | HTTP 시간 |
|---|---:|---|---:|
| GET `/health` | 200 | `status=ok`, UUID v4 Header | 25.666ms |
| GET `/ready` | 200 | `status=ready`, UUID v4 Header | 1.819ms |
| GET `/openapi.json` | 200 | Health·Ready·Ask 경로와 AskRequest·AskResponse·ErrorResponse 스키마 | 11.279ms |

AskRequest의 `question` 필수·1~1,000자·추가 필드 금지와 AskResponse의 `completed` 상태·Route·UUID·시간 필드를 확인했다. Ask의 400·422·503·500과 Ready의 503·500은 공통 ErrorResponse를 참조한다. 실제 422와 503의 응답 스키마도 선언과 일치했다. 400·500 및 서비스 미준비 503은 Phase 7-10B 오프라인 결과에 근거한다.

## 8. 입력 검증 및 Routing 오류

| 입력·라우팅 | HTTP | 오류 코드 | 클라이언트 시간 |
|---|---:|---|---:|
| 빈 질문 | 422 | `VALIDATION_ERROR` | 3.129ms |
| 공백 질문 | 422 | `VALIDATION_ERROR` | 1.935ms |
| 잘못된 타입 | 422 | `VALIDATION_ERROR` | 1.672ms |
| question 누락 | 422 | `VALIDATION_ERROR` | 1.707ms |
| 길이 제한 초과 | 422 | `VALIDATION_ERROR` | 1.997ms |
| 추가 필드 | 422 | `VALIDATION_ERROR` | 2.121ms |
| 깨진 JSON | 422 | `VALIDATION_ERROR` | 2.077ms |
| 미등록 경로 | 404 | `NOT_FOUND` | 2.610ms |
| 잘못된 Method | 405 | `METHOD_NOT_ALLOWED`, `Allow: POST` | 1.926ms |

오류 응답은 모두 `status=failed`와 공통 오류 필드를 반환했다. Header·Body UUID가 일치했고 9건에서 Graph 진입은 0회였다.

## 9. 실제 Smoke Test 질문 선정 근거

| 시나리오 | Phase 6 질문 ID | 선택 근거 |
|---|---|---|
| SQL | `E2E1_003` | 필터가 명확한 단일 뷰에서 도전 건수와 소비 스태미나를 검증 |
| RAG | `E2E1_016` | 서로 다른 두 공지의 변경 대상과 인용을 검증 |
| Both | `E2E1_023` | 아데나 배포 공지와 결제 순위를 함께 검증. 동시 요청의 선행 실행에 사용 |
| 연결 중단 | `E2E1_012` | Phase 6에서 실행 시간 66.40초를 기록한 단일 환불 정책 문항 |
| Recovery | `E2E1_005` | 새 SQL 문항으로 시간 구간과 두 개 일별 집계 및 Lock 반환을 검증 |

다섯 문항의 Phase 6 Graph 실행과 의미 평가가 모두 통과했다. 사용한 문항 원문, 기존 Ground Truth, 필수 사실·출처 및 판정 조건을 실측 자료에 저장했다. 문항 선정 기록 (별도 보관) · Phase 6 원본 채점 (별도 보관)

## 10. SQL / RAG / Both 실행 결과

| 질문 ID | API 및 계약 | 기대 / 실제 Route | 의미 판정 | HTTP 시간 | Agent 시간 |
|---|---|---|---|---:|---:|
| `E2E1_003` | 200 · completed | sql / sql | PASS | 45,066.524ms | 45,037ms |
| `E2E1_016` | 200 · completed | rag / rag | PASS | 47,913.894ms | 47,853ms |
| `E2E1_023` | 200 · completed | both / both | PASS | 50,818.427ms | 50,745ms |

세 응답 모두 비어 있지 않은 Answer, 예상 Route, Header·Body UUID, 동일 UUID의 `agent_completed`와 `request_completed`를 확인했다. 실제 HTTP 응답 및 개별 판정 (별도 보관)

## 11. 답변 의미 및 근거 검토

- **SQL `E2E1_003`**은 Android 1.1.0의 메인 1-1 도전 11건과 스태미나 합계 220을 정확히 답했다. 실제 답변 근거 및 시스템 출처는 `ops.v_stage_attempt_details`였다.
- **RAG `E2E1_016`**은 9월 27일의 자동 전투 중 상황 표시 개선과 9월 28일 iOS 1-3의 전투 연출 리소스 처리 순서 수정을 올바르게 구분했다. 응답의 근거 2와 1은 실제 포함된 패치 노트와 긴급 수정 공지에 각각 대응한다. SQL 근거가 없는 RAG 응답에는 SQL 시스템 섹션을 붙이지 않는 기존 계약이 유지됐다.
- **Both `E2E1_023`**은 아데나 픽업 소환 패키지와 `ADENA_GACHA_PACK` 66,000원, `DIAMOND_MEDIUM` 23,800원을 보고했다. 명시한 RAG 출처는 실제 포함된 아데나 출시 노트이며 SQL 출처는 `ops.v_commerce_events`였다. 문서에서 코드와 상품명의 직접 대응을 확인하지 못했다는 부연은 순위나 판매 안내의 정확성에 영향을 주지 않았다. 상위 두 결제액이 달라 동률 정렬 자체는 관측 범위에 포함되지 않았다.
- **Recovery `E2E1_005`**는 9월 30일 60건·약 1,892.88초와 10월 1일 56건·약 2,221.34초를 집계했다. `ops.v_session_details`와 KST 시간 경계를 명시했다.
- **연결 중단 `E2E1_012`**에서는 `policy-payment-refund-v1`을 Answer 근거로 준비했고 RAG Graph가 반환됐다. 클라이언트가 본문을 받기 전에 닫혀 최종 문장의 의미는 `NOT_TESTED`다.

HTTP에서 받은 4개 답변 모두 필수 사실과 출처를 충족했다. 의미 검토는 공개 Answer와 준비 근거 메타데이터를 Phase 6 자료에 대조했다. 질문과 Ground Truth (별도 보관)

## 12. 실행 시간 분석

HTTP 시간은 클라이언트 요청 시작부터 응답 본문 수신까지 측정했다. Agent 시간은 서비스가 Lock을 획득한 뒤 Graph를 실행한 시간이다. 응답을 받은 네 Ask의 HTTP와 Agent 차이는 28.529~73.427ms였다. 연결을 닫은 문항의 Agent 시간은 66,559ms이고 HTTP 시간은 산출할 수 없다. 이 수치는 로컬 스모크 1회에 대한 관측값이다.

## 13. 동시 실행 제어 검증

Both 질문의 동기 `graph.invoke` 진입은 `AgentService.run`이 Lock을 획득한 뒤 기록됐다. 선행 Graph 시작 후 47.517ms에 유효한 두 번째 요청을 시작했고 69.235ms 시점에 **503 `AGENT_BUSY`**를 받았다. 후속 요청의 실제 HTTP 시간은 **21.718ms**다. 후속 요청은 같은 UUID의 `AgentBusyError` 경로에서 종료됐고 Graph를 시작하지 않았다. 선행 Both는 Graph 진입 후 50,745.625ms에 끝나고 HTTP 200을 반환했다. 연결 중단 검증에서도 겹치는 요청의 차단을 확인했다.

## 14. Agent 실행 중 API 응답성

Both Graph 실행 중 Health와 Ready를 각각 요청했다. Health는 **13.795ms**, Ready는 **6.118ms**에 HTTP 200을 반환했다. 첫 Graph 진입을 기준으로 HTTP 응답 완료 시점은 각각 **106.124ms**, **129.967ms**였으며 Graph 반환은 **50,745.625ms**였다. Busy 상태에서도 Ready는 `status=ready`를 유지했다.

## 15. 실제 TCP 연결 중단 및 Lock 유지

별도 실제 TCP 소켓(client port `51402`)으로 유효한 Ask를 보냈다. Graph 진입 후 클라이언트에서 소켓을 닫았으며 Uvicorn h11의 `connection_lost`에서 같은 포트와 `response_complete=false`를 관측했다. 아래 시간은 첫 Graph 진입을 0으로 한 단조 시계다.

| 사건 | 최초 Graph 진입 이후 |
|---|---:|
| 클라이언트 소켓 종료 | 25.534ms |
| Uvicorn 연결 종료 확인 | 25.745ms |
| 두 번째 유효한 Ask 시작 | 61.733ms |
| 두 번째 HTTP 503 AGENT_BUSY 수신 | 84.478ms |
| 첫 Graph 정상 반환 | 66,558.243ms |

두 번째 Ask는 **22.744ms**에 정제된 503을 받았으며 UUID가 Header·Body·로그에 일치했다. 이 요청의 Graph 진입은 0회였다. 연결이 닫힌 첫 요청은 Graph가 끝나고 `agent_completed`와 서버 내부 `request_completed status_code=200`이 남았다. TCP 본문을 받지 못했으므로 서버 내부 200은 클라이언트 응답 집계에 포함하지 않았다. 연결 종료 및 Graph 이벤트 (별도 보관)

## 16. Recovery 검증

첫 Graph 반환 112.871ms 뒤 Recovery Graph가 시작됐다. `E2E1_005`는 **HTTP 200, status=completed, route=sql**, HTTP **20,035.529ms**, Agent **20,007ms**로 완료됐다. 같은 서버에서 새 요청과 SQL 조회가 정상 동작했고 Lock 반환을 확인했다.

## 17. Request ID 및 Logging

클라이언트가 받은 응답 20건과 연결을 닫은 요청의 서버 관측 1건에서 UUID v4 21개를 확인했다. 응답 20건의 Header는 서버 로그와 일치했다. 본문 계약에 ID가 있는 Ask 성공 및 오류 응답 15건은 Header·Body·로그가 일치했다. 외부에서 지정한 UUID는 재사용되지 않았다. Graph 5회 모두 동일 UUID의 `agent_completed` 및 `request_completed`를 확인했다. API 로그에서 테스트 질문 원문, 생성 SQL 구문 및 읽어들인 Credential 문자열은 검출되지 않았다. UUID별 로그 연결 (별도 보관)

## 18. Runtime 및 보안 계약

Startup 1회와 다섯 Answer 단계의 각 2회, 총 11회에 걸쳐 **8,192 Context**, 같은 Gemma digest, MLX 및 Ollama 0.40.21을 확인했다. SDK의 실제 구성 주소 `http://127.0.0.1:11435/v1/`과 native Client의 `http://127.0.0.1:11435`는 같은 서버를 사용했다. 두 Client의 timeout은 120초였다. native 트래픽은 `trust_env=False`를 직접 기록했고 SDK 정책은 운영 Factory와 동일한 실제 설치 SDK 인스턴스에서 `trust_env=False` 및 재시도 0으로 확인했다.

SQL 경로 세 건의 실제 SELECT 실행 경계를 관측했다. 기존 SQL Validator, Executor의 읽기 전용 트랜잭션과 5초 statement timeout·2초 lock timeout, Legacy Context Budget 및 Provenance를 유지했다. RAG는 공식 문서 뷰와 읽기 전용 Reader를 사용했다. 시작 전과 종료 후 스냅샷의 DB OID·클러스터 ID와 테이블·뷰·시퀀스 지문에 차이가 없었다. 공식 DB의 데이터·계정·권한 변경 명령은 실행하지 않았다.

## 19. Shutdown 및 리소스 정리

Uvicorn은 SIGINT로 종료됐고 `Application shutdown complete` 및 `Finished server process`를 기록했다. 종료 코드는 **0**이고 API 포트 **8000**이 반환됐다. Graph 잔류 0건과 SQL·RAG Engine의 `dispose()` 반환을 확인했다. 리소스 정리 중 Uvicorn 예외는 기록되지 않았다. 두 HTTP Client의 개별 close는 이 실행의 계측으로 확인하지 못했다.

이번에 시작한 Ollama도 SIGINT 후 종료 코드 **0**, 포트 **11435** 반환을 확인했다. 별도의 Ollama Runner 내부 해제나 GPU 메모리 반환량은 측정하지 않았다. 기존 Ollama **11434**와 PostgreSQL **5433**의 리스너가 남아 있음을 확인했다. 종료 및 무결성 기록 (별도 보관)

## 20. 실제 모델 호출 및 실행 비용

| 확인 범위 | Router | SQL Generation | Answer | 합계 |
|---|---:|---:|---:|---:|
| 완료된 Graph 경로와 준비 근거로 추정한 호출 | 5 | 3 | 5 | 13 |
| 직접 계측한 생성 HTTP 전송 | 미계측 | 미계측 | 미계측 | 미계측 |

Startup과 요청을 합쳐 Ollama native HTTP의 `/api/chat` 모델 확보 6회, `/api/version` 11회, `/api/ps` 11회가 각각 HTTP 200이었다. 생성 호출 집계에는 이 요청들이 포함되지 않는다. 실제 토큰 집계 및 개별 생성 호출의 HTTP 상태는 확보하지 못했다. SDK 설정은 `max_retries=0`이며 실패 답변의 재실행이나 평가 문항 추가는 없었다.

## 21. 발견된 결함

운영 API 결함이나 Phase 6 기준 대비 새 의미 회귀는 검증 범위에서 발견되지 않았다. 첫 실행 관측기는 native HTTPX 전송만 계측했다. 설치된 OpenAI SDK의 실제 전송은 HTTPX2여서 생성 요청 및 SDK Client 종료를 직접 관측하지 못했다. 또한 native Client는 Context Manager의 `__exit__` 경로에서 자원을 닫으므로 기존 `close()` 관측만으로는 종료를 확인할 수 없었다.

실행기에서 설치된 SDK의 전송 클래스와 두 Client의 종료 경로를 계측하도록 보완했다. 실제 생성 호출의 추가 실행 없이 로컬 테스트 전송 객체로 세 단계 분류와 두 Client의 종료 이벤트 기록을 확인했다. 이 보완의 확인 결과는 이번 실환경 실행의 직접 관측으로 사용하지 않았다.

## 22. 검증 한계

단일 로컬 Worker와 h11의 제한된 대표 질의를 검증했다. Phase 6의 전체 질의 정확도, 외부 네트워크·부하·다중 Worker 환경, 응답 전송을 시작한 뒤 발생한 오류는 `NOT_TESTED`다. Context 불일치·외부 의존성 장애·내부 예외 노출은 Phase 7-10B 오프라인 결과를 참고했다. 이번 실행에서 런타임의 Context를 변경하거나 DB 장애를 유발하지 않았다.

Phase 6와 같은 평가 데이터와 운영 구성을 사용했으며 이번 실행은 Answer 모델 원문과 최종 시스템 섹션 간 바이트 보존, 요청별 입력 토큰 수, RAG 모델의 메모리 반환을 직접 계측하지 않았다. 실제 연결 중단은 Graph 실행 중 TCP 소켓을 닫는 조건으로 검증했다. ASGI 처리 Task를 강제 취소하는 사례는 Phase 7-10B 오프라인 범위다.

## 23. 수용 기준별 판정

| 항목 | 판정 | 근거 |
|---|---|---|
| Preflight | PASS | 공식 Snapshot·Reader·모델 설정 일치 |
| Startup | PASS | 앱 기동 및 모델·인덱스 각 1회 초기화 |
| Health / Ready | PASS | 200 및 예상 상태 |
| OpenAPI | PASS | 등록 경로, 스키마, 실제 422·503 일치 |
| 입력 검증 | PASS | 실제 422 7건, Graph 진입 0 |
| Routing 오류 | PASS | 404, 405와 Allow: POST |
| SQL / RAG / Both | PASS | 3/3 HTTP 200, 기대 경로 및 필수 사실 일치 |
| Request ID | PASS | 응답 Header·적용되는 Body·서버 로그 일치 |
| Answer Provenance | PASS | 실제 SQL View 및 RAG 문서 인용 일치 |
| 동시 요청 | PASS | 추가 실행 0 및 AGENT_BUSY |
| API 응답성 | PASS | Graph 종료 전 Health·Ready 200 |
| 실제 TCP 중단 | PASS | 서버 연결 종료 뒤에도 첫 Graph 종료까지 Lock 유지 |
| Recovery | PASS | 같은 프로세스에서 새 Graph 실행 및 HTTP 200 |
| Context Window | PASS | 기동 및 요청 중 총 11회 8,192 |
| 자동 재시도 | PASS · 구성 검증 | 실제 SDK 재시도 0, 실행기 재호출 없음 |
| 모델 호출 직접 관측 | NOT_TESTED | 첫 실행 SDK 전송 계측 누락, 5/3/5는 경로 기반 추정 |
| DB 변경 | PASS | 공식 DB 상태 지문 동일, 읽기 전용 연결 |
| Shutdown | PASS | 두 프로세스 종료 0, 포트 반환, 양쪽 Engine dispose 반환 |
| 개별 HTTP Client 종료 | NOT_TESTED | 프로세스 종료 및 포트 반환 확인 |
| Production Code | PASS | 실행 전후 보호 파일 649개 차이 0 |

## 24. Phase 7 최종 완료 가능 여부

**Phase 7 최종 완료 후보.** API 통합 수용 기준을 충족했다. 생성 HTTP 전송 및 Client별 close 직접 관측 제한은 독립 최종 검토에 남긴다. `CURRENT_STATUS.md`는 유지했다. Phase 6 최종 평가의 Manifest 항목도 다시 해시 대조해 일치를 확인했다.

실행 아티팩트는 고유 실행 ID 디렉터리 안의 JSON 6개, `server.log`, `observations.jsonl`에 저장했다. 각 JSON·JSONL 재파싱과 로그 및 본 보고서 파일의 실제 저장을 확인했다. 실행 메타데이터 (별도 보관) · 전체 판정 및 요청 로그 (별도 보관)
