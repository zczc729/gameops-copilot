# GameOps Copilot Phase 9 실행 환경 통합 및 재현성 검증

> 역사적 검증 보고서의 공개판입니다. 보관 원자료와 실행 당시 환경은 기술 문서 인덱스에서 확인할 수 있습니다. [기술 문서와 보관 범위](../../docs/README.md#보관-자료)

2026-12-08 · Asia/Seoul · Apple Silicon macOS

## 1. 요약

Phase 8A–8D를 로컬 MVP 범위에서 완료 처리했다. Phase 8C 보관 실행 `20261208_124428_9b1a71770b3c`에서 Graph 정상 완료와 의미·출처 대조가 각각 5/5였고, KPI·Bar·Line·Table 실제 생성과 생성 모델 호출 14회를 확인했다. 시각화의 추가 LLM·SQL·RAG 실행은 각각 0회였다. Phase 8D는 결함 3건을 수정했고 Vitest 29/29, Chrome Playwright 19/19를 통과했다. 현재 상태 (별도 보관) · 8C 실행 집계 (별도 보관) · [8D 보고서](GameOps_Copilot_Frontend_Remediation_and_Regression_Report.ko.md)

Phase 9에서 새 Python 가상환경, Frontend 잠금 파일 설치, 격리 DB 초기화와 합성 데이터, 공식 Snapshot 복원, SQL·RAG Reader, Startup·Readiness·종료를 실제로 검증했다. 신규 환경의 Backend 전체 회귀는 7,757/7,767 통과이며 기존 비통과 항목만 재현됐다. 실제 Gemma 로드 1회, 생성 호출 0회다. [Quick Start](../../docs/QUICK_START.md)

## 2. 기존 실행 환경

기존 `gameops/bin/python`은 Python 3.12.3 arm64였고 `pip check`를 통과했다. 검증 환경은 macOS 27.3 arm64, Apple Silicon 통합 메모리 16 GiB, Node.js 22.23.2, npm 12.0.2, Docker 엔진 29.6.2, Compose 5.3.1, Ollama 0.40.21이다. 개발 DB와 공식 평가 DB는 독립 Compose 프로젝트에서 루프백 5432와 5433을 사용한다. 프로젝트 폴더에서 Git 메타데이터가 발견되지 않아 사전 파일 목록과 SHA-256을 비교 기준으로 사용했다.

## 3. 최종 실행 아키텍처

| 구성 | 런타임과 연결 |
|---|---|
| PostgreSQL | Docker `postgres:16.14`. 루프백 전용. 새 프로젝트 예시 포트 55432 |
| 생성 모델 | 네이티브 Ollama 0.40.21과 MLX, `127.0.0.1:11435`, `gemma4:e4b`, Context 8192 |
| RAG | PyTorch MPS의 `BAAI/bge-m3` 임베딩 및 `Qwen/Qwen3-Reranker-0.6B` |
| FastAPI | Python 가상환경, Uvicorn h11 단일 Worker, `127.0.0.1:8000` |
| Frontend | Node.js와 Vite dev·preview, 실행기 기본 `127.0.0.1:4173`. 같은 출처 API 프록시 |

실제 `/api/ps`에서 Gemma Runner `mlx`, Context 8192, digest `eb2177adf7646d15faead94fdad6d3e170dc8015653418a3b7d5d52a6380be5b`를 확인했다. 로컬 Tokenizer digest는 `sha256:cc8d3a0ce36466ccc1278bf987df5f71db1719b9ca6b4118264f45cb627bfe0f`, vocabulary는 262,144였다. HF 캐시 리비전은 각각 `5617a9f61b028005a4858fdac845db406aefb181`, `e61197ed45024b0ed8a2d74b80b4d909f1255473`이었다. 기존 모델 캐시를 사용했다. [모델 준비](../../docs/QUICK_START.md#2-모델-준비) · [Context 계약](../../src/agent/context_budget.py)

## 4. Python 및 Frontend 의존성

Python 실행 파일에 기존 환경의 NumPy·Kiwi·rank-bm25·Starlette·typing-extensions 직접 의존성 및 h11 실행·HF 캐시 확인에 필요한 h11과 huggingface-hub를 등록했다. PyTorch, Transformers, Sentence Transformers 등 기존 버전을 사용한다. Constraint는 런타임·테스트 요구사항의 전이 의존성을 설치 메타데이터와 플랫폼 마커로 확인해 정리했다. Python 3.12 macOS arm64 프로필이며 파일 해시나 다른 플랫폼의 Lock을 제공하지 않는다. 테스트용 pytest·jsonschema는 `requirements-dev.txt`에 있다. [실행 의존성](../../requirements.txt) · [테스트 의존성](../../requirements-dev.txt) · [macOS 제약](../../constraints-py312-macos-arm64.txt)

Node.js 22.23.2·npm 12.0.2에서 기존 `package.json`·`package-lock.json`을 사용했다. 임시 복사본에서 npm ci로 401개를 설치했고 Vite 8.4.1·Vitest 4.1.12를 실행했다. npm은 선택적 `fsevents` 설치 스크립트 차단을 경고했으며 빌드·테스트는 통과했다. [Frontend 패키지](../../frontend/package.json)

## 5. PostgreSQL 초기화 및 Reader

빈 볼륨의 SQL은 schema → master seed → scenario seed 순서다. 초기 조회에서 사용자 0, 스테이지 10, 사건 3개를 확인했다. 기존 생성기는 Bootstrap seed 42와 Batch seed 42로 2026-09-25–10-01 KST 데이터 100명을 생성하면서 저장했다. SQL R1→R2와 RAG 4A→4E로 대상 클러스터 지문을 확인하고 SCRAM 인증과 허용 View를 검증했다. 별도 Reader 세션에서 기본·현재 읽기 전용, KST, 상대 역할 View·원본·내부 스키마 조회 및 쓰기 거부를 확인했다. [Compose](../../compose.yaml) · 데이터 생성기 (별도 보관) · [Reader 설치](../../docs/QUICK_START.md#sqlrag-reader-설치)

| 새 합성 DB | 실측 |
|---|---:|
| 사용자 / 프로필 | 100 / 100 |
| 세션 전체 / 관측 기간 | 2,102 / 838 |
| 전투 전체 / 관측 기간 | 3,089 / 1,839 |
| 결제 전체 / 과거 / 관측 기간 | 30 / 11 / 19 |
| 환불 / Crash / CS | 2 / 23 / 14 |
| 미검증 제약 / 고아 세션 / 프로필 없는 사용자 | 0 / 0 / 0 |
| SQL Reader 세션 / RAG Reader 문서 | 2,102 / 6 |

새 합성본의 집계 12종은 17G와 일치했다. 공식 Snapshot과 지문이 일치한 범위는 테이블 22/24, 뷰 7/7, 시퀀스 19/19다. 정확한 복원은 보관 dump를 사용한다. 별도 빈 tmpfs 컨테이너에 dump를 복원해 SHA-256, TOC 283개, 테이블 24/24·뷰 7/7·시퀀스 19/19를 확인했다. 복원본 ACL/HBA 검증은 11월 27일 기록에 있으며 Phase 9의 인증 재현은 신규 합성 DB에서 실행했다. Manifest (별도 보관) · 기존 복원 이력 (별도 보관)

## 6. 환경변수 관리

루트 `.env.example`에 관리자·DB 초기화, SQL·RAG Reader 각 5개 설정, API, 평가, 모델 및 Vite 프록시 설정을 추가했다. 비밀번호 기본값은 비워 뒀다. `GAMEOPS_OLLAMA_SERVER_URL`은 API의 origin이고 앱이 SDK용 `/v1`을 붙인다. `GAMEOPS_OLLAMA_BASE_URL`은 기존 평가 도구의 `/v1` 포함 주소다. API timeout 120초, retries 0, 동시 실행 1을 유지했다. Vite에는 선택한 API 포트를 `GAMEOPS_API_TARGET`으로 전달한다. [루트 예제](../../.env.example) · [Vite 예제](../../frontend/.env.example)

## 7. 실행과 종료

`scripts.local_services`는 `preflight`, `start`, `status`, `stop`을 제공한다. 전용 PostgreSQL과 Reader가 준비되면 가상환경·Node/npm·Docker·포트·API 설정·두 Reader 연결·모델 캐시 및 MPS를 확인한다. 별도 Ollama를 시작하거나 이미 실행 중인 로컬 Ollama를 확인해 사용한다. 그 뒤 FastAPI Startup, API `/ready`, Vite `/ready` 프록시 확인을 순차 실행한다. 각 대기에는 한도가 있고 프로세스가 먼저 종료되면 서비스와 종료 코드·로그 위치를 알려준다.

`stop`은 현재 포그라운드 실행기에 종료를 요청한다. 실행기가 보유한 자식 프로세스 핸들로 Vite→API→Ollama 순서로 종료하며, 데이터베이스는 명시적 Compose 프로젝트 명령으로 관리한다. 실측에서 Uvicorn Shutdown 완료와 포트 반환을 확인했다. 종료 로그의 Python semaphore 추적 경고 1건은 이번 검증의 관측 한계로 남겼다. [로컬 실행기](../../scripts/local_services.py) · [실행·종료 안내](../../docs/QUICK_START.md#4-전체-서비스-실행과-종료)

## 8. 신규 환경 설치 절차

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt -c constraints-py312-macos-arm64.txt
.venv/bin/python -m pip check
(cd frontend && npm ci && npm run build)
docker compose -p gameops-local up -d --wait --wait-timeout 75 postgres
```

빈 대상의 식별자를 확인한 뒤 `.venv/bin/python -m scripts.build_evaluation_data --port "$PG_PORT" --expected-system-identifier "$PG_CLUSTER_ID"`를 실행한다. Reader를 준비하고 `.venv/bin/python -m scripts.local_services start --frontend preview`로 시연한다. 종료에는 실행기의 `stop`과 새 프로젝트를 명시한 `docker compose -p gameops-local stop postgres`를 사용한다. [전체 Quick Start](../../docs/QUICK_START.md)

## 9. 실제 검증 환경

기존 가상환경을 비교에 사용했고 별도 가상환경 두 개에 실행용과 테스트 포함 요구사항을 각각 설치했다. Frontend는 별도 복사본에 잠금 파일로 설치했다. 새 Compose DB는 55489·55490으로 분리했다. 검증용 서비스는 51435·58089·54173에서 실행했다. 전체 Backend 회귀에서는 IPv6 루프백 5432의 별도 tmpfs 관리 DB와 55491의 임시 Reader 픽스처를 사용했다. 접속한 서버 식별자가 테스트 컨테이너와 일치하는지 확인했다. Startup 장애에는 HTTP 오류를 반환하도록 구성한 시험용 Ollama 응답을 사용했다.

## 10. 검증 결과

| 항목 | 결과 |
|---|---|
| Python 실행용·테스트용 신규 venv | 통과 · 두 환경 설치·pip check, 실행 전용 핵심 import 및 Tokenizer 검증 |
| Backend API·시각화 / 전체 Regression | 317/317 통과. 전체 7,757/7,767 통과, 기존 실패 1·오류 8·Xfail 1, 신규 회귀 0. 239.04초 |
| Frontend npm ci·TypeScript·ESLint·Production Build | 통과 · 오류 0건, 빌드 성공 |
| Vitest·Playwright | 29/29, Chrome 19/19 통과 |
| Compose 설정 및 초기화 실패 | 빈 비밀번호 config 검사 거부. 실패 SQL 주입 시 컨테이너 종료 3, Compose 종료 1, 재시작 0 |
| 새 DB, 시드, 합성 데이터, 두 Reader, 무결성 | 통과 · 100명 × 7일, 실제 SCRAM, 허용 View와 접근·쓰기 거부, 무결성 조회 0건 |
| 공식 dump 복원 | 통과 · SHA-256, TOC 283개, 테이블·뷰·시퀀스 지문 일치 |
| Preflight·포트 충돌·중복 시작 | 통과 · 각 포트 충돌, 동시 start 및 잘못된 API 설정 거부 |
| 실제 Startup·Readiness와 프록시 | API 및 Preview의 Health·Ready·OpenAPI HTTP 200. Vite dev Ready HTTP 200 |
| Startup 실패 | 모델 로드 HTTP 500 주입 시 앱 종료 코드 3, 실행기 종료 코드 1, 단일 시도 후 Vite 미기동 |
| 서비스 종료 | 통과 · 시작한 리스너 반환, 기존 Ollama 및 PostgreSQL 리스너 유지 |
| 실제 모델 실행 | 빈 메시지 Gemma 로드 1회, BGE·Reranker 초기화 각 1회, 생성·Ask·Graph 0회. 실패 fixture 로드 시도 1회는 별도 |

Backend 전체 재실행의 기존 실패는 Answer V4 변조 테스트가 역사적 소스·Evidence Processing 해시 검사에서 먼저 멈춘 사례다. 같은 해시 검사로 준비 fixture 8건이 오류였고 Router V3 역사적 PoC 바이트 비교가 기존 Xfail이었다. 테스트 ID와 원인은 Phase 8A와 동일했다. [Phase 8A 회귀 결과](GameOps_Copilot_Visualization_Implementation_and_Test_Report.ko.md#19-전체-regression-결과)

## 11. 기존 기능 및 데이터 보존

작업 전 운영 코드·DB·실행 도구·평가 자료·문서·테스트·Frontend의 기존 파일 3,903개에서 SHA-256을 기록했다. 이 중 문서 2개를 갱신했고 나머지 3,901개의 지문은 일치했다. 루트 설정 파일의 변경은 예정된 환경 설정과 문서에 한정됐으며 기존 `.env` 지문은 동일했다. 운영 `src/`, DB schema·시드·권한, Agent 프롬프트, Frontend 소스와 잠금 파일 및 기존 평가 지문 기준을 보존했다.

개발 DB와 공식 평가 DB에 접속·적재·DDL을 실행하지 않았다. 작업 후 개발·평가 컨테이너와 두 기존 볼륨, 기존 Ollama 11434 리스너를 확인했다. Phase 9 격리 Compose 컨테이너는 중지 후 제거했고 해당 볼륨을 보존했다. 공식 dump SHA-256 `34d7178e596ce127bed5e2b35644e430ac88e45f9f3ce0f831272b9e32e99308`은 Manifest와 일치했다. 공식 dump Manifest (별도 보관)

## 12. 발견한 문제와 해결

- 초기 예제의 RAG Reader 및 실행 의존성 선언 누락을 보완했다. Kiwi 모델은 PyPI 소스 배포본이어서 최초 wheel 전용 설치가 실패했다. 표준 pip 설치로 해당 고정 버전의 wheel 빌드와 설치를 확인했다. 처음 시도한 오프라인 npm ci는 캐시 누락으로 실패했고 공개 레지스트리에서 설치를 완료했다.
- Compose의 Unix 소켓 healthcheck는 최초 초기화 중 임시 서버를 정상으로 볼 수 있었다. TCP healthcheck에 최종 리스너를 사용하고 자동 재시작을 끄면서 실패한 초기화가 종료 상태로 드러나게 했다.
- `src.validate_users`를 전체 Batch 후 실행하면 갱신된 레벨·전투력·진행 상태에 초기 범위를 적용해 73건을 보고한다. Quick Start는 생성 요약과 읽기 전용 무결성 조회를 사용한다.
- DB 없는 API 테스트에서 하위 fixture 및 AnyIO 플러그인을 보존하도록 `--confcutdir=tests -p anyio.pytest_plugin`을 검증했다.

## 13. 지원 환경 및 한계

Apple Silicon macOS의 로컬 단일 Worker 검증이다. Safari·Firefox·실물 모바일·OS IME 직접 입력과 실제 누락 날짜의 선분 분리는 `NOT_TESTED`다. 다른 OS·Mac 버전·메모리 구성 및 신규 모델 대용량 다운로드도 `NOT_TESTED`다. 실제 Ask 의미 검증은 기존 Phase 8C·8D 결과를 사용했다. Vite Preview의 사용 범위는 빌드 검증과 로컬 시연이다. [Frontend 검증 범위](GameOps_Copilot_Frontend_Remediation_and_Regression_Report.ko.md)

## 14. 수용 기준

| 기준 | 결과 |
|---|---|
| Phase 8 완료·로컬 MVP 범위 | 완료 기록 반영 |
| Python·Node 버전, 설치 절차·환경변수·Quick Start | 신규 설치와 명령 검증 통과 |
| PostgreSQL 초기화·합성 적재·Reader 권한·무결성 | 격리 검증 통과 |
| 공식 Snapshot 복원 | 데이터 지문 검증 통과 |
| 전체 기동, 프록시, 정상·실패 종료 | 검증 통과 |
| 기존 DB·사용자 프로세스·Credential·평가 증적 보존 | 확인 |
| 기존 Agent·Frontend 및 신규 회귀 | 운영 코드 지문 일치, 신규 회귀 0 |

## 15. Phase 9 완료 가능 여부

로컬 실행 환경 통합의 수용 기준을 충족했다. Phase 9 완료 및 Phase 10 진행이 가능하며, 최종 완료 판정은 결과 검토 후 확정한다. 포트폴리오용 README 전면 디자인과 프로젝트 소개 자료는 Phase 10 범위다.
