# 공개본 테스트 계약

프로젝트 루트에서 Python 3.12.3 arm64 가상환경을 만든 다음 테스트 의존성을 설치합니다.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt -c constraints-py312-macos-arm64.txt
.venv/bin/python -m pip check
```

## DB와 모델 없이 실행

API 및 시각화, Agent Graph, Answer, Evidence, SQL Validator와 RAG의 테스트는 HTTP·DB·모델 호출을 fixture나 mock으로 검증합니다. SQL Executor는 단위 테스트만 별도 선택합니다. 루트 `conftest.py`는 격리 PostgreSQL을 준비하므로 아래 명령에서는 `--confcutdir=tests`로 DB Bootstrap을 호출하지 않습니다. `--confcutdir`는 소스·테스트에 적용하는 새 조건문 없이 테스트 환경만 고릅니다.

```sh
export PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
export OLLAMA_MODELS="$(mktemp -d)"
unset GAMEOPS_EXECUTED_SQL_ISOLATED_PORT

.venv/bin/python -m pytest --confcutdir=tests -p anyio.pytest_plugin -q \
  tests/api tests/visualization tests/rag tests/sql_tool/test_sql_validator.py \
  tests/test_agent_pipeline.py tests/test_answer.py tests/test_answer_context.py \
  tests/test_answer_provenance.py tests/test_answer_response.py tests/test_context_budget.py \
  tests/test_deterministic_compute.py tests/test_evidence_processor.py \
  tests/test_executed_sql_provenance.py tests/test_rag_semantic_metadata.py \
  tests/test_semantic_metadata.py tests/test_text_to_sql_response.py -rs

.venv/bin/python -m pytest --confcutdir=tests -q tests/sql_tool/test_sql_executor.py \
  -k 'measure_result_bytes or limit_result_bytes or handles_connection_failure or does_not_connect or executes_validated_single_view or rejects_disallowed_conditions_before_connecting'
```

첫 명령은 실제 토크나이저가 필요한 Agent 9건과 테스트 PostgreSQL이 필요한 5건의 기존 Skip을 보고합니다. 두 번째 명령의 25건은 전용 Reader 설정과 실제 DB를 사용하는 계약입니다. SQL Validator와 결과 제한 단위 검사는 어느 모드에서도 반복할 수 있습니다.

## Frontend

```sh
cd frontend
npm ci
npm run typecheck
npm run lint
npm test
npm run build
PLAYWRIGHT_CHROME=1 npm run test:e2e
```

Chrome 대신 Playwright Chromium을 쓸 때는 [Frontend 안내](../frontend/README.md)를 따릅니다. 브라우저 테스트는 루프백 4179에서 Vite Preview를 띄우고 저장한 계약 응답을 사용합니다.

## 역사적 재현과 추가 검증

| 대상 | 필요한 환경과 보관 파일 |
| --- | --- |
| 모델 토크나이저 실측 | `tests/test_evidence_validator.py`와 `tests/test_agent_pipeline.py`의 토크나이저 9건. Quick Start와 동일한 `OLLAMA_MODELS`의 Gemma E4B 로컬 manifest와 tokenizer/config blob이 필요합니다. 호출은 mock을 사용합니다. |
| PostgreSQL 통합 | 전체 pytest의 루트 가드는 별도 테스트 호스트 `127.0.0.1:5432`, 관리자 `gameops_admin`과 격리된 테스트 DB를 요구합니다. SQL Executor의 Reader 통합은 별도 `SQL_READER_*` 구성이 필요하며, PostgreSQL Provenance·파생값 통합은 `GAMEOPS_EXECUTED_SQL_ISOLATED_PORT`와 `tests/sql/executed_sql_provenance_seed.sql`을 사용합니다. SQL/RAG Reader·HBA의 수동 통합 확인은 새 PostgreSQL에서 해당 문서의 계약을 따릅니다. [SQL Reader 인증](READER_AUTH_6-1G-R2.md) · [RAG Reader 인증](RAG_READER_AUTH_6-2A-4E.md) |
| `test_grouped_computation_results.py`, `test_answer_evidence_budget_integration.py` | `data/evaluation/answer_context_format_evaluation/20261201_155307_504102/results.json`의 실제 저장 행·토큰 입력 증거를 읽습니다. 후자의 일부 케이스에는 실제 Gemma 토크나이저도 필요합니다. |
| `test_structured_answer_poc.py` | 공개된 `structured_answer_poc_questions_v1.json`, 실제 Gemma 토크나이저, `data/evaluation/evidence_processing_evaluation/20261202_161650_259689/`의 `run.json`, `preflight.json`, `results.json`, 최종 비교 `data/evaluation/evidence_processing_final_comparison/20261202_193759_553556/`의 `preflight.json`·`results.json`과 공식 Snapshot Manifest를 조합해 비교군을 복원합니다. |
| `test_answer_prompt_context_benchmark.py` | Evidence Processing A `20261202_161650_259689`, Ablation `data/evaluation/evidence_processing_ablation/20261202_190446_399722/`, 최종 비교 `20261202_193759_553556`의 `run.json`·`preflight.json`·`results.json`, A·최종 비교의 리뷰 집계 `paired_summary.json`·`semantic_summary.json`, `data/evaluation/answer_evaluation/20261127_134722_218656/`의 과거 E4B V1~V3 응답 JSON, 공식 Manifest와 Gemma 토크나이저가 필요합니다. 보관된 구현 SHA도 확인합니다. |
| `test_end_to_end_benchmark.py` 및 최종 E2E Runner | `data/evaluation/end_to_end_questions_v1_validation.json`과 `reports/final/gameops-eval-5433-20261127T170148+0900.manifest.json`을 원본 해시로 읽습니다. 라이브 평가에는 같은 Snapshot의 DB dump, Reader, 검증된 로컬 모델·코퍼스·인덱스가 추가로 필요합니다. |
| Router·SQL·시각화 과거 평가 실행기 | `try_router_response_format_poc.py`는 초기 E2E `20261207_102031_898a6dc4e3f8/results.json`의 기준 응답을, `try_text_to_sql_regression_e2e.py`는 공식 Manifest·질문 검증, 초기 E2E `20261207_102031_898a6dc4e3f8/`의 `run.json`·`preflight.json`·`results.json`과 저장 SQL 비교 파일을, `scripts/evaluate_visualization.py`는 최종 E2E `20261207_152412_442b16a3ce9d/results.json`을 참조합니다. [Router 비교 기록](BENCHMARKS.md) |

역사적 전체 Backend는 **7,757 passed / 7,767 collected**, 기존 실패 1·오류 8·strict Xfail 1이었습니다. 실패는 `test_answer_prompt_context_benchmark.py::test_archived_response_tampering_is_rejected`, 오류는 같은 모듈의 과거 A 구현 SHA에 의존하는 `prepared` fixture 계열입니다. Router Xfail은 `test_router_response_format_poc.py::test_router_v3_matches_historical_poc_bytes`이며 현재 V3의 바이트가 실험 시점 SHA와 다릅니다. 해당 테스트와 기존 표시를 유지했습니다. [역사적 전체 회귀 상세](../reports/evaluation/GameOps_Copilot_Visualization_Implementation_and_Test_Report.ko.md)

## 공개 후보 검증 결과

2026-12-08 임시 복사본 기준입니다. DB와 Ollama 생성 호출 없이 Python 설치·검사를 실행했습니다.

| 검사 | 결과 |
| --- | --- |
| 새 Python 3.12.3 테스트 환경 | 요구 파일·Constraint 설치, `pip check`, FastAPI OpenAPI와 Agent·SQL·RAG·Visualization import 통과 |
| Backend 제품 계약 | **1,331 통과**, 원래 조건에 따른 Skip 14(토크나이저 9 + DB 5), 오류·실패 0. API 및 Visualization 317건 포함 |
| 기존 Gemma 토크나이저 사용 | **80 통과**. 기본 명령의 기존 Skip 9건 재실행과 Evidence Validator 71건을 포함. |
| SQL Executor 단위 | **19 통과**, DB 통합 25건 선택 범위 밖. DB 입력 설정 없이 전체 파일을 먼저 점검했을 때 해당 25건은 Reader 설정이 필요해 fixture 단계에서 오류를 반환 |
| Frontend | Node 22.23.2·npm 12.0.2의 `npm ci`, TypeScript, ESLint, Production Build 통과. Vitest **29/29**, Google Chrome Playwright **19/19** |
| 이번 미실행 범위 | 신규 Compose DB 실기동, DB 통합 테스트, 운영·평가 DB 접속, 실모델 초기화·생성, 전체 Backend 회귀와 실제 서비스 Smoke는 Phase 10B 재실행 범위와 분리 |

실제 모델 실행과 별도 보관본의 완전 재현은 해당 Phase의 기존 보고서를 기준으로 읽습니다. [Phase 9 재현성 검증](../reports/evaluation/GameOps_Copilot_Environment_Integration_and_Reproducibility_Report.ko.md)
