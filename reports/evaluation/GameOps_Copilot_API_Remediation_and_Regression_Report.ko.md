# GameOps Copilot Phase 7-10B API 결함 수정 및 회귀 검증

> 역사적 검증 보고서의 공개판입니다. 보관 원자료와 실행 당시 환경은 기술 문서 인덱스에서 확인할 수 있습니다. [기술 문서와 보관 범위](../../docs/README.md#보관-자료)

2026년 12월 8일 KST · macOS arm64 · `gameops` Python 3.12.3

## 1. Executive Summary

이전 감사에서 실패한 API 테스트 **7건을 모두 수정**했다. 회귀 29건을 추가한 뒤 **175건 전부 통과**했다. 유효하지 않은 Ollama origin을 설정 단계에서 거부하고, HTTPException의 안전한 헤더를 유지하며, 요청 예외를 UUID가 포함된 500 응답으로 변환한다. API의 OpenAI SDK와 native HTTPX Client는 환경 프록시를 사용하지 않는다. Startup 이후에도 Answer 실행 경로에서 **8,192 Context Window**를 요구한다.

기존 Agent 묶음의 Answer V4 해시 실패 1건·준비 오류 8건 및 Router V3 PoC Xfail 1건은 이전과 같은 테스트와 원인에서 재현됐다. SQL Tool·SQL 응답 298건과 RAG 92건은 모두 통과했다. 전체 회귀 결과는 13절에 기록했다.

Phase 6 모델·프롬프트·생성 파라미터·검색 설정·Graph 연결을 보존했다. 실제 모델 추론과 운영·평가 DB 데이터 변경은 **각각 0건**이다. 이 범위에서 **Phase 7-10C의 제한된 실환경 Smoke Test를 시작할 수 있다.**

## 2. 수정 목적 및 범위

Phase 7 감사에서 확인한 Ollama URL, HTTPException 헤더, SDK 프록시 정책, 요청 중 Context Window, 미처리 예외 로그를 수정했다. 감사 보고서, Phase 6 최종 평가, README, 통합 컨텍스트, 현재 상태, 요구사항·constraints 및 환경변수 예시를 직접 대조했다. 기존 README와 컨텍스트 문서의 일부는 초기 구현 범위를 반영하므로 이번 판정은 소스와 테스트 결과를 기준으로 했다.

프로젝트 루트와 부모 디렉터리에는 `.git`이 없고 `git status --short --branch`는 종료 코드 128을 반환했다. 수정 전 507개 파일의 SHA-256과 편집 대상 원본 사본을 만들었다. 이전 Phase 7 감사의 시작 지문 481개도 작업 시작 시 모두 일치했다. 아래 diff는 저장한 원본 파일과 최종 파일을 `git diff --no-index`로 비교한 것이다.

[기존 API 감사](GameOps_Copilot_API_Implementation_Audit_and_Test_Report.ko.md) · [Phase 6 최종 평가](GameOps_Copilot_Final_End_to_End_Regression_Evaluation_Report.ko.md) · 현재 상태 (별도 보관) · [README](../../README.md) · 프로젝트 컨텍스트 (별도 보관)

## 3. 수정 전 Baseline

| 검증 범위 | 수집 | 통과 | 실패 | 오류 | Skip | Xfail | 출처 |
|---|---:|---:|---:|---:|---:|---:|---|
| API 수정 전 | 146 | 139 | 7 | 0 | 0 | 0 | 이번 작업에서 재실행, 0.39초, 종료 코드 1 |
| 기존 Agent | 996 | 986 | 1 | 8 | 0 | 1 | 이전 Phase 7 감사 |
| SQL Tool·SQL 응답 | 298 | 298 | 0 | 0 | 0 | 0 | 이전 Phase 7 감사 |
| RAG | 92 | 92 | 0 | 0 | 0 | 0 | 이전 Phase 7 감사 |
| 전체 | 7,596 | 7,579 | 8 | 8 | 0 | 1 | 이전 Phase 7 감사 |

| 수정 전 실패 Node ID의 함수 및 파라미터 | 실제 실패 | 수정 후 |
|---|---|---|
| `test_invalid_ollama_origin_is_rejected[host-with-space]` | `http://bad host`를 허용 | 통과 |
| `test_invalid_ollama_origin_is_rejected[empty-port]` | `http://localhost:`를 허용 | 통과 |
| `test_invalid_ollama_origin_is_rejected[empty-query]` | `http://localhost/?`를 허용 | 통과 |
| `test_invalid_ollama_origin_is_rejected[empty-fragment]` | `http://localhost/#`를 허용 | 통과 |
| `test_forwarded_headers_cannot_override_the_json_representation[Content-Type-text/plain-application/json]` | JSON 본문에 `Content-Type: text/plain` | 통과 |
| `test_forwarded_headers_cannot_override_the_json_representation[Content-Length-0-None]` | 본문이 있는데 `Content-Length: 0` | 통과 |
| `test_invalid_http_exception_header_does_not_replace_the_original_status` | Header 인코딩 실패로 원래 400 대신 500 | 통과 |

기존 실패 사례의 기대값을 유지했다. 별도로 기존 성공 테스트 한 건은 이번 요청에 따라 내부 예외 전파를 기대하는 대신, `raise_server_exceptions=True`에서도 정제된 500과 UUID가 반환되는지 검증하도록 바꿨다.

## 4. 결함별 발생 원인

| 항목 | 실제 발생 경로 |
|---|---|
| Origin 검증 | `urlsplit()`은 호스트 형식 전체를 검증하지 않으며 일부 공백과 제어문자를 제거한다. 빈 포트 구분자의 `.port`는 `None`이다. 빈 Query·Fragment의 파싱 값은 빈 문자열이다. 기존 문자열 연결에서 `/?` 또는 `/#` 뒤에 붙은 `/v1`은 API 경로에 포함되지 않았다. |
| HTTP 헤더 | JSONResponse를 만든 뒤 `response.headers.update(exc.headers)`를 호출해 JSON 표현 및 전송 메타데이터를 덮을 수 있었다. Latin-1로 만들 수 없는 값에서 예외가 한 번 더 발생했다. 본문이 없는 상태 코드에도 JSON을 만들었다. |
| SDK 프록시 | native Client는 `trust_env=False`였다. OpenAI SDK는 기본 HTTP Client를 만들어 환경 프록시를 적용했다. |
| Context 런타임 | Startup에서 8,192를 확인했으나 요청의 Answer Node는 그 값을 받지 않았다. 요청의 첫 조회와 생성 직전 조회에서 동일한 4,096을 반환하는 경우 그 요청 안에서는 설정 변경이 감지되지 않았다. |
| Uvicorn 로그 | 미들웨어에서 안전한 요약 로그를 남긴 뒤 예외를 다시 전파했다. 바깥쪽 Starlette ServerErrorMiddleware가 정제된 500을 전송한 후 예외를 다시 올렸고, Uvicorn은 원본 예외를 traceback과 함께 남길 수 있었다. |

## 5. 결함별 수정 설계

- **Origin**은 공백과 제어문자를 원문에서 먼저 검사한다. `urlsplit`의 Scheme·Credential·Path·포트 수치 검사를 그대로 활용하고, 빈 `?`·`#` 구분자, 빈 포트 및 IPv6 괄호 뒤의 잘못된 authority를 확인한다. 호스트의 IDNA 표현을 확인하므로 기존 도메인, IPv4, 괄호 IPv6, 단일 로컬 호스트와 선택적 끝 슬래시를 사용할 수 있다.
- **HTTP 예외**는 FastAPI의 본문 허용 판정을 적용한다. JSON 본문에 소유권이 있는 표현 헤더, 전송 헤더 및 요청 ID는 응답에서 정한다. 표현과 충돌하지 않는 인증·재시도·경로·캐시 헤더를 유지하며 malformed 헤더는 건너뛴다. 416의 `Content-Range`와 426의 `Upgrade`는 해당 상태의 의미에 맞게 처리한다.
- **프록시**는 SDK Factory에 선택적 `trust_env`를 추가했다. API만 `False`를 넘긴다. SDK가 제공하는 기본 HTTP Client 클래스를 쓰므로 SDK 기본 Redirect 동작을 유지한다. SDK 생성 중 실패하면 Factory의 ExitStack이 Client를 닫고, 생성 후에는 SDK와 Lifespan이 닫는다.
- **Context**는 API의 상수를 Graph의 선택적 설정으로 전달한다. Answer Node 첫 Runtime 조회에서 설정을 검증하고, 생성 직전의 기존 구조체 동일성 비교를 통해 기동 조건을 재확인한다. 실패하면 새 답변 생성을 중단한다. Runtime 조회나 생성 호출을 추가하지 않는다.
- **예외 경계**는 HTTP 미들웨어에서 `call_next`의 일반 `Exception`을 받아 공통 500 응답으로 반환한다. `request_failed`에는 예외 클래스와 UUID, 처리 시간, Method를 남긴다. 기존 404·405·422·503 Handler와 취소·종료의 제어 흐름을 유지한다.

## 6. 실제 Production Code 변경 내용

| 파일 | 변경 | 행 수 |
|---|---|---:|
| [config.py](../../src/api/config.py#L28) | 원문·authority·host·port 검사 | +24 / −4 |
| [exceptions.py](../../src/api/exceptions.py#L61) | 본문 허용 상태와 호환 Header 병합 | +58 / −17 |
| [main.py](../../src/api/main.py#L80) | HTTP 미들웨어에서 정제된 500을 반환 | +1 / −5 |
| [lifespan.py](../../src/api/lifespan.py#L83) | SDK 직접 연결과 API Context 요구값 전달 | +2 / −0 |
| [llm_client.py](../../src/agent/llm_client.py#L6) | 선택적 프록시 제어와 SDK 초기화 실패 시 자원 반환 | +21 / −7 |
| [graph.py](../../src/agent/graph.py#L125) | 선택적 Answer Context 요구값을 Node에 전달 | +2 / −0 |
| [answer_node.py](../../src/agent/answer_node.py#L22) | 초기 Runtime 확인 직후 Context 요구값 검사 | +6 / −0 |

기존 Factory·Node·미들웨어와 응답 생성 함수를 사용했다. 스키마, 의존성 등록 및 Reader 권한, AgentService·Lock, Context Budget 계산, SDK 또는 HTTPX 버전은 수정하지 않았다. 총 Production diff는 **7개 파일, 114줄 추가·33줄 삭제**다.

## 7. 주요 수정 전후 비교

| 경계 | 수정 전 | 수정 후 | 확인 |
|---|---|---|---|
| URL 파싱 | `if parsed.query or parsed.fragment`, `.port`만 검사 | 구분자 유무와 authority 원문도 확인 | 기존 4건 및 보강 11건 |
| JSON 예외 응답 | `headers.update(exc.headers)` | 호환되는 Header만 적용. 204·205·304 등은 빈 Response | 기존 3건, 전송·의미·본문 경계 8건 |
| SDK Client | 각 Client가 별도 기본 환경 정책 사용 | API 두 Client에 `trust_env=False`, 기존 SDK 호출 기본값 유지 | HTTP/HTTPS 직접 전송 객체 선택, NO_PROXY 기본 동작·자원 정리 |
| Answer Runtime | Startup 검사와 요청의 첫 조회 사이를 연결하지 않음 | Graph 구성에 8,192를 전달하고 두 Runtime 조회에 걸쳐 보존 | 첫 조회 불일치, 생성 직전 변경, 안정 상태의 정상 생성 |
| 500 응답 | `request_failed` 기록 뒤 `raise` | `return await handle_internal_error(request, exc)` | 강제 예외 전파 TestClient 모드, Uvicorn 실행 경로 및 UUID |

## 8. 기존 API 및 Agent 계약 보존 여부

`/health`, `/ready`, `/api/v1/ask`의 기존 스키마와 상태 코드·Error Code를 보존했다. HTTP 규칙상 본문을 허용하지 않는 상태에는 빈 응답을 보내고 UUID Header와 허용되는 메타데이터를 제공한다. 정상 Ask, 400·404·405·422·503·500 응답의 계약을 검증했다. Ready는 등록 상태이며 Agent가 실행 중에도 200이다.

한 프로세스에서 Lock을 non-blocking으로 획득하고 경합에서 503을 반환한다. 요청 Task의 취소와 ASGI 연결 종료 후에도 첫 Graph 종료까지 Lock이 유지됐다. 정상 및 예외 종료 후 재실행이 가능했다. 500 응답은 Graph 예외가 Lock을 해제한 뒤 생성된다.

Router `gemma4:e4b`·V1, Text-to-SQL 같은 모델·V2, Answer 같은 모델·V2·Legacy Context의 기본 설정을 보존했다. Temperature, Reasoning Mode, Max Tokens, BGE-M3와 Qwen Reranker, Provenance, Router·SQL·RAG·Answer Graph 순서는 이전 동작을 유지한다. 독립 Graph와 평가 실행기는 옵션 기본값인 `None`으로 기존 Runtime 검증을 계속 사용한다.

[서비스 및 Lock](../../src/services/agent_service.py) · Phase 6 운영 구성 (별도 보관)

## 9. 신규 Regression Test 설계

| 테스트 파일 | 편집 | 추가 수집 | 확인 범위 |
|---|---|---:|---|
| `test_config.py` | 수정 | 11 | 공백·제어문자·잘못된 호스트/IPv6와 끝 슬래시·FQDN·IDNA·IPv6 scope |
| `test_exception_handlers.py` | 수정 | 8 | 기존 7건 중 HTTP 실패 3건 유지, 전송 헤더 제거, 307/416/426, 본문 없는 103/204/205/304, 내부 예외 미전파 |
| `test_lifespan.py` | 수정 | 2 | 실제 두 HTTP Client 객체의 정상·실패 종료와 기존 초기화 순서. native 요청은 `send`를 모킹 |
| `test_observability.py` | 수정 | 1 | Uvicorn h11 ASGI 실행 함수에서 합성 비밀 마커·traceback 미전파 |
| `test_llm_client.py` | 신규 | 4 | HTTP/HTTPS, HTTP_PROXY·HTTPS_PROXY·ALL_PROXY·NO_PROXY, 기존 SDK 기본 경로, 생성 예외 후 close |
| `test_runtime_contract.py` | 신규 | 3 | 실제 FastAPI Lifespan·LangGraph, HTTPX MockTransport와 SDK 응답 대역. 4,096·16,384에서 생성 차단, 8,192에서 답변·조회 횟수 |
| 합계 | 6개 파일 | **29** | 기존 API 146건을 포함해 175건 |

동시성·취소의 검증에는 기존 Event 기반 테스트를 재사용했다. 모든 API 테스트는 원본 설정 로더가 실제 Ollama에 접속하는 것을 막는 기존 가드를 유지했다.

[API 테스트](../../tests/api/)

## 10. 실제 테스트 실행 명령어

프로젝트 루트에서 Python 3.12.3과 pytest 8.4.2를 사용했다. FastAPI 0.165.2, Starlette 1.10.0, Uvicorn 0.55.0, OpenAI 3.55.1, HTTPX 0.28.1을 유지했다. `pip check`는 충돌을 보고하지 않았다. API 단독 실행만 `--confcutdir=tests/api`를 적용했다. 기존 모듈과 전체 회귀는 루트 격리 DB 가드를 사용했다.

```zsh
export PYTHONDONTWRITEBYTECODE=1
audit_tmp=[검증 당시 로컬 경로]

./gameops/bin/python -m pip check
./gameops/bin/python -m pytest --confcutdir=tests/api -p no:cacheprovider \
  -q -ra --tb=short --junitxml="$audit_tmp/baseline.xml" tests/api
./gameops/bin/python -m pytest --confcutdir=tests/api -p no:cacheprovider \
  -q -ra --tb=short --junitxml="$audit_tmp/api.xml" tests/api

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
shasum -a 256 -c reports/evaluation/GameOps_Copilot_Final_End_to_End_Regression_Evaluation_Report.sha256
```

회귀의 PostgreSQL 테스트는 로컬 가드가 새로 생성하는 `gameops_test_pytest_*`에서 실행했다. 실제 SQL Reader Provenance와 Deterministic Compute 시험은 별도의 PostgreSQL 16.14 tmpfs 컨테이너에 프로젝트 스키마·시드와 `tests/sql/executed_sql_provenance_seed.sql`을 적재했다. `SQL_READER_*`와 두 Reader 시험용 환경변수는 해당 임시 루프백 포트와 격리 Reader에만 적용했다. SQL Reader 역할은 이 컨테이너에서 기존 프로비저닝 SQL로 구성했다. 개발·평가 `gameops`에는 쓰기를 수행하지 않았다.

동시성과 요청 취소를 포함한 29건을 별도로 다시 실행했고 모두 통과했다. 0.16초, 종료 코드 0이다.

```sh
PYTHONDONTWRITEBYTECODE=1 ./gameops/bin/python -m pytest --confcutdir=tests/api \
  -p no:cacheprovider -q tests/api/test_agent_service.py \
  tests/api/test_asgi_concurrency.py tests/api/test_endpoints.py
```


## 11. 신규 API 테스트 결과

| 실행 | 수집 | Passed | Failed | Error | Skipped | Xfailed | Xpassed | Deselected | 시간 | 종료 코드 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 수정 전 재현 | 146 | 139 | 7 | 0 | 0 | 0 | 0 | 0 | 0.39초 | 1 |
| 수정 후 | 175 | 175 | 0 | 0 | 0 | 0 | 0 | 0 | 0.56초 | 0 |

수정 후 기존 실패 7건 및 추가 29건을 모두 통과했다. 기존 API 테스트 Node ID 하나가 새 미전파 계약 검증으로 바뀌었다. 이전 API 테스트의 나머지 항목은 제거하거나 약화하지 않았다.

## 12. 기존 모듈 Regression 결과

| 범위 | 수집 | Passed | Failed | Error | Skipped | Xfailed | Xpassed | Deselected | 시간 | 종료 코드 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Agent·Client·Context·평가 실행기 | 996 | 986 | 1 | 8 | 0 | 1 | 0 | 0 | 13.25초 | 1 |
| SQL Tool·SQL 응답 | 298 | 298 | 0 | 0 | 0 | 0 | 0 | 0 | 1.36초 | 0 |
| RAG | 92 | 92 | 0 | 0 | 0 | 0 | 0 | 0 | 6.22초 | 0 |

기존 Client 호출과 Runtime 검증은 Agent 묶음의 Graph·Context Budget·E2E 평가 실행기에서 검증했다. API 전용 정책과 실제 SDK·native Client 종료는 9절의 추가 회귀에서 검증했다.

## 13. 전체 Regression 결과

| 범위 | 수집 | Passed | Failed | Error | Skipped | Xfailed | Xpassed | Deselected | 시간 | 종료 코드 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 전체 `tests/` | 7,625 | 7,615 | 1 | 8 | 0 | 1 | 0 | 0 | 221.16초 | 1 |

비교 기준은 이전 감사 전체의 pytest Node ID와 결과 종류다. 기존 실패와 준비 오류 스택에는 `Historical source or Evidence Processing implementation differs.`가 동일하게 나타났다. 기존 답변 변조 시험은 보관 데이터 변경을 검사하기 전에 보관 구현 해시 검사에서 중단된다.

| 구분 | 기존 Node ID |
|---|---|
| Failed | `test_answer_prompt_context_benchmark.py::test_archived_response_tampering_is_rejected` |
| Error | `test_fixed_sample_reuses_36_responses_and_historical_judgments` |
| Error | `test_full_message_measurement_and_pair_controls` |
| Error | `test_execution_plan_reproducible_and_alternates` |
| Error | `test_runtime_uses_empty_messages_and_checks_historical_window` |
| Error | `test_live_capture_saves_length_and_http_failures_then_continues` |
| Error | `test_cli_saves_new_run_without_opening_generation_client[False-True-blocked]` |
| Error | `test_cli_saves_new_run_without_opening_generation_client[True-True-blocked]` |
| Error | `test_cli_saves_new_run_without_opening_generation_client[False-False-preflight_completed]` |
| Xfail | `test_router_response_format_poc.py::test_router_v3_matches_historical_poc_bytes` |

오류 8건은 모두 `tests/test_answer_prompt_context_benchmark.py`의 준비 fixture에서 발생했다. 현재 `answer.py`의 SHA-256은 Phase 6에서 기록한 `379e88e9a1eb868cecacb34510d5feaaf0578521103070acf8d0f3e641d313ec` 그대로다. 기존 테스트는 새로 제외하거나 Xfail 처리하지 않았다.

[Answer V4 보관 해시 검사](../../try_answer_prompt_context_benchmark.py#L224) · [기존 회귀 결과](GameOps_Copilot_Final_End_to_End_Regression_Evaluation_Report.ko.md#4-과거-v4-재현성-오류와-최종-회귀-테스트)

## 14. 수정 전후 비교

API 수집은 146 → 175건, 실패는 7 → 0건, 통과는 139 → 175건이다. 전체 회귀의 수집은 7,596 → 7,625건이다. 이전에 실패한 7건과 추가 29건이 통과로 집계됐다. 이전 전체 실행의 Node ID와 JUnit을 대조했다. 기존 Node ID 1건은 내부 예외 미전파 테스트로 대체됐고 신규 테스트 29건을 합쳐 추가 Node ID는 30건이다. 기존 비통과 Node ID 중 결과가 바뀐 7건은 모두 이번 수정 대상이다. 전체 통과 수는 7,579 → 7,615건이며 신규 회귀는 0건이다.

## 15. 수용 기준 충족 여부

| 기준 | 판정 | 근거 |
|---|---|---|
| 기존 API 실패 7건 해결 및 API 오류 0 | 충족 | 175/175 |
| 추가 Regression 모두 통과 | 충족 | 신규 29/29 |
| URL 계약·정상 형식 유지 | 충족 | 이전 실패 4건, 추가 origin 11건과 기존 독립 설정 테스트 |
| HTTP 오류·헤더 의미 유지 | 충족 | 일반 오류 스키마, 호환 Header, 본문 없는 상태 |
| API Client 프록시 정책 통일 | 충족 | 환경 프록시가 주입된 HTTP/HTTPS에서 모두 직접 전송 선택 |
| Context 8,192 강제 | 충족 | Startup 및 Answer Runtime 검증, 변경 시 생성 호출 차단 |
| 미처리 HTTP 예외 정제 | 충족 | 500·UUID·안전 로그 유지 및 h11 서버 예외 로그 미발생 |
| 단일 실행·요청 취소 | 충족 | 기존 Event 기반 경합·연결 종료·Task 취소 시험 통과 |
| 기존 기능 대비 추가 회귀 0건 | 충족 | 기존 실패 1·오류 8·Xfail 1의 Node ID와 원인 동일 |
| 기존 평가 아티팩트 유지 | 충족 | Phase 6 Manifest와 작업 지문 대조 |
| 실제 모델 추론·운영 및 평가 DB 변경 | 충족 | 모두 0건, 기존 DB 테스트 쓰기는 격리 환경에 한정 |

## 16. 보안 및 런타임 계약 검증

합성 원본 예외 마커는 HTTP 500 본문과 Uvicorn 로그에 나타나지 않았다. 반환된 UUID는 응답 Header와 Body 및 애플리케이션 실패 로그에 동일하게 사용됐다. Uvicorn 기본 Logger와 로깅 레벨을 유지했다. 사용자가 제공한 요청 ID와 HTTPException에 있던 같은 이름의 Header는 서버 UUID로 대체된다.

Startup과 Ask 사이 Runtime Context가 4,096으로 변했을 때 Answer 근거 준비 전에 정제된 500을 반환했다. 요청 내 근거 준비가 끝난 후 16,384로 변한 경우에도 기존 재검증이 Answer SDK 호출을 차단했다. 8,192가 유지된 경우 Legacy Context의 입력 예산 6,080에서 합성 답변이 정상 반환됐다. 모의 Graph는 원래 순서에 따라 Router 단계까지 진행했다. 입력 예산 산식과 Runtime의 모델 digest·Runner·버전 검증은 기존에 사용하던 코드다.

## 17. 기존 평가 아티팩트 무결성

변경 전 지문 507개 중 수정 대상 11개를 제외한 496개가 일치했다. `.env`, `.env.example`, `CURRENT_STATUS.md`, 기존 API 감사, 평가 실행기, DB 스키마·시드, 프롬프트 및 공통 Context Budget 소스의 지문이 유지됐다. `data/evaluation/` 257개 파일도 별도로 해시 대조했다. Phase 6 최종 End-to-End Manifest **20/20**을 통과했다.

이전 Answer·Text-to-SQL 보고서의 Manifest는 당시의 `CURRENT_STATUS.md` 지문을 포함한다. 현재 파일은 그 두 과거 지문과 다르며, 이번 작업 전후 파일 지문은 같다. 해당 두 Manifest의 나머지 항목은 각각 29/29, 17/17이 일치했다.

Phase 6 E2E Manifest (별도 보관) · 이전 Answer Manifest (별도 보관) · 이전 SQL Manifest (별도 보관)

## 18. 남은 결함 및 한계

- 역사적 Answer V4 해시 검사와 Router V3 PoC 예상 실패는 이번 작업 범위 밖이다. 보호 장치와 기존 결과를 보존했다.
- 일반 HTTP 요청 오류를 ASGI 응답을 반환하기 전에 정제한다. 이미 전송을 시작한 뒤의 streaming 실패, Startup·Shutdown, 작업 취소와 프로세스 종료, 외부 라이브러리가 직접 쓰는 로그는 이번 경계의 밖이다. 1xx의 빈 본문은 ASGI에서 확인했다. 실제 Uvicorn의 다중 응답 또는 프로토콜 전환은 검증하지 않았다.
- Context는 기존 두 런타임 조회에서 확인한다. 둘째 검증과 실제 생성 사이의 외부 교체를 원자적으로 막는 서버 기능은 없다. Ready는 서비스 등록 여부를 제공한다.
- 기존 환경변수 문서의 RAG Reader 항목 누락과 OpenAPI의 일부 응답 Header 문서화는 별도 문서 보강 항목이다. 실제 모델과 운영 Reader 연결, 물리 TCP 연결 취소 및 부하를 이번 검증의 통과 분모에 포함하지 않았다.

## 19. 실제 API Smoke Test 진행 가능 여부

**Phase 7-10C 진행 가능.** 별도의 내부 Smoke Test에서 Uvicorn 단일 worker, 유효한 Ollama origin, 실제 Context 8,192, 읽기 전용 SQL/RAG Reader 및 로컬 모델 준비를 확인한다. 그 환경에서 Health·Ready, SQL/RAG/Both 응답, Agent 경합 중 503과 복구를 확인할 수 있다. 이번 작업에서 실제 API Smoke Test는 실행하지 않았다. `CURRENT_STATUS.md`의 Phase 7 최종 완료 처리는 Smoke Test 이후로 보류한다.

## 20. 최종 판정

**Phase 7-10B 오프라인 수용 기준 충족.** 감사에서 재현한 기능 결함을 수정했고 운영 Agent 구성과 기존 평가 기준을 유지했다. 운영·평가 DB 변경과 실제 모델 추론은 0건이다. 회귀용 격리 DB 4개가 삭제됐고 합성 SQL Reader 컨테이너 제거도 확인했다.

수정한 Production 파일 7개, 수정한 테스트 파일 4개, 새 테스트 파일 2개 및 이 보고서를 프로젝트에서 확인했다. 이전 감사 보고서는 유지했다.

[수정 코드](../../src/api/) · [검증 코드](../../tests/api/) · [이전 감사](GameOps_Copilot_API_Implementation_Audit_and_Test_Report.ko.md)
