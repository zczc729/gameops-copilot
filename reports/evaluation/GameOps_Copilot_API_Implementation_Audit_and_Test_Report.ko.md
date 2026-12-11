# GameOps Copilot Phase 7 FastAPI 구현 감사 및 자동화 검증

> 역사적 검증 보고서의 공개판입니다. 보관 원자료와 실행 당시 환경은 기술 문서 인덱스에서 확인할 수 있습니다. [기술 문서와 보관 범위](../../docs/README.md#보관-자료)

2026년 12월 8일 KST · macOS arm64 · 프로젝트 `gameops` Python 3.12.3

## 1. Executive Summary

**조건부 통과.** FastAPI API의 정상 응답, 단일 Agent 실행, 요청 취소 후 Lock 유지, 실패 시 리소스 정리, UUID 추적을 검증했다. 신규 146건 중 **139건 통과, 7건 실패, 0건 오류, 0건 Skip, 0건 Xfail**이다. 실패 7건은 잘못된 Ollama URL 4건과 예외 헤더 합성 3건을 재현한다.

기존 SQL Tool 298건과 RAG 92건은 모두 통과했다. 기존 Agent 묶음의 실패 1건과 준비 오류 8건은 Phase 6에 기록된 보관 코드 해시 검사에서 재현됐다. Phase 6의 Router PoC Xfail 1건도 유지됐다. 신규 API 오류는 이 역사적 평가 문제와 원인이 다르다.

운영 코드, DB 스키마·시드, 기존 테스트, 보관 평가 결과를 수정하지 않았다. 실제 LLM 추론·응답 생성 호출은 **0건**이다. 개발·평가 DB의 `gameops` 데이터 변경은 **0건**이며 회귀에 필요한 쓰기는 실행별 격리 DB와 합성 Reader 컨테이너에서만 수행했다. 내부 Smoke Test는 아래 환경 조건을 갖추면 진행 가능하다. 공개 적합성은 이번 감사에서 판정하지 않았다.

## 2. 감사 목적 및 범위

`src/api/` 8개 모듈과 `src/services/agent_service.py`의 진입점, 의존성, 자원 소유권, 동시성, Pydantic 및 HTTP 계약을 검토했다. Graph·State·LLM Client·Answer Node·Context Budget·두 Reader 및 RAG Factory까지 실제 연결을 추적했다. 프로젝트 상태 문서, README, 프로젝트 컨텍스트, 스키마·마스터·시나리오 시드, 의존성·환경변수 예시, Phase 6 최종 보고서를 대조했다. 문서 중 초기 RAG 구현 범위는 과거 기록이므로 현재 소스와 실행 결과를 적용했다. 대규모 생성 데이터 본문은 직접 읽지 않았다.

현재 상태 (별도 보관) · [README](../../README.md) · 프로젝트 컨텍스트 (별도 보관) · [Phase 6 최종 평가](GameOps_Copilot_Final_End_to_End_Regression_Evaluation_Report.ko.md)

## 3. 실제 API 아키텍처

| 단계 | 실제 연결 |
|---|---|
| 기동 | Uvicorn worker 내 FastAPI Lifespan → API 설정 → OpenAI SDK Client, Ollama native HTTPX Client → 로컬 Answer Tokenizer → Ollama 빈 메시지 로드 및 Runtime 확인 → SQL Reader → RAG Reader → RAG 서비스·문서 인덱스 → Graph 컴파일 → AgentService 등록 |
| 요청 | HTTP 미들웨어에서 UUID와 HTTP 타이머 시작 → FastAPI 라우팅·Pydantic·서비스 의존성 → 동기 `ask`를 AnyIO 워커 스레드에 실행 → `AgentService.run`이 Lock을 획득하고 `graph.invoke` 1회 수행 → 공개 스키마로 응답 |
| Graph | Router → SQL 생성·검증·조회 또는 RAG 검색 → Answer Node와 Provenance. `both`는 SQL 단계 이후 RAG를 진행한다. SQL 거부·실패나 근거 부족이 Graph 상태 또는 안내 답변으로 전달될 수 있다. |
| 종료 | 서비스 등록 해제 → RAG Engine → SQL Engine → native HTTPX Client → OpenAI SDK Client |

서비스 계층은 FastAPI에 의존하지 않는다. API의 설정·스키마·Lifespan 및 라우터는 단방향으로 기존 Graph·Reader에 의존한다. 소스 의존성 조사와 신규·기존 pytest 모듈 import에서 순환 Import 증상은 관찰되지 않았다.

[FastAPI 앱](../../src/api/main.py) · [라우터](../../src/api/routes.py) · [서비스](../../src/services/agent_service.py) · [Graph](../../src/agent/graph.py)

## 4. 구현 계약 준수 여부

| 계약 | 판정과 근거 |
|---|---|
| Health / Readiness / Ask | 통과. Health는 서비스 상태와 독립적이다. Ready는 서비스 등록 상태이며, 실행 중에는 200을 유지한다. Ask는 등록된 서비스와 유효한 본문을 사용한다. |
| Non-blocking Lock / 단일 Graph | 통과. worker 프로세스별 등록 서비스 하나를 전제하며 거절 경로는 Lock 반환 코드에 진입하지 않는다. 대기열, Graph 재시도, Self-Correction을 추가하는 코드는 확인되지 않았다. SDK `max_retries=0` 전달을 검증했다. |
| 정상·예외·취소 시 Lock | 통과. 첫 요청 종료·예외 후 새 호출이 성공했다. ASGI 연결 종료 및 요청 Task 취소 시 첫 Graph 종료 전 재요청이 503이다. |
| UUID 및 응답 계약 | 통과. 서버 UUID v4가 request.state·응답 Header·Ask/Error 본문에 일치했다. 제공된 ID를 재사용하지 않는다. 최종 답변 공백은 API에서 보존하고 원본 Graph 상태를 필드로 반환하지 않는다. |
| `completed` 의미 | Graph 실행과 API 응답 구성의 완료를 뜻한다. SQL 상태 또는 답변의 의미 적합성은 응답 `status`에서 별도로 판정하지 않는다. |
| Phase 6 운영 구성 | API는 기존 Graph Factory와 운영 기본 인자를 사용한다. Router V1, Text-to-SQL V2, Answer V2·Legacy와 `gemma4:e4b`, BGE-M3 및 Qwen3 Reranker 구성을 확인했다. 8,192 Startup 검사는 통과했으며, 기동 이후 Context 변경은 16절에 기록했다. |

[Graph 연결과 기본값](../../src/agent/graph.py#L125) · [Answer Node](../../src/agent/answer_node.py#L22) · [RAG Factory](../../src/rag/service_factory.py#L9)

## 5. 전체 코드 감사

- `APISettings`는 API 전용 변수로 Ollama origin, 연결 Timeout, SDK Retry, 동시 실행 제한을 읽는다. 평가 실행기의 `GAMEOPS_OLLAMA_BASE_URL`과 독립적이다. Timeout은 native HTTPX와 OpenAI SDK 양쪽에 전달된다. 여러 호출·DB·RAG를 합친 Graph 전체 제한 시간은 코드에 없다. `max_concurrent_requests=1`은 설정 검증에서 강제하며, 런타임은 서비스 인스턴스의 고정 Lock을 사용한다. [API 설정](../../src/api/config.py) · [설정 사용](../../src/api/lifespan.py#L78)
- `AgentResult`의 Literal과 텍스트 타입은 dataclass의 타입 힌트다. Graph 결과에서 필수 키가 없으면 KeyError가 전파되고 Lock이 해제된다. 값의 타입·범위는 HTTP 경계의 엄격한 `AskResponse`가 확인한다. `compiled graph.invoke`의 성공 상태는 dict로 읽고 정상 타입의 HTTP 반환은 `AskResponse`다. [AgentService](../../src/services/agent_service.py#L13) · [Pydantic 스키마](../../src/api/schemas.py)
- Lifespan의 동기 초기화는 ASGI 준비 전에 수행된다. 토크나이저, 문서 조회·임베딩, 컴파일 시간이 기동 시간에 포함된다. 각 worker의 Lifespan에서 한 번씩 자원을 만든다. 기존 Answer Node는 각 실행에 로드 확인과 Runtime 점검을 다시 요청한다. 이는 Client·Graph 재생성과 별개다. 자원 소유권, 등록 시점 및 예외 정리는 11절에 기록했다. [Lifespan](../../src/api/lifespan.py#L74) · [Answer Runtime 사용](../../src/agent/answer_node.py#L35)
- SQL·RAG Reader는 각기 전용 환경변수, 로컬 호스트, 지정 계정과 DB를 요구한다. Engine마다 연결 풀 1개, 대기 3초, pre-ping과 파라미터 숨김을 설정한다. API 사전 검증은 사용 역할·세션 역할·DB·현재 및 기본 읽기 전용·시간대·상승 권한·역할 멤버십 8개를 검사한다. 세션 판정과 실제 권한 프로비저닝은 별도 단계다. [SQL Reader](../../src/sql_tool/reader_engine.py) · [RAG Reader](../../src/rag/reader_engine.py) · [세션 검사](../../src/api/lifespan.py#L26)
- FastAPI, Pydantic, HTTPX, Uvicorn은 실행 requirements의 고정 직접 의존성이다. Starlette 버전은 constraints에 있다. 설치된 FastAPI 0.165.2, Pydantic 2.14.3, Starlette 1.10.0, Uvicorn 0.55.0, HTTPX 0.28.1, OpenAI 3.55.1, LangGraph 1.2.24 및 pytest 8.4.2에서 실행했다. `pip check`는 의존성 충돌 0건이었다. 신규 환경 재설치와 다른 아키텍처의 패키지 재현성은 시험 범위 밖이다. [실행 의존성](../../requirements.txt) · [개발 의존성](../../requirements-dev.txt) · [constraints](../../constraints-py312-macos-arm64.txt)

## 6. 신규 테스트 설계

설정 기본값과 환경변수는 실 `.env` 대신 테스트 환경을 이용했다. FastAPI 통합 테스트는 실제 라우트·미들웨어·예외 등록을 테스트용 앱에 연결하고 요청 처리마다 독립 앱 상태를 사용했다. OpenAPI는 원본 앱에 요청했다. Lifespan 테스트는 등록된 원본 Lifespan을 실행하면서 외부 리소스 Factory를 모킹했다. 원본 설정 로더가 테스트 중 실행되지 않도록 가드도 둔다. 동시성 테스트는 `threading.Event`와 실제 워커 스레드로 실행 시점을 통제했다. 오류 재현에는 합성 질문, 답변, SQL, 데이터, 예외를 사용했다.

초기 초안 실행 한 번에서 FastAPI의 Router 복사가 운영 Lifespan까지 병합해 Ollama 준비 연결을 시도했다. 샌드박스가 TCP 연결을 거부해 HTTP 전송이나 모델 실행은 발생하지 않았다. 테스트 앱이 라우트만 가져오도록 수정하고 운영 초기화를 막는 fixture를 추가했다. 아래 수치는 수정 후 실행이다.

## 7. 테스트 파일별 검증 범위

| 파일 | 수집 | 주요 검증 |
|---|---:|---|
| `test_config.py` | 39 | 기본값·API 변수·평가 변수 분리, OpenAI URL, origin 및 숫자 정책 |
| `test_schemas.py` | 30 | 문자열 경계·trim·엄격 타입·추가 금지, UUID·Literal·답변 형식·시간 |
| `test_agent_service.py` | 9 | 독립 State, 1회 호출, 결과·시간 추출, 예외·누락 전파, 실제 스레드 경합 |
| `test_asgi_concurrency.py` | 2 | ASGI disconnect 및 Task 취소, 같은 이벤트 루프에서 제어 요청 수행 |
| `test_lifespan.py` | 29 | 등록·호출 횟수·주입·실패 단계·역순 정리, Reader 정상·8개 불일치 |
| `test_endpoints.py` | 18 | Health/Ready/Ask, 상태 미등록·None, 세 경로, 검증 실패, 정상·오류 후 재호출 |
| `test_exception_handlers.py` | 15 | 오류 상태·코드·UUID, Header, 민감 생데이터 미반환, 합성 Header 충돌 |
| `test_observability.py` | 3 | Started/Completed/Failed, HTTP/Graph 시간 분리, 합성 데이터 로그 제외 |
| `test_openapi.py` | 1 | 원본 OpenAPI의 3개 경로, 공개 스키마, 400/422/503/500 매핑 |
| 합계 | **146** | `conftest.py`, `support.py`, 패키지 표식 `__init__.py`는 보조 파일 |

[신규 테스트 디렉터리](../../tests/api/)

## 8. 실제 테스트 실행 명령어

프로젝트 루트에서 `PYTHONDONTWRITEBYTECODE=1`을 적용했다. 기존 회귀는 `POSTGRES_DB`를 명시하지 않아 루트 pytest의 격리 DB 가드가 새 DB를 관리했다. SQL Reader는 별도 PostgreSQL 16.14 tmpfs 컨테이너의 임시 루프백 포트를 사용했다. Reader 환경에는 `SQL_READER_HOST=127.0.0.1`, `SQL_READER_DB=gameops`, `SQL_READER_USER=gameops_sql_reader`, 임시 Reader 비밀번호와 해당 포트를 지정했다. `GAMEOPS_EXECUTED_SQL_ISOLATED_PORT`, `GAMEOPS_DETERMINISTIC_ISOLATED_PORT`도 그 포트로 지정했다. 기존 운영·평가 Reader 환경에 의존하지 않았다.

```zsh
export PYTHONDONTWRITEBYTECODE=1
audit_tmp=[검증 당시 로컬 경로]

./gameops/bin/python -m pip check
./gameops/bin/python -m pytest --confcutdir=tests/api -p no:cacheprovider \
  -q -ra --tb=short --junitxml="$audit_tmp/api-final.xml" tests/api

unset POSTGRES_DB
./gameops/bin/python -m pytest -q -ra --tb=short -p no:cacheprovider \
  --junitxml="$audit_tmp/agent.xml" \
  tests/test_{agent_pipeline,answer,answer_context,answer_context_format_benchmark,answer_evidence_budget_integration,answer_prompt_context_benchmark,answer_provenance,answer_response,context_budget,deterministic_compute,end_to_end_benchmark,evidence_processing_benchmark,evidence_processor,evidence_validator,executed_sql_provenance,grouped_computation_results,rag_semantic_metadata,router_regression_benchmark,router_response_format_poc,semantic_metadata,structured_answer_poc,structured_answer_prompt}.py
./gameops/bin/python -m pytest -q -ra --tb=short -p no:cacheprovider \
  --junitxml="$audit_tmp/sql.xml" tests/sql_tool tests/test_text_to_sql_response.py
./gameops/bin/python -m pytest -q -ra --tb=short -p no:cacheprovider \
  --junitxml="$audit_tmp/rag.xml" tests/rag
./gameops/bin/python -m pytest -q -ra --tb=short -p no:cacheprovider \
  --junitxml="$audit_tmp/full.xml" tests/
```

루트 설정을 적용한 첫 수집 확인은 제한 샌드박스의 PostgreSQL 접속 실패 `OperationalError`로 수집 전에 중단됐다. 격리 DB를 사용하는 회귀 명령은 로컬 네트워크 접근 허용 환경에서 재실행했다. `--confcutdir=tests/api`는 DB가 없는 신규 API 단독 실행에만 사용했다. 기존 Regression과 전체 실행에는 루트 가드를 적용했다.

동시성과 Endpoint 묶음은 다음 명령으로 한 번 더 실행했다. **29 passed**, 실패·오류·Skip·Xfail 0건, 0.14초, 종료 코드 0이다.

```sh
PYTHONDONTWRITEBYTECODE=1 ./gameops/bin/python -m pytest --confcutdir=tests/api \
  -p no:cacheprovider -q tests/api/test_agent_service.py \
  tests/api/test_asgi_concurrency.py tests/api/test_endpoints.py
```

## 9. 테스트 실행 결과 및 통계

| 스위트 | 수집 | Passed | Failed | Error | Skipped | Xfailed | Xpassed | Deselected | pytest 시간 | 종료 코드 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 신규 API | 146 | 139 | 7 | 0 | 0 | 0 | 0 | 0 | 0.38초 | 1 |
| 기존 Agent | 996 | 986 | 1 | 8 | 0 | 1 | 0 | 0 | 14.03초 | 1 |
| 기존 SQL Tool + SQL 응답 | 298 | 298 | 0 | 0 | 0 | 0 | 0 | 0 | 1.40초 | 0 |
| 기존 RAG | 92 | 92 | 0 | 0 | 0 | 0 | 0 | 0 | 6.35초 | 0 |
| 전체 `tests/` | 7,596 | 7,579 | 8 | 8 | 0 | 1 | 0 | 0 | 243.39초 | 1 |

전체 결과에서 신규 146건을 빼면 기존 7,450건은 7,440 통과, 실패 1건, 오류 8건, Skip 0건, Xfail 1건이다. Phase 6 최종 보고서의 전체 회귀 통계와 일치한다. 전체 결과에 하위 스위트가 포함된다. JUnit의 실패, 준비 오류, Skip, Xfail을 구분해 집계했다. 종료 코드 1은 남아 있는 실패·오류를 반영한다. 신규 실패를 Xfail로 바꾸거나 테스트를 제외하지 않았다.

## 10. 동시 실행 제어

첫 Graph를 Event로 대기시키고 실제 스레드에서 동시에 진입한 요청들을 모두 거절했다. 거절 이후 다시 호출해도 첫 Graph가 끝날 때까지 `AgentBusyError`가 유지됐다. 성공과 예외 양쪽에서 최종 해제 및 재실행을 확인했고 관측된 Graph 동시 실행 최대치는 **1**이었다. 서비스가 사용 중일 때 Ask의 두 후속 요청은 모두 503 `AGENT_BUSY`였고 Health와 Ready는 응답했다.

별도의 ASGI 테스트에서는 첫 호출이 Graph에 들어간 뒤 연결 종료를 전달하거나 ASGI Task에 취소를 요청했다. 같은 이벤트 루프에서 Health·Ready를 읽고 두 번째 Ask가 503인 것을 확인했다. 첫 Graph 반환을 허용한 뒤 새 Ask는 200이었다. 연결 종료는 ASGI `http.disconnect`가 가능한 수신 경로와 닫힌 연결의 전송 실패를 합성했다. 실제 TCP 프록시, 다중 worker, 워커 스레드 풀 포화 시의 응답 지연은 측정하지 않았다.

[스레드 테스트](../../tests/api/test_agent_service.py) · [ASGI 동시성 테스트](../../tests/api/test_asgi_concurrency.py)

## 11. Lifespan 및 리소스 관리

정상 기동에서 각 리소스는 1회 준비됐다. OpenAI·native Client 인자, 로드 요청, 8,192 검증, SQL·RAG Reader 검증, RAG Factory 및 Graph에 동일 객체 전달을 확인했다. 기동 16개 단계 각각에 예외를 주입해 그 시점까지 확보된 자원만 역순으로 해제되는지 검증했다. Context 4,096으로 초기 검증이 실패하면 DB Factory 진입 전에 두 Client가 정리된다. 정상 종료 및 RAG `dispose` 자체가 실패하는 경우에도 나머지 정리가 수행됐으며 서비스 상태는 먼저 해제됐다.

Reader 세션 검사에서 지정 계정 두 종류의 정상 행과 필드 8개의 개별 불일치를 확인했다. 연결 Context는 정상·예외 양쪽에서 종료된다. API 수준의 Reader 시험은 Mock 세션 행을 사용했다. 실제 SQL Reader 회귀는 별도 합성 DB에서 실행했다. RAG 모델 객체에는 별도 close 계약이 없으므로 장치 메모리 반환 시점은 관측하지 않았다.

[Lifespan 테스트](../../tests/api/test_lifespan.py) · [Reader 설정](../../src/rag/reader_config.py)

## 12. API 응답 및 예외 처리

| 상황 | 관측한 상태·코드 |
|---|---|
| Health / Ready 성공 / Ask 성공 | 200, 각 본문 확인 |
| 디코딩할 수 없는 JSON 본문 또는 명시적인 HTTP 400 | 400 `BAD_REQUEST` |
| 없는 경로 / 허용되지 않은 Method | 404 `NOT_FOUND` / 405 `METHOD_NOT_ALLOWED`; Ask의 `Allow: POST` 유지 |
| 유효하지 않은 Pydantic 입력 / JSON 문법 오류 | 422 `VALIDATION_ERROR`; Graph 미실행 |
| 서비스 미등록 또는 None / 실행 경합 | 503 `SERVICE_NOT_READY` / 503 `AGENT_BUSY` |
| 미처리 Graph 및 의존성 예외 | 500 `INTERNAL_ERROR`; 본문과 Header UUID 유지 |
| 매핑에 없는 명시적 HTTP 오류 | 401·418 유지, `HTTP_ERROR`; 401 `WWW-Authenticate` 유지 |

`AgentBusyError`, Starlette `HTTPException`, API 요청 검증 예외는 각각 등록한 Handler가 선택된다. 미처리 예외는 미들웨어에서 다시 전파돼 외곽 ServerErrorMiddleware에 연결된 전용 Handler가 500을 보낸다. 이 경로는 정상 미들웨어의 Header 설정을 거치기 전에 오류 응답을 만들므로 공통 오류 생성 함수가 자체적으로 UUID Header를 붙인다. TestClient의 `raise_server_exceptions=False`로 실제 500 응답을 확인했고 `True`로 원본 예외도 확인했다.

현재 경로에서 생성되는 호환 Header는 보존된다. 합성 `HTTPException`에서 `Content-Type`과 `Content-Length`를 전달하면 실제 JSON과 충돌하고, 인코딩할 수 없는 Header 값은 원래 상태 대신 500을 만든다. 16절에 발생 조건과 재현을 기록했다.

[예외 구현](../../src/api/exceptions.py) · [예외 테스트](../../tests/api/test_exception_handlers.py)

## 13. Request ID 및 Logging

유효한 두 요청의 UUID는 서로 달랐으며 각 요청의 상태, 응답 Header 및 JSON 본문에서 일치했다. 외부 `X-Request-ID`와 예외의 대소문자가 다른 같은 이름의 Header는 서버 UUID로 대체됐다. 404·405·422·503·500 경로에서도 오류 스키마와 UUID를 검증했다.

`request_started`와 `request_completed`는 동일 UUID를 남겼다. 정상 Ask는 `agent_completed`의 경로·Graph 시간과 HTTP 시간을 분리한다. 결정적 시계를 사용한 테스트에서 각각 **125ms**와 **500ms**를 확인했다. Handler가 처리한 오류는 HTTP 상태가 있는 `request_completed`로 기록된다. 미처리 예외는 UUID, Method, 예외 클래스, 시간을 갖춘 `request_failed`가 남는다. 신규 `uvicorn.error.gameops` 로그에는 합성 질문·답변·SQL·데이터·예외 문자열 또는 traceback을 직접 기록하지 않았다.

Uvicorn의 `uvicorn.error` 로그는 별개다. HTTP 500 본문과 애플리케이션 로그가 정제돼도 Uvicorn은 다시 전파된 예외의 traceback을 남길 수 있다. 운영 로그 정책의 영향 범위는 16절에 기록했다.

[요청 미들웨어](../../src/api/main.py#L83) · [Agent 완료 로그](../../src/api/routes.py#L44) · [로그 테스트](../../tests/api/test_observability.py)

## 14. OpenAPI

원본 `/openapi.json`은 200이며 세 API 경로와 AskRequest·AskResponse·ErrorResponse를 제공했다. Ask의 400·422·503·500과 Ready의 503·500이 모두 ErrorResponse를 참조했다. 기본 `HTTPValidationError` 또는 `ValidationError` Schema는 생성되지 않았다.

응답의 `X-Request-ID` Header는 문서화되지 않았다. `status`는 런타임에서 항상 포함되지만 Pydantic 기본값으로 인해 OpenAPI의 `required` 목록에는 없다. Health/Ready 200 명세는 문자열 값의 일반 객체이고 실제 본문은 `status` 키와 정해진 값이다. 이 차이로 생성 클라이언트의 타입이 실제 응답보다 느슨할 수 있다.

[OpenAPI 테스트](../../tests/api/test_openapi.py) · [응답 모델 및 기본값](../../src/api/schemas.py#L22)

## 15. Regression Test

Agent 회귀의 실패는 `tests/test_answer_prompt_context_benchmark.py::test_archived_response_tampering_is_rejected`다. 변조된 응답 검증 결과를 기대하는 assertion에 앞서 해시 검사에서 `Historical source or Evidence Processing implementation differs.`가 발생했다. 준비 오류 8건도 같은 파일의 `prepared` fixture에서 발생했다.

| 결과 | 기존 Node ID의 함수 부분 |
|---|---|
| Error | `test_fixed_sample_reuses_36_responses_and_historical_judgments` |
| Error | `test_full_message_measurement_and_pair_controls` |
| Error | `test_execution_plan_reproducible_and_alternates` |
| Error | `test_runtime_uses_empty_messages_and_checks_historical_window` |
| Error | `test_live_capture_saves_length_and_http_failures_then_continues` |
| Error | `test_cli_saves_new_run_without_opening_generation_client[False-True-blocked]` |
| Error | `test_cli_saves_new_run_without_opening_generation_client[True-True-blocked]` |
| Error | `test_cli_saves_new_run_without_opening_generation_client[False-False-preflight_completed]` |
| Xfail | `tests/test_router_response_format_poc.py::test_router_v3_matches_historical_poc_bytes` |

현재 `src/agent/answer.py` SHA-256 `379e88e9a1eb868cecacb34510d5feaaf0578521103070acf8d0f3e641d313ec`는 Phase 6 보고서의 현재 코드 지문과 동일하다. 그 보고서는 보관 Evaluation A에 다른 지문 `218c6704fde0f8e6efc9e03abff3bae1bcb8d440d3cd9a20ebc5c59cbeb491de`가 등록됐음을 기록한다. 기존 기준, Gold, 사전 검사와 예상 실패 표식을 보존했다. 실제 Reader가 필요한 Provenance 및 Deterministic Compute 테스트도 합성 seed로 실행했다. `check_*.py` 인증·프로비저닝 스크립트는 pytest 수집 대상이 아니다.

[Answer 과거 코드 검사](../../try_answer_prompt_context_benchmark.py#L224) · [Phase 6의 실패 목록](GameOps_Copilot_Final_End_to_End_Regression_Evaluation_Report.ko.md#4-과거-v4-재현성-오류와-최종-회귀-테스트) · [Reader 합성 시드](../../tests/sql/executed_sql_provenance_seed.sql)

## 16. 발견된 결함 및 위험도

| 위험도 | 결함 또는 위험 | 발생 조건과 관측 결과 |
|---|---|---|
| **Medium** | Ollama origin 검증 누락 | `http://bad host`, `http://localhost:`, `http://localhost/?`, `http://localhost/#`가 Settings를 통과한다. 직접 URL 파싱에서 빈 Query·Fragment 형태는 `/v1`이 API 경로에 들어가지 않고 Query 또는 Fragment로 남았다. 공백 Host는 `bad%20host`로 해석되고, 빈 Port는 클라이언트가 기본 포트로 정규화한다. 잘못된 로컬 설정이 기동 실패나 요청 대상 오지정으로 이어질 수 있다. 재현은 `test_invalid_ollama_origin_is_rejected`의 실패 4건이다. [설정 코드](../../src/api/config.py#L20) |
| **Medium** | 기동 이후 8,192 Context 조건 이탈 가능 | 시작 시 8,192만 허용한다. Answer Node는 실행 시 positive Context를 조회하고 같은 실행 중 재확인 값과 비교한다. 시작 이후 같은 모델이 다른 Context에서 로드돼 요청 중에는 값이 일정하면 Startup 기준과 비교하지 않는다. Mock HTTPX 전송으로 Answer Node가 4,096을 받아 입력 예산 1,984로 근거 준비 단계에 들어가는 것을 확인했다. Ready는 계속 등록 상태만 표시한다. [기동 확인](../../src/api/lifespan.py#L115) · [Answer Node의 두 검사](../../src/agent/answer_node.py#L35) · [공통 Runtime 검증](../../src/agent/context_budget.py#L214) |
| **Medium** | 기본 서버 로그의 미처리 예외 원문 | API 자체는 정제된 500과 예외 타입 로그를 남긴다. Uvicorn h11의 ASGI 실행기가 전파된 예외를 `exc_info`로 기록한다. Uvicorn의 실제 h11 ASGI 예외 처리 함수와 합성 전송으로 500 응답에는 없는 원본 예외 문자열이 서버 로그 레코드에 포함되는 것을 확인했다. 실제 예외에 사용자 질문·DB 메시지·본문 등이 들어가는 경우 로그 저장소에서 접할 수 있으며 실제 민감 데이터는 조회하거나 재현에 사용하지 않았다. [미들웨어 재전파](../../src/api/main.py#L105) · [500 응답 Handler](../../src/api/exceptions.py#L92) |
| **Medium** | native와 생성 Client의 프록시 정책 차이 | native Client는 `trust_env=False`다. OpenAI SDK 기본 Client는 환경 프록시를 사용한다. 가짜 환경 프록시로 전송 객체 선택을 확인했고 네트워크 요청은 보내지 않았다. 프록시가 설정돼 있고 `NO_PROXY`에 Ollama가 없으면, 같은 origin의 Runtime 확인과 질문·근거를 포함한 생성 요청의 전달 경로가 달라질 수 있다. 해당 환경변수가 운영에 실제 설정됐는지는 확인하지 않았다. [Client 생성](../../src/api/lifespan.py#L83) · [기존 SDK Factory](../../src/agent/llm_client.py) |
| **Low** | 예외 Header가 JSON 표현을 덮어씀 | 합성 400의 `Content-Type: text/plain`가 JSON 응답에 그대로 남았다. `Content-Length: 0`도 실제 JSON 본문 길이를 가렸다. HTTP 프레이밍·클라이언트 파싱에 영향을 줄 수 있다. 현재 공개 경로에서 해당 충돌 Header를 직접 만들거나 외부가 공급하는 경로는 확인되지 않았다. 재현은 `test_forwarded_headers_cannot_override_the_json_representation` 2건이다. [Header 병합](../../src/api/exceptions.py#L64) |
| **Low** | 예외 Header 직렬화에서 2차 예외 | 합성 400의 인코딩할 수 없는 Header 값으로 `UnicodeEncodeError`가 발생해 500으로 대체됐다. 서버 UUID는 유지됐다. 현재 공개 경로가 이런 값을 전달하는 근거는 없었다. 재현은 `test_invalid_http_exception_header_does_not_replace_the_original_status`다. [Header 병합](../../src/api/exceptions.py#L71) |
| **Low** | 신규 환경의 RAG 설정 문서와 OpenAPI 보강 | `.env.example`에 RAG Reader 필수 5개 변수가 빠져 있다. 별도 설정 없이 예시를 사용하면 해당 Factory에서 시작을 마칠 수 없다. OpenAPI는 14절의 Header·응답 타입 정보를 생략한다. [환경변수 예시](../../.env.example) · [Reader 필수 설정](../../src/rag/reader_config.py#L29) |

Critical·High 수준의 결함은 검증 범위에서 관찰되지 않았다. URL 실패 4건과 Header 실패 3건을 신규 pytest에서 재현했다. 운영 배포 설정의 영향과 Context 기동 이후 경계는 별도의 오프라인 확인 및 코드 감사 결과다.

## 17. 필수 수정 사항과 권장 개선 사항

- **MVP 운영 환경 구성 전에** Ollama origin을 정규화한 뒤 허용하는 호스트 형식과 포트가 명시된 경우 그 값을 검사하고, Query·Fragment 구분 문자가 있는 origin은 거부한다. 기동 후에도 8,192를 유지하도록 Runtime 설정을 고정하고, 값이 바뀐 경우 실패시키는 경계를 마련한다. 사용 중인 환경에서 생성·검증 Client가 동일한 프록시 정책을 적용하는지 확인한다.
- **운영 로그 공개 전에** Uvicorn traceback과 접근 로그의 저장·열람 범위 및 정제 경로를 검증한다. HTTP 예외의 의미 있는 Header는 유지하되 JSON 표현 관련 Header는 응답 생성기가 소유하도록 하고, 전달할 수 없는 Header 값은 원래 오류 상태를 유지하는 방식으로 처리한다.
- **배포와 클라이언트 연동을 준비하며** RAG Reader 5개 항목을 빈 비밀번호 예시와 함께 문서화하고, OpenAPI에서 공통 응답 Header와 필수 상태 키를 선언한다. 실행 문서에 단일 worker를 명시한다. Graph 전체 지연 한도를 도입한다면, 제한 시간 이후에도 백그라운드 실행이 끝날 때까지 Lock을 유지하는 계약을 검증한다.

## 18. 현재 검증의 한계

- FastAPI의 실제 요청 처리와 원본 Lifespan 분기까지 검증했다. 실제 Ollama 추론, 운영 DB Reader 연결, MPS 임베딩·리랭킹, 실제 RAG 인덱스 메모리·지연은 이번 작업에서 측정하지 않았다. 일부 기존 테스트는 설치된 Gemma 토크나이저만 로드했다.
- ASGI 수준에서 연결 종료 및 취소를 검증했다. 물리 TCP 연결에서의 클라이언트·프록시 타임아웃, 다중 worker, 종료 유예 시간을 넘기는 실행, 과부하 및 장시간 안정성은 별도 검증 항목이다.
- 전체 회귀의 쓰기는 루트 가드로 준비·검증한 실행별 임시 DB와 합성 Reader 환경에 한정했다. 공식 평가 DB는 접근하지 않았다. DB 무결성 지문을 신규로 채취한 범위는 이번 감사에 포함되지 않는다.

## 19. 실제 API Smoke Test 진행 가능 여부

**제한된 내부 Smoke Test 진행 가능.** 별도 실행에서 Uvicorn `--workers 1`, 유효한 Ollama origin, 프록시 정책, 검증된 8,192 Context, SQL·RAG Reader 자격 증명과 읽기 전용 권한, 로컬 모델 준비를 먼저 확인한다. 합성·격리 데이터에서 `/health`, `/ready`, SQL/RAG/Both 각 1건과 실행 중 503 이후 복구를 확인할 수 있다. 부하 상황 및 실제 질문·답변의 의미 수용 여부는 별도 평가가 필요하다.

## 20. 최종 판정 및 파일 보존

**Phase 7 구현과 핵심 런타임 계약은 조건부 통과.** 신규 실패 7건은 API 설정과 예외 응답 경계를 고친 뒤 회귀 테스트로 재확인할 대상이다. 요청 UUID, 단일 Graph 실행·Lock 반환, 500 계약, Lifecycle 정리는 이번 환경에서 검증을 통과했다. 기존 평가 해시 불일치는 보관 자료의 무결성 보호로 인해 재현됐으며 보호 장치를 유지했다.

변경 범위는 신규 `tests/api/` Python 파일 12개와 이 보고서다. 감사 시작 전에 기록한 운영·DB·기존 테스트·문서·평가 스크립트·기존 평가 보고서·환경설정 파일의 SHA-256 **481개**를 다시 대조했고 모두 일치했다. Phase 6 최종 보고서의 보관 Manifest에 등록된 **20개** 파일도 전부 SHA-256을 통과했다. Agent·SQL·RAG·전체 회귀의 격리 DB 4개 삭제와 별도 합성 Reader 컨테이너 제거를 확인했다. 신규 테스트와 보고서는 프로젝트 경로에 저장했고 파일 존재와 보고서 내용을 재확인했다.

[신규 테스트](../../tests/api/) · 보관 평가 SHA-256 (별도 보관)
