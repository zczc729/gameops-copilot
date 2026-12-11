# GameOps Copilot

**게임 운영 질문에 읽기 전용 SQL과 운영 문서 검색으로 답하는 로컬 분석 Agent.** 모바일 수집형 RPG의 세계관, 운영 사건, 행동 로그와 평가 정답은 합성 데이터로 구성했습니다.

“아데나 출시 공지에는 어떤 신규 상품이 있었고, 같은 기간 성공 결제액 상위 상품은 무엇인가?”라는 질문에 출시 공지의 설명과 DB 집계를 함께 반환합니다. 분석 결과에서 실제 SQL 조회 범위와 차트의 원본 값도 확인할 수 있습니다.

[로컬 실행](docs/QUICK_START.md) · [검증 명령](docs/TESTING.md) · [기술 문서와 평가](docs/README.md)

## 서비스 데모

Phase 8C에서 Chrome → Vite Preview → FastAPI → LangGraph를 연결해 공식 합성 Snapshot으로 실행한 화면입니다. 공개 사본에서는 요청 ID 영역을 가렸습니다. 이후 Phase 8D의 선 차트 상호작용 수정은 저장된 API 응답으로 검증했습니다. [실제 서비스 통합](reports/evaluation/GameOps_Copilot_Frontend_Integration_Test_Report.ko.md) · [Phase 8D 회귀](reports/evaluation/GameOps_Copilot_Frontend_Remediation_and_Regression_Report.ko.md)

![아데나 출시 공지 검색과 기간별 결제액 집계의 SQL 및 RAG 복합 분석](docs/screenshots/sql-rag-bar.png)

[초기 분석 화면](docs/screenshots/workspace.png) · [스테이지 도전 횟수와 스태미나 KPI](docs/screenshots/kpi.png) · [일별 세션 수 Line Chart](docs/screenshots/line.png) · [세션 수와 평균 지속 시간 Table](docs/screenshots/table.png)

## 시스템 아키텍처

![React, FastAPI, LangGraph, PostgreSQL과 로컬 모델의 실행 구조](docs/architecture/GameOps_Copilot_System_Architecture.png)

Both는 SQL 경로를 먼저 처리한 뒤 RAG를 순차 실행합니다. SQL 생성 거부·실패 시에도 Both는 RAG를 진행합니다. FastAPI의 수명주기에서 Reader, RAG 인덱스, 모델 클라이언트와 토크나이저, Graph를 초기화합니다. 응답의 시각화는 AgentService가 Graph 반환 후 구성합니다. [Graph 분기](src/agent/graph.py) · [FastAPI 수명주기](src/api/lifespan.py) · [AgentService](src/services/agent_service.py) · [상세 구성도](docs/README.md#아키텍처와-처리-흐름)

## 핵심 설계

| 영역 | 설계 목적과 구현 |
| --- | --- |
| 관계형 게임 도메인 | 사용자 상태와 세션·전투·결제·CS 이벤트를 연결합니다. 참조 무결성과 경제 원장을 DB 제약과 트랜잭션으로 관리합니다. |
| 합성 데이터 | 플레이·성장·구매 행동 규칙에 난이도 조정, iOS 장애, 재화 이벤트를 적용해 운영 질문의 교차 검증 데이터를 만듭니다. |
| SQL 실행 경계 | SQLGlot AST에서 단일 SELECT·허용 View·함수·구문을 검증합니다. 별도 Reader, 읽기 전용 트랜잭션, 5초 Statement Timeout, 500행·1 MiB 결과 제한을 적용합니다. |
| Text-to-SQL | Schema Context와 JSON 응답 계약을 정의하고, Gold SQL 실행 결과·거부·지연을 비교해 E4B와 Prompt V2를 선정했습니다. |
| 검색 | RAG Reader의 운영 지식 View를 BGE-M3로 임베딩하고 Qwen3 Reranker로 재정렬합니다. 현재 코퍼스에서 문서 행 하나가 기본 검색 단위입니다. |
| Router | 운영 지표, 운영 문서, 복합 질문을 분류하고 Both에서는 원본 질문의 조건이 SQL과 RAG 하위 질문에 보존되도록 분해합니다. |
| Evidence Processing | SQL의 단위·집계·반환 범위와 RAG 문서 메타데이터를 검증해 모델이 볼 수 있는 데이터의 경계를 기록합니다. 내부 근거 처리와 검증을 거쳐 Legacy Context를 구성합니다. |
| Answer Generation | Gemma 4 E4B와 Answer Prompt V2에 Legacy Context를 전달해 자유서술 답변을 생성합니다. |
| Context Budget | 실제 Gemma 토크나이저로 전체 메시지를 측정하고 필요 시 근거 행·문서의 표시 범위를 줄입니다. |
| Answer Provenance | 실제 실행 SQL에서 확인한 View와 Executor 및 Context의 SQL 결과 잘림 범위를 시스템 섹션에 덧붙입니다. 문서별 사용 여부·문장별 인용 정확성·답변의 사실 정확성은 별도 평가 대상입니다. |
| API 자원 관리 | 초기화한 런타임을 재사용합니다. 단일 Worker 실행 락으로 동시 요청을 제어하며 실행 중에는 새 요청에 `503 AGENT_BUSY`를 반환합니다. |
| 결정론적 시각화 | SQL 반환 근거·단위·차원에 따라 KPI, Bar, Line, Table을 결정합니다. 누락·호환 불가 시 본문 답변을 유지합니다. |
| 격리 재현 | 버전 제약과 npm Lockfile, Compose Schema·Seed, 전용 Reader 설정으로 새 Mac 환경에서 로컬 실행 절차를 재현할 수 있게 했습니다. |

## 평가와 벤치마크

아래는 원본 프로젝트에서 기존 개발 평가셋을 재사용한 역사적 평가 결과입니다. 코드 기반 자동 평가로 실행 결과·경로·응답 계약 등을 집계하고, ChatGPT 보조 의미 평가로 SQL 조건·답변의 사실과 근거 등을 검토했습니다. 평가 범위는 표에 명시된 개발 문항과 조건입니다.

| 평가 | 결과 | 조건 |
| --- | --- | --- |
| Text-to-SQL | 공식 EX **36/40 (90.0%)**, 의미 검토 보조 **35/40 (87.5%)**, 범위 밖 질의 거부 **100% (10/10)** | 50문항(조회 40, 거부 10), Gemma 4 E4B + V2. 최초 생성 평균 7.902초·P95 8.617초. 후속 V2 JSON 회귀는 7.680초·8.462초. [초기 모델 비교](docs/GameOps_Copilot_Text_to_SQL_Evaluation_Report.ko.md) · [V2/V3 회귀](reports/evaluation/GameOps_Copilot_Text_to_SQL_Regression_Evaluation_Report.ko.md) |
| Router | Router 60문항 **98.3% (59/60)**, E2E 30문항 **90.0% (27/30)**, 합산 **95.6% (86/90)** | 기존 Router 60문항과 E2E 30문항, E4B + V1, `json_object`. 전용 Router 회귀의 경로 분류 결과. [측정 조건](docs/BENCHMARKS.md) |
| RAG Retrieval | Dense Hit@1 **11/12**, Hit@3 **12/12**, MRR **0.9583**. Reranking 후 **12/12**, **12/12**, **1.0** | 운영 문서 6개·검색 질문 12개. BGE-M3와 Qwen3-Reranker-0.6B, Answer 프롬프트 없이 순위 평가. [검색 평가](docs/BENCHMARKS.md) |
| Answer Generation | 의미 통과 **37/60**, 생성 **59/60**, 사실 정확성 **52/59** | 고정 근거 60문항, E4B + V2, 평균 6.842초·P95 13.977초. [답변 평가](reports/evaluation/GameOps_Copilot_Answer_Generation_Evaluation_Report.ko.md) |
| 최종 E2E | **Strict 15/30 (50.0%)**, **Final 17/30 (56.7%)**, Graph Completion **29/30 (96.7%)**, Router 경로 **27/30 (90.0%)** | 운영 Graph, 공식 합성 Snapshot, E4B Router V1·SQL V2·Answer V2. Graph 평균 **53.782초**, P95 **95.248초**. [최종 회귀](reports/evaluation/GameOps_Copilot_Final_End_to_End_Regression_Evaluation_Report.ko.md) |
| 실제 서비스 Smoke | **5/5** | 실제 Chrome에서 미리 고른 SQL·RAG·Both 대표 질문의 경로·의미·출처를 확인. [8C 실제 서비스 결과](reports/evaluation/GameOps_Copilot_Frontend_Integration_Test_Report.ko.md) |
| 자동화 회귀 | Backend **7,757 passed / 7,767 collected**, 기존 실패 1·오류 8·Xfail 1. Vitest **29/29**, Chrome Playwright **19/19** | Phase 9 원본 회귀. API·Visualization **317건**은 Backend 범위에 포함. Frontend 브라우저 회귀는 Fixture 기반. [Phase 9 보고서](reports/evaluation/GameOps_Copilot_Environment_Integration_and_Reproducibility_Report.ko.md) |

E2E의 Final은 생성 성공과 적용되는 내용 기준의 충족을 뜻합니다. Strict는 Final 기준에 기대 Router 경로·분해, SQL 결과와 의미 또는 명시적 거부, 필수 RAG Context와 Provenance 계약을 더한 지표입니다. 최종 E2E 복합 질문에서는 두 하위 질문의 조건을 보존한 문항이 **6/10**이었습니다. 공개본에서 다시 실행한 테스트는 별도 문서에 기록했습니다. [공개본 테스트 결과](docs/TESTING.md)

## 엔지니어링 문제와 의사결정

- **로컬 Text-to-SQL 모델 선택.** 더 큰 모델이 정확할 수 있지만 대기 시간이 늘어납니다. 같은 Prompt V2와 합성 50문항에서 실행 결과·거부·생성 지연을 비교했습니다. Gemma 4 12B는 공식 39/40, E4B는 36/40이었습니다. 평균 SQL 생성 시간은 **31.146초 → 7.902초**로 **74.6%** 감소했습니다. 로컬 시연에서는 E4B를 채택하고, 단일 Snapshot에서 우연히 값이 일치한 문항을 의미 점수에서 제외했습니다. [모델 비교](docs/GameOps_Copilot_Text_to_SQL_Evaluation_Report.ko.md)
- **근거 처리와 모델 입력 형식.** 동일 근거 53문항의 전체 통과는 Legacy **35/53**, Full **31/53**, Completeness Only **34/53**, Computation **34/53**이었습니다. Full은 Legacy 대비 평균 입력 토큰이 **15.1%** 늘었습니다. 내부 근거 처리와 검증을 유지하고 모델 입력에 Legacy Context를 채택했습니다. [최종 비교](reports/evaluation/GameOps_Copilot_Evidence_Processing_Final_Comparison_Report.ko.md)

  ![동일 근거 53문항의 네 가지 Context 형식별 전체 통과 결과와 평균 입력 토큰 비교](docs/architecture/GameOps_Copilot_Evidence_Processing_Comparison.png)

- **토큰 한도와 SQL 출처.** 문자 수 제한과 모델의 출처 서술만으로는 실제 입력과 조회 범위를 확인하기 어렵습니다. 8,192 Context에서 출력 2,048과 여유 64를 확보하고, 실토크나이저로 6,080 입력 예산을 검증했습니다. 결과 행의 원래 순서를 유지하고, 실행 SQL과 포함된 근거에서 시스템 출처를 구성하는 방식을 채택했습니다. 시각화는 같은 근거를 사용해 모델이 차트의 값과 형식을 생성하는 경로에서 발생할 수 있는 불일치를 줄입니다. [맥락과 검증](src/agent/context_budget.py) · [시각화 계약](docs/VISUALIZATION_API_CONTRACT.md)
- **연결 중단 후 경합.** 클라이언트 연결이 먼저 끊겨도 작업 스레드가 Graph를 실행할 수 있습니다. TCP 연결을 닫은 뒤 두 번째 요청의 Busy 응답과 완료 후 세 번째 요청의 성공을 검증했습니다. 락의 수명은 HTTP 연결과 분리하고 AgentService 실행 전체를 감싸도록 유지했습니다. [API 보완과 회귀](reports/evaluation/GameOps_Copilot_API_Remediation_and_Regression_Report.ko.md)

## Quick Start

Phase 9에서 Apple Silicon macOS, Python **3.12.3**, Node.js **22.23.2**·npm **12.0.2**, PostgreSQL **16.14** Docker, 네이티브 **Ollama 0.40.21 MLX**, **PyTorch MPS** RAG를 검증했습니다.

1. Python 가상환경에 `requirements.txt`와 `constraints-py312-macos-arm64.txt`로 설치합니다. Frontend에서 `npm ci`와 `npm run build`를 실행합니다.
2. 루트 `.env.example`을 비공개 `.env`로 복사하고 관리자와 두 Reader의 설정을 입력합니다.
3. 전용 Compose PostgreSQL에서 Schema·Seed를 초기화하고 새 합성 데이터를 생성한 뒤 SQL·RAG Reader를 설정합니다.
4. 모델 캐시를 확보하고 `.venv/bin/python -m scripts.local_services preflight`와 `.venv/bin/python -m scripts.local_services start --frontend preview`를 실행합니다.
5. Chrome에서 `http://127.0.0.1:4173`을 엽니다. `Ctrl-C` 또는 실행기의 `stop`으로 앱을 종료합니다. DB 종료 명령은 Quick Start에 있습니다.

신규 시연은 합성 데이터 생성 절차를 사용합니다. 과거 평가 점수의 재현에는 별도 보관된 Snapshot과 실행 아티팩트가 필요합니다. 빈 모델 캐시에서 동일한 Ollama digest를 새로 받는 경로는 미검증입니다. [전체 로컬 실행 절차](docs/QUICK_START.md)

## 프로젝트 구조

| 위치 | 역할 |
| --- | --- |
| `src/api/`, `src/services/agent_service.py` | FastAPI 진입점, 수명주기, 요청별 Graph 실행 |
| `src/agent/`, `src/sql_tool/`, `src/rag/` | Router, Text-to-SQL, SQL/RAG Reader, 근거 처리·검증과 답변 |
| `src/generators/`, `src/services/`, `src/repositories/`, `db/` | 합성 행동 규칙과 저장, 스키마·시드·권한 |
| `src/visualization/`, `frontend/` | 차트 선택과 JSON 계약, React 워크스페이스 및 브라우저 테스트 |
| `scripts/`, `try_*.py` | 로컬 실행·종료 및 Reader·합성 데이터 도구, 평가 실행기 |
| `tests/`, `data/evaluation/` | 계약·회귀 테스트, 공개 합성 질문·기대값 |
| `docs/`, `reports/evaluation/` | 실행 및 기술 문서, 역사적 평가 보고서 공개판 |

## 한계와 로드맵

- 로컬 단일 Worker에서 한 번에 한 Agent 실행을 지원합니다. 질문은 서로 독립적이며 사용자 인증과 공개 서비스 배포는 지원 범위 밖입니다.
- SQL은 단일 분석 View와 허용 AST를 사용합니다. JOIN, 임의 함수, 복합 표현에는 제약이 있습니다. 코퍼스는 운영 문서 6개이고 평가셋도 소규모입니다. 최종 Strict 15/30과 Both 분해 조건 보존 6/10은 복합 질문 처리와 근거 전달 개선 여지를 보여 줍니다.
- Apple Silicon과 특정 모델 버전·digest에 맞춘 구현입니다. 실제 모바일 기기, Safari·Firefox 등 다른 브라우저, 대규모 생성·검색 환경은 미검증입니다. 역사적 평가에는 별도 저장된 원자료와 해당 구현 시점이 필요합니다.
- 향후 과제는 Self-Correcting Agent, 실행 단계 실시간 표시, Text-to-SQL·Answer 의미 정확도 개선, 대규모 데이터 및 검색 코퍼스 확장, 비동기 실행과 배포 구조입니다.

## 개발 기여와 라이선스

개발자의 기여는 게임 운영 문제 정의, 도메인 규칙·DB 설계, 테스트와 평가 기준의 결정, 결과 검토와 기술 선택을 중심으로 설명합니다. Codex는 구현 보조, 자동화 테스트, 회귀 확인과 공개 전 감사에 사용했습니다. Frontend와 Visualization은 구현·검증 과정의 산출물이며 모듈별 코드 작성자의 범위는 별도 기록이 확인된 경우에만 특정합니다.

프로젝트 자체 코드와 자료에 별도의 재사용 라이선스를 부여하지 않았습니다. 외부 라이브러리와 모델에는 각 배포물의 라이선스가 적용됩니다. [외부 의존성과 자산](docs/THIRD_PARTY.md)
