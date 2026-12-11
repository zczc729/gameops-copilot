# GameOps Copilot 로컬 Quick Start

PostgreSQL 16.14만 Docker에서 실행합니다. macOS에서는 Ollama MLX, Python 가상환경의 FastAPI와 PyTorch MPS 기반 RAG, Node.js의 Vite를 네이티브로 실행합니다. FastAPI는 Uvicorn h11 Worker 1개를 사용합니다. 기본 주소는 모두 루프백입니다.

## 1. 도구 및 설치

검증 장비는 macOS 27.3 arm64, Apple Silicon 통합 메모리 16 GiB입니다. Python **3.12.3 arm64**, Node.js **22.23.2**, npm **12.0.2**, Docker 엔진 **29.6.2**·Compose **5.3.1**, Ollama **0.40.21**을 사용했습니다. Docker Desktop의 엔진을 먼저 시작합니다. Python 설치 프로필은 3.12 arm64 기준이며 Torch wheel은 macOS 14 이상용입니다. Frontend의 Node 엔진 범위는 `^22.13.0 || >=24.0.0`입니다. 다른 macOS 버전과 하드웨어 구성, Linux·Windows·Intel Mac은 미검증입니다. Linux·Windows에서 PostgreSQL과 Node 명령을 적용할 수 있어도 현재 모델 경로의 MLX·MPS 요구사항은 별도 이식이 필요합니다.

프로젝트 루트에서 새 가상환경을 생성합니다.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt -c constraints-py312-macos-arm64.txt
.venv/bin/python -m pip check
(cd frontend && npm ci && npm run build)
```

테스트를 실행할 환경에는 같은 Constraint와 함께 `-r requirements-dev.txt`를 설치합니다. `kiwipiepy_model==0.24.0`은 소스 배포본에서 wheel을 빌드하므로 전체 설치에 `--only-binary=:all:`을 사용하면 이 패키지를 받을 수 없습니다.

## 2. 모델 준비

| 용도 | 모델과 로컬 파일 |
|---|---|
| Router·SQL·Answer | `gemma4:e4b`, MLX Runner, Context **8192**. 모델 digest `eb2177adf7646d15faead94fdad6d3e170dc8015653418a3b7d5d52a6380be5b`. |
| 임베딩 | `BAAI/bge-m3`, MPS, 캐시 리비전 `5617a9f61b028005a4858fdac845db406aefb181`. |
| 리랭킹 | `Qwen/Qwen3-Reranker-0.6B`, MPS, 캐시 리비전 `e61197ed45024b0ed8a2d74b80b4d909f1255473`. |

이미 검증된 모델 캐시가 있으면 재사용합니다. Ollama의 기본 모델 디렉터리는 `~/.ollama/models`입니다. 다른 경로는 서버와 Python을 실행하는 셸에 동일한 `OLLAMA_MODELS`를 지정합니다. 로컬 태그 manifest, 원본 모델 manifest, config와 `tokenizer.json` blob이 필요합니다. Answer는 실제 파일의 digest를 검증하며, 검증된 토크나이저 digest는 `sha256:cc8d3a0ce36466ccc1278bf987df5f71db1719b9ca6b4118264f45cb627bfe0f`이고 vocabulary는 262,144입니다.

모델이 없는 머신에서만 여유 공간을 확인한 뒤 아래 명령을 실행합니다. 설치 시 내려받는 Hugging Face 가중치, Ollama blob 및 이전 모델을 함께 보관하면 디스크 사용량이 늘어납니다. Ollama 0.40.19·0.40.21은 런타임 코드의 허용 버전이며 Phase 8C와 Phase 9의 실측 기준은 0.40.21입니다. 태그를 새로 가져온 뒤 digest가 다르면 위 버전의 승인된 로컬 모델 캐시를 확보하고 재검증합니다.

```sh
# 터미널 A
OLLAMA_HOST=127.0.0.1:11435 OLLAMA_CONTEXT_LENGTH=8192 OLLAMA_NO_CLOUD=1 ollama serve

# 터미널 B
OLLAMA_HOST=127.0.0.1:11435 ollama list
# gemma4:e4b가 없고 캐시 공간을 확인한 경우에만 실행
OLLAMA_HOST=127.0.0.1:11435 ollama pull gemma4:e4b
.venv/bin/python -c 'from src.agent.context_budget import load_answer_tokenizer; print(load_answer_tokenizer().model_digest)'
```

Hugging Face 캐시에 두 모델이 없는 경우 아래 명령으로 **새 캐시**에 알려진 리비전을 받습니다. 현재 RAG 로더의 모델 ID 조회는 기본 `main` 참조를 사용하므로, 이 전용 캐시의 `main`을 다운로드한 커밋으로 지정합니다. 기존 공유 캐시에 이 명령을 실행하지 않습니다. 다른 실행 터미널에서도 같은 `HF_HOME`을 export합니다. 캐시가 준비되면 실행기는 `HF_HUB_OFFLINE=1`을 사용합니다.

```sh
export HF_HOME="$PWD/.gameops-local/huggingface"
.venv/bin/python - <<'PY'
from pathlib import Path
from huggingface_hub import snapshot_download

for model, revision in {
    "BAAI/bge-m3": "5617a9f61b028005a4858fdac845db406aefb181",
    "Qwen/Qwen3-Reranker-0.6B": "e61197ed45024b0ed8a2d74b80b4d909f1255473",
}.items():
    snapshot = Path(snapshot_download(model, revision=revision))
    refs = snapshot.parent.parent / "refs"
    refs.mkdir(exist_ok=True)
    (refs / "main").write_text(revision)
PY
```

## 3. 신규 로컬 PostgreSQL과 합성 데이터

빈 환경에서 `.env.example`을 참고하여 프로젝트 루트에 비공개 `.env`를 만듭니다. 기존 환경에서는 기존 파일과 연결 설정을 보존하고 새 프로젝트 복사본에서 작업합니다. 아래 예는 새 빈 볼륨을 사용하는 Compose 프로젝트 `gameops-local`과 포트 **55432**를 사용합니다. 이미 사용 중이라면 5432·5433 이외의 빈 포트와 새 프로젝트명을 지정하고 아래 명령에도 같은 값을 적용합니다.

```sh
# .env가 아직 없을 때만 실행하고 편집기로 값을 입력합니다.
(umask 077; cp -n .env.example .env)
chmod 600 .env
```

- `POSTGRES_DB=gameops`, `POSTGRES_USER=gameops_admin`, `POSTGRES_HOST=127.0.0.1`, `POSTGRES_PORT=55432`로 설정하고 비공개 관리자 비밀번호를 입력합니다.
- `SQL_READER_PORT`와 `RAG_READER_PORT`도 `55432`로 지정합니다. 각 Reader의 고정 호스트·DB·계정 예시를 유지하고, 다음 절에서 준비한 별도 비밀번호를 입력합니다.
- 대화형 CLI는 비밀번호를 숨겨 입력받습니다. `.env`는 셸 스크립트로 불러오지 않습니다. 프로세스에 이미 설정된 값이 우선하므로 다른 프로젝트의 `POSTGRES_*`, `SQL_READER_*`, `RAG_READER_*`를 export한 셸은 피합니다. Reader 프로비저닝 명령은 `PGPASSFILE`을 제외한 `PG*` 환경변수에 영향을 받지 않도록 해당 변수가 있을 경우 거부합니다.
- API는 `GAMEOPS_OLLAMA_SERVER_URL` origin을 쓰며 SDK용 `/v1`은 앱이 붙입니다. `GAMEOPS_OLLAMA_BASE_URL`의 `/v1` 포함 주소는 기존 평가 도구의 별도 설정입니다. Timeout 기본 120초, retries 0, 동시 실행 1입니다. Vite의 `GAMEOPS_API_TARGET`은 Vite 전용입니다.

```sh
PG_PORT=55432
docker compose -p gameops-local config -q
docker compose -p gameops-local up -d --wait --wait-timeout 75 postgres
PG_CONTAINER=$(docker compose -p gameops-local ps -q postgres)
docker exec "$PG_CONTAINER" psql -X -U gameops_admin -d gameops \
  -c 'SELECT system_identifier FROM pg_control_system()' \
  -c 'SELECT (SELECT count(*) FROM ops.users) AS users, (SELECT count(*) FROM ops.stages) AS stages, (SELECT count(*) FROM simulation.incident_rules) AS incidents'
```

빈 볼륨의 첫 기동에서 Compose가 `db/schema.sql` → `db/seed_master_data.sql` → `db/seed_scenarios.sql`을 적용합니다. 사용자 0명·스테이지 10개·사건 3개와 출력된 클러스터 ID를 확인합니다. Compose의 Healthy는 TCP 응답만 검사하므로 위 SQL로 Schema와 두 시드를 함께 대조합니다. 초기화 SQL이 실패했으면 명령이 끝난 뒤 전용 로그를 확인합니다. 이미 쓰인 볼륨에서는 최초 초기화 SQL이 다시 실행되지 않습니다. 원인을 해결한 후 새 프로젝트·새 포트·새 볼륨에서 시작하고 기존 볼륨은 보존합니다.

```sh
# 위 SQL에서 읽은 이 신규 클러스터의 숫자 ID를 입력합니다.
read -r PG_CLUSTER_ID
.venv/bin/python -B -m scripts.seed_demo_database \
  --compose-project gameops-local --port "$PG_PORT" --expected-system-identifier "$PG_CLUSTER_ID"
```

공개용 시드 실행기는 지정한 Compose 서비스와 루프백 포트, 신규 클러스터 ID, 데이터 공란과 필수 시드를 검증합니다. 역사적 Phase 9 생성기와 같은 생성 로직은 Bootstrap seed 42와 Batch seed 42를 사용해 사용자 100명과 2026-09-25~10-01 KST의 7일 관측 데이터를 생성하면서 저장합니다. 역할과 데이터 입력은 고정돼 있고, 이미 사용자 데이터가 있으면 생성 도구가 중단합니다. 중간 실패의 기존 커밋은 보존되므로 같은 DB에 다시 실행하기 전에 상태를 확인합니다. 초기 사용자·과거 이력만 필요한 경우, 빈 합성 DB에서 전체 Batch 명령 대신 `.venv/bin/python -m src.services.data_generation_service --seed 42`를 사용할 수 있습니다. 생성 직후의 무결성은 작업 요약과 아래 읽기 전용 SQL로 확인합니다. `src.validate_users`의 가입 기간별 초기 상태 검사는 Batch 후 갱신된 레벨·스테이지·전투력에 적용할 수 없습니다. Phase 9의 신규 생성본은 집계가 같았고 공식 보관본과 테이블 지문 2개가 달랐습니다.

```sh
docker exec "$PG_CONTAINER" psql -X -v ON_ERROR_STOP=1 -U gameops_admin -d gameops -c "
BEGIN READ ONLY;
SELECT (SELECT count(*) FROM pg_constraint
        WHERE connamespace IN ('ops'::regnamespace, 'simulation'::regnamespace, 'evaluation'::regnamespace)
          AND NOT convalidated) AS unvalidated_constraints,
       (SELECT count(*) FROM ops.sessions s
        WHERE NOT EXISTS (SELECT FROM ops.users u WHERE u.user_id = s.user_id)) AS orphan_sessions,
       (SELECT count(*) FROM ops.users u
        WHERE NOT EXISTS (SELECT FROM simulation.user_profiles p WHERE p.user_id = u.user_id)) AS users_without_profile;
COMMIT;"
```

세 오류 집계가 모두 0인지 확인합니다.

### SQL·RAG Reader 설치

아래 순서대로 **새 DB에만** 적용합니다. `PG_CONTAINER`, `PG_PORT`, `PG_CLUSTER_ID`는 같은 Compose 프로젝트에서 확인한 값입니다. 관리자, SQL Reader, RAG Reader 비밀번호는 서로 다른 값으로 설정합니다. 검사 단계에서 잘못된 대상, 기존 LOGIN 또는 예상 외 pending을 발견하면 적용 전에 원인을 확인합니다.

```sh
set -- --host 127.0.0.1 --port "$PG_PORT" --database gameops --admin gameops_admin

.venv/bin/python -B -m scripts.provision_sql_reader "$@"
.venv/bin/python -B -m scripts.provision_sql_reader "$@" \
  --expected-system-identifier "$PG_CLUSTER_ID" --apply
.venv/bin/python -B -m scripts.configure_reader_auth "$@" \
  --expected-system-identifier "$PG_CLUSTER_ID" --container "$PG_CONTAINER" --apply-hba

docker cp db/auth/prepare_reader_password.psql "$PG_CONTAINER":/tmp/prepare_reader_password.psql
docker exec -it -e PGREQUIREAUTH=scram-sha-256 "$PG_CONTAINER" \
  psql -X -W -h /var/run/postgresql -U gameops_admin -d gameops \
  -v expected_cluster="$PG_CLUSTER_ID" -f /tmp/prepare_reader_password.psql

.venv/bin/python -B -m scripts.configure_reader_auth "$@" \
  --expected-system-identifier "$PG_CLUSTER_ID" --activate-login

.venv/bin/python -B -m scripts.provision_rag_reader "$@"
.venv/bin/python -B -m scripts.provision_rag_reader "$@" \
  --expected-system-identifier "$PG_CLUSTER_ID" --apply
.venv/bin/python -B -m scripts.configure_rag_reader_auth "$@" \
  --expected-system-identifier "$PG_CLUSTER_ID" --container "$PG_CONTAINER" --apply-hba
.venv/bin/python -B -m scripts.configure_rag_reader_auth "$@" \
  --expected-system-identifier "$PG_CLUSTER_ID" --prepare-password
.venv/bin/python -B -m scripts.configure_rag_reader_auth "$@" \
  --expected-system-identifier "$PG_CLUSTER_ID" --activate-login
```

인증 실행기는 신규 SCRAM 접속, 허용 View, 읽기 전용 기본값 및 인증 거부를 확인합니다. SQL Reader는 분석 View 6개, RAG Reader는 지식 View 1개를 읽습니다. `.env`의 각 비밀번호를 편집기에 입력한 다음 Preflight에서 앱 연결과 Asia/Seoul·읽기 전용 세션을 확인합니다. HBA 수정 시 출력한 백업 식별자는 복구에 사용됩니다. [SQL 역할](READER_PROVISIONING_6-1G-R1.md) · [SQL 인증·복구](READER_AUTH_6-1G-R2.md) · [RAG 역할](RAG_READER_PROVISIONING_6-2A-4A.md) · [RAG 인증·복구](RAG_READER_AUTH_6-2A-4E.md)

### 역사적 평가 데이터

로컬 시연에는 위 절차에서 만든 합성 DB를 사용합니다. 공식 Snapshot과 평가 결과 원자료는 별도 보관했습니다. Phase 9의 신규 합성본은 공식 Snapshot과 테이블 지문 22/24, 뷰 7/7, 시퀀스 19/19가 일치했습니다. 공식 Snapshot을 별도 클러스터에 복원한 역사적 검증에서는 테이블 24/24, 뷰 7/7, 시퀀스 19/19와 TOC 283개에 대한 일치가 확인됐습니다. [기존 재현 검증](../reports/evaluation/GameOps_Copilot_Environment_Integration_and_Reproducibility_Report.ko.md) · [역사적 테스트 요구 자료](TESTING.md)

## 4. 전체 서비스 실행과 종료

PostgreSQL과 Reader가 준비된 상태에서 루트에서 실행합니다. 독립된 Ollama 터미널을 아직 사용 중이면 같은 주소의 검증된 서버를 재사용합니다.

```sh
.venv/bin/python -m scripts.local_services preflight
.venv/bin/python -m scripts.local_services start --frontend preview
```

위 명령은 포그라운드 실행입니다. 개발 모드는 `start --frontend dev`이며 실행기 기본 모드입니다. 두 모드 모두 기본 Frontend **127.0.0.1:4173**, API **127.0.0.1:8000**을 사용합니다. 충돌 시 `--api-port`와 `--frontend-port`로 개별 지정합니다. Vite Preview는 빌드 확인과 로컬 시연용입니다. API가 종료 코드로 실패하거나 제한 시간 안에 Startup·Readiness가 완료되지 않으면 전용 로그와 함께 중단합니다.

```sh
curl -fsS http://127.0.0.1:8000/health
curl -fsS http://127.0.0.1:8000/ready
curl -fsS http://127.0.0.1:4173/ready
curl -fsS http://127.0.0.1:4173/openapi.json
.venv/bin/python -m scripts.local_services status
.venv/bin/python -m scripts.local_services stop
```

`Ctrl-C`로도 종료할 수 있습니다. 실행기는 직접 시작한 Vite·Uvicorn·Ollama에만 종료 신호를 보냅니다. 종료 상태와 로그는 프로젝트의 비공개 `.gameops-local/`에 남습니다. 사용자가 직접 시작한 Ollama는 해당 터미널에서 종료합니다. 이번 시연을 위해 시작한 DB만 내리려면 `docker compose -p gameops-local stop postgres`를 사용합니다. 다음 실행 시 동일 볼륨을 사용합니다.

## 5. 테스트와 오류 확인

```sh
(cd frontend && npm run typecheck && npm run lint && npm test && npm run build)
(cd frontend && PLAYWRIGHT_CHROME=1 npm run test:e2e)
```

Chrome 설치와 공개본 Backend 제품 계약, DB 통합·보관 자료 기반 시험의 조건은 각 테스트 문서에 있습니다. [Frontend](../frontend/README.md) · [공개본 테스트 계약](TESTING.md)

| 문제 | 확인 |
|---|---|
| Compose가 설정을 거부함 | `.env`의 DB·관리자·비밀번호 누락과 Docker 엔진 상태를 확인합니다. `config -q`를 쓰면 해석된 비밀번호를 출력하지 않습니다. |
| Healthy인데 Reader 실패 | 신규 볼륨의 schema·seed, SQL/RAG 설치 단계, 동일 호스트·포트, 각 Reader 비밀번호를 확인합니다. |
| Ollama·MPS·토크나이저 검사 실패 | 네이티브 arm64 Python, Mac GPU 접근, `OLLAMA_MODELS` 및 HF 캐시, Ollama 버전·digest·8192 Context를 확인합니다. |
| Vite 화면에서 API 준비 실패 | FastAPI `/health`와 `/ready`, Vite `GAMEOPS_API_TARGET` 및 실행 로그를 확인합니다. 사용자 지정 포트는 실행기가 프록시에 전달합니다. |
| 주소 사용 중 | 포트 소유자를 확인하고 다른 포트를 지정합니다. Vite의 `--strictPort`는 자동 포트 변경을 막습니다. |

지원 범위는 단일 Mac의 로컬 MVP입니다.  [Phase 9 검증 보고서](../reports/evaluation/GameOps_Copilot_Environment_Integration_and_Reproducibility_Report.ko.md)
