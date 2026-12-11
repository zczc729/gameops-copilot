# 6-2A-4E RAG Reader 인증·HBA

2026-11-12, Asia/Seoul. 소스 구현과 새 tmpfs PostgreSQL 16.14 격리 검증 범위다.
실제 적용은 사용자의 결과 검토 이후 별도 작업으로 수행한다.

## 기존 환경 정보와 작업 경계

사용자가 제공한 실측은 gameops / PostgreSQL 16.14에서 RAG 역할의 LOGIN=false,
INHERIT=false, 연결 제한 2, RAG View SELECT 허용, 운영 문서 6행 조회 성공이다.
원본 운영 문서·기존 분석 View 접근, SQL Reader의 RAG View 접근,
simulation/evaluation USAGE는 거부됐다. 이 정보의 출처는 사용자이며 이번 실행의 재검증 결과에 포함하지 않는다.

이번 실행의 DB 연결·역할/HBA 변경·테스트 데이터 준비는 실행기가 새로 만든
일회용 컨테이너에 한정했다. 실제 로컬 gameops에는 접속하지 않았다.
Compose·영속 볼륨·기존 데이터·SQL Validator/Executor·Python RAG Loader·17G 생성기와 평가 계약은
변경 대상에서 제외했다. Compose는 기존 schema/seed 초기화 구성을 유지한다.

## 변경 파일

| 파일 | 구현 |
|---|---|
| `scripts/configure_rag_reader_auth.py` | 기본 상태 검사, 별도 비밀번호 준비, HBA 적용/복구, 최종 LOGIN과 새 연결 검증 |
| `db/auth/pg_hba.conf.6-2A-4E.proposed` | 기존 SQL Reader/관리자 규칙을 보존한 14개 규칙 |
| `scripts/configure_reader_auth.py` | 10개/14개 정책 인식, 공통 HBA 설치·복구 재사용, 확장 정책 no-op 보존 |
| `scripts/provision_sql_reader.py` | 활성 RAG의 4A 전체 권한·View·세션 계약을 선행 검사 |
| `db/roles/01_create_sql_reader_role.sql` | 검토된 RAG LOGIN 역할과 기존 SQL Reader의 공존 허용 |
| `tests/rag/check_rag_reader_auth.py` | 신규 인증·권한·장애·재실행·로그 보호 격리 검증 |
| `tests/sql_tool/check_reader_auth.py` | 확장 정책의 명시적 검증과 SQL 정책 보존 회귀 |
| `tests/sql_tool/check_reader_provisioning.py` | R1 선행 검사에 맞춘 단위 테스트 호출 계약 |
| `docs/READER_AUTH_6-1G-R2.md` | 확장 정책 호환 안내 추가 |
| `docs/READER_PROVISIONING_6-1G-R1.md` | 활성 RAG 선행 검증 안내 추가 |
| `CURRENT_STATUS.md` | 이번 완료 범위와 사용자 실측 출처 반영 |
| 이 문서·`reports/rag_reader_auth_6_2a_4e/verification.log` | 적용 순서와 검증 결과 |

기존 SQL Reader용 `prepare_reader_password.psql`, RAG 최소 권한 SQL, Compose는 원문을 유지한다.
RAG 비밀번호는 새 실행기의 `--prepare-password`로 준비한다.

## 인증 구조

1. 기존 4A 프로비저닝으로 완성된 RAG NOLOGIN 역할에서 시작한다.
2. 기존 SQL Reader가 LOGIN·SCRAM 상태이고 실제 비밀번호 인증이 성공하는지 확인한다.
3. HBA를 백업하고 확장 정책을 설치한다. 파싱·전체 순서와 새 관리자/SQL Reader 접속을 확인한다.
4. `--prepare-password`로 신규 NOLOGIN·비밀번호 없음 역할에만 SCRAM 비밀번호를 설정한다.
5. `--activate-login`으로 관리자·SQL Reader·차단 경로를 확인한 뒤 LOGIN을 commit한다.
   새 RAG SCRAM 접속·View·세션 기본값·오답 비밀번호·다른 DB·물리 복제 거부를 확인한다.

비밀번호 입력은 숨김 프롬프트로 두 번 받는다. 터미널의 숨김 입력을 사용할 수 없으면 종료한다.
평문 비밀번호는 메모리에서 libpq `encrypt_password(..., 'scram-sha-256')`로 변환한다.
서버에는 SCRAM verifier만 전송한다. CLI 비밀번호 인자·소스 내 비밀·앱 .env 읽기는 없다.
출력에는 고정 오류 코드와 비밀 없는 상태만 포함한다.
[PostgreSQL libpq 비밀번호 변환](https://www.postgresql.org/docs/16/libpq-misc.html)

비밀번호 준비 트랜잭션에서 `password_encryption=scram-sha-256`을 명시한다.
Core SQL·duration·parameter·오류 문장 로깅을 억제하고 `log_min_messages=panic`을 적용한다.
트랜잭션이 이미 logging sample 대상으로 선택된 경우에도 verifier 문장의 LOG 출력을 억제한다.
설정은 LOCAL이므로 성공·rollback 이후 기존 세션 설정으로 복원된다.
`pgaudit.log` 설정이 존재하면 이 트랜잭션에서 `none`을 적용한다.
[PostgreSQL 16 로그 설정](https://www.postgresql.org/docs/16/runtime-config-logging.html)

LOGIN은 별도 단계다. 비밀번호 준비 성공 후에도 NOLOGIN을 유지한다.
기존 비밀번호 또는 LOGIN이 있는 역할에서 비밀번호 준비는 입력 전에 종료하며,
정상 재실행은 HBA·LOGIN·verifier를 보존한다.
관리자와 같은 비밀번호는 활성화 전에 새 관리자 인증 시도로 검출하여 중단한다.

## 기존 HBA 정책과의 호환

R2의 기존 10개 규칙은 순서와 의미를 유지한다. SQL Reader 4개 규칙 다음에 RAG 4개 규칙을 삽입한다.

| 최초 일치 대상 | Unix socket 규칙 번호 | TCP 규칙 번호 |
|---|---|---|
| SQL Reader / gameops | 1 SCRAM | 3 SCRAM |
| SQL Reader / 다른 DB | 2 reject | 4 reject |
| RAG Reader / gameops | 5 SCRAM | 7 SCRAM |
| RAG Reader / 다른 DB | 6 reject | 8 reject |
| 관리자 / 일반 DB | 9 SCRAM | 10 SCRAM |
| 물리 복제 / 모든 역할 | 11 reject | 12 reject |
| 기타 역할 | 13 reject | 14 reject |

HBA는 최초 일치 규칙으로 인증한다. `all` DB는 물리 복제를 포함하지 않아 별도 replication 규칙을 둔다.
TCP 주소 `all`은 기존 R2와 같은 주소 범위다. 네트워크 경계는 기존 loopback 공개 설정을 사용한다.
[PostgreSQL HBA 규칙](https://www.postgresql.org/docs/16/auth-pg-hba-conf.html)

RAG HBA 실행기는 검토된 R2 10개 정책과 확장 14개 정책만 수용한다.
다른 정책·include·인증 옵션·오류·순서 차이는 덮어쓰기 전에 거부한다.
변경은 기존 HBA의 SHA-256·클러스터 ID를 기록한 백업을 만든 뒤 수행한다.
설치 바이트·PostgreSQL 파서·reload 관측·새 연결 검증을 거친다.

R2 기본 검사는 10개와 14개 정책을 모두 정상 정책으로 인식한다.
R2 `--apply-hba`는 이미 14개 정책이면 파일·백업·reload를 변경하지 않는다.
R2 `--activate-login`도 확장 정책에서 SQL Reader 인증을 검증한다.
RAG LOGIN 이후 R1은 활성 RAG에 4A guard와 누락 정책 검사를 먼저 실행한다.
RAG 권한이나 View 계약이 달라졌으면 공유 ACL 변경 전에 중단한다.
기존 SQL Reader에 추가 권한을 부여하는 SQL은 추가하지 않았다.

## 실패·재실행·복구

- HBA 실패 시 변경 직전 백업을 복원하고 OS의 `pg_ctl reload`를 수행한다.
  새 관리자 연결까지 성공했는지 `hba_restored`, `admin_reconnected`로 보고한다.
  기존 SQL Reader/역할 인증정보는 변경하지 않는다.
- 비밀번호 준비는 단일 트랜잭션이다. 설정 후 사후 검사 실패와 제어 연결 상실에서
  비밀번호 없음·NOLOGIN으로 rollback하는지 시험한다.
- 신규 LOGIN commit 후 검증에 실패하면 NOLOGIN으로 보상한다. 준비된 SCRAM verifier는 유지한다.
  제어 세션이 끊기면 새 관리자 연결로 보상한다.
- 기존 LOGIN의 검증 실패는 기존 LOGIN과 verifier를 보존한다.
- 정상 재실행에서 관리자/SQL Reader/RAG의 verifier·LOGIN·카탈로그 xmin,
  HBA 바이트·reload 시각과 R1/4A no-op을 비교한다.
- 작업은 기존 R1/R2 advisory lock 61010701과 RAG 프로비저닝 lock 62010401을 함께 사용한다.
  수동 DDL·HBA 편집·별도 복구 작업은 같은 시간대에 수행하지 않는다.

백업 이름과 receipt 형식은 기존 R2 어댑터를 재사용한다.
`pg_hba.conf.r2.<무작위_ID>.backup`과 인접 JSON에 클러스터 ID·경로·SHA-256을 보관한다.
파일 교체 전에 출력되는 `hba_backup_ready` 기록을 보존한다.
SQL 연결이 모두 막혀도 `--restore-backup`은 Docker OS 경로로 복구할 수 있다.
이 수동 복구 경로는 SQL advisory lock을 얻을 수 없으므로 다른 변경 작업을 중지한 상태에서 사용한다.

## 격리 검증

검증 로그는 `reports/rag_reader_auth_6_2a_4e/verification.log`에 기록한다.
PGDATA tmpfs, 기존 mount 부재, 임의 loopback 포트와 5432 제외,
컨테이너/SQL 클러스터 ID 일치를 확인한 신규 PostgreSQL 16.14 컨테이너만 사용한다.
컨테이너는 테스트 종료 시 삭제한다. 테스트 비밀은 매 실행 메모리에서 생성한다.

```sh
PYTHONDONTWRITEBYTECODE=1 gameops/bin/python -B tests/rag/check_rag_reader_auth.py --docker
PYTHONDONTWRITEBYTECODE=1 gameops/bin/python -B tests/sql_tool/check_reader_auth.py --docker
PYTHONDONTWRITEBYTECODE=1 gameops/bin/python -B tests/sql_tool/check_reader_provisioning.py --docker
PYTHONDONTWRITEBYTECODE=1 gameops/bin/python -B tests/rag/check_rag_reader_provisioning.py --docker
```

최종 실행은 네 suite 모두 종료 코드 0, 실패·오류·skip 0으로 완료했다.

| 검증 | 결과 |
|---|---|
| RAG 인증 4E | 25 tests, OK, 44.775s |
| 기존 R2 | 21 tests, OK, 24.002s |
| 기존 R1 | 18 tests, OK, 2.612s |
| RAG 프로비저닝 4A | 29 tests, OK, 6.399s |

시험한 범위는 다음과 같다.

- 새 RAG SCRAM 인증과 운영 문서 View 전체 행·내용 일치, 오답 비밀번호 거부.
- postgres/template1/임의 신규 DB 차단, 관리자 임의 DB 유지, 물리 복제 접속 차단.
- 호스트 IPv4 전달, 컨테이너 IPv4/IPv6·Unix socket, 별도 Docker bridge 클라이언트.
- 원본 문서·두 분석 View·숨은 스키마 접근과 INSERT/UPDATE/DELETE/DDL/TEMP/SET ROLE 거부.
  기본 읽기 전용을 세션에서 확인하고, 별도 READ WRITE 트랜잭션에서도 ACL 거부를 확인한다.
- 새 세션 기본 읽기 전용·5s/2s/15s/search_path, 실제 statement/lock timeout 발생과 기본값 복원.
- HBA 구문·순서 오류, 관리자 제어 세션 상실, 기존 RAG 인증 실패 시 HBA 복원.
- 비밀번호 설정 후 실패/연결 상실 rollback, 입력 불일치, 기존 비밀 덮어쓰기 거부.
- 신규 LOGIN 오답 비밀번호·제어 연결 상실 NOLOGIN 보상과 재실행 성공.
- 상세 core 서버 로깅을 활성화한 상태에서 평문·verifier·비밀번호 ALTER 문장 출력 부재.
- 정상 재실행과 기존 R1/R2/4A 호출에서 인증정보·HBA 보존, 활성 RAG 권한 drift 거부.
- fixture의 업무 테이블 전체 행 수·내용 fingerprint 보존.

초기 전체 실행은 상세 트랜잭션 sampling 로그에서 격리 fixture의 verifier 노출을 검출했다.
`log_min_messages=panic`을 보완하고 동일 로그 조건을 재시험했다.
해당 일회용 컨테이너는 정리했으며 실제 계정 비밀을 사용하지 않았다.

## 검토 후 실제 적용 순서

다음은 사용자가 검토한 뒤 별도 수행할 절차다. 아래 변수에는 비밀을 넣지 않는다.
`AUTH_PORT`, `AUTH_CONTAINER`, `AUTH_CLUSTER_ID`는 적용 대상에서 확인한 값으로 지정한다.

```sh
AUTH_HOST=127.0.0.1
AUTH_PORT=<확인한_포트>
AUTH_CONTAINER=<확인한_컨테이너_ID>
```

1. RAG View·4A 역할·기존 SQL Reader의 R1/R2 준비 상태를 해당 실행기로 검사한다.
   사용자가 제공한 실측을 참고하되 실제 적용 시점의 대상·클러스터 ID를 다시 확인한다.
2. 아래 기본 검사로 현재 RAG 인증 상태와 클러스터 식별자를 확인한다.

```sh
gameops/bin/python -B scripts/configure_rag_reader_auth.py \
  --host "$AUTH_HOST" --port "$AUTH_PORT" --database gameops --admin gameops_admin
```

3. 확인한 식별자를 지정해 HBA를 적용한다. 기존 SQL Reader 비밀번호를 숨김 입력한다.
   RAG가 이미 LOGIN이면 기존 RAG 비밀번호도 확인한다. 출력된 백업 기록을 보관한다.

```sh
AUTH_CLUSTER_ID=<검사에서_확인한_system_identifier>
gameops/bin/python -B scripts/configure_rag_reader_auth.py \
  --host "$AUTH_HOST" --port "$AUTH_PORT" --database gameops --admin gameops_admin \
  --expected-system-identifier "$AUTH_CLUSTER_ID" --container "$AUTH_CONTAINER" --apply-hba
```

4. `login=false`, `password_present=false`인 신규 준비 역할에만 비밀번호 준비를 실행한다.
   관리자와 다른 비밀번호를 두 번 숨김 입력한다. 기존 SCRAM 비밀번호가 있으면 다음 단계로 진행한다.

```sh
gameops/bin/python -B scripts/configure_rag_reader_auth.py \
  --host "$AUTH_HOST" --port "$AUTH_PORT" --database gameops --admin gameops_admin \
  --expected-system-identifier "$AUTH_CLUSTER_ID" --prepare-password
```

5. SQL Reader와 RAG의 기존 비밀번호를 숨김 입력하여 최종 활성화한다.

```sh
gameops/bin/python -B scripts/configure_rag_reader_auth.py \
  --host "$AUTH_HOST" --port "$AUTH_PORT" --database gameops --admin gameops_admin \
  --expected-system-identifier "$AUTH_CLUSTER_ID" --activate-login
```

6. 결과와 각 역할의 새 접속을 확인한다. 오류 시 복구 상태를 먼저 확인한다.
   SQL이 막힌 경우 보관한 정확한 백업 기록으로 OS 복구를 수행한다.

```sh
gameops/bin/python -B scripts/configure_rag_reader_auth.py \
  --host "$AUTH_HOST" --port "$AUTH_PORT" --database gameops --admin gameops_admin \
  --expected-system-identifier "$AUTH_CLUSTER_ID" --container "$AUTH_CONTAINER" \
  --restore-backup <이번_작업의_백업_경로> --backup-sha256 <기록한_원본_SHA256>
```

관리자 비밀번호는 숨김 프롬프트 또는 저장소 밖 0600 PGPASSFILE로 제공한다.
PGPASSFILE 이외 PG* 환경변수는 실행기가 거부한다.
HBA는 기존 R2 Docker 경로·postgres 소유·0600 일반 파일 구성을 지원한다.

## 남은 한계

강제 SIGKILL·호스트 장애는 보상 코드를 실행할 수 없어 자동 복구를 보장하지 않는다.
LOGIN commit과 새 연결 검증 사이에는 짧은 LOGIN 구간이 존재한다.
재개 시 백업 기록·실제 LOGIN·새 인증 상태를 먼저 확인한다.
비밀번호 COMMIT 응답이 상실되면 상태 검사로 비밀번호 존재 여부를 확인하고,
이미 저장됐다면 입력했던 비밀번호로 활성화 검증을 진행한다.
TLS·운영 LAN 경로·호스트 IPv6 공개 포트·pgaudit 설치 환경과 외부 감사/Trace 수집기는
이번 격리 fixture에서 검증하지 않았다. 실제 적용 환경에서 해당 비밀 수집 설정을 확인한다.

기존 SQL Tool 98건과 전체 17G pytest는 이번 실행에 포함하지 않는다.
루트 conftest의 localhost:5432 및 기존 gameops 조회 의존성을 유지하면서
이번 임의 포트 격리 범위에서 R1/R2/4A 전용 회귀를 실행했다.
RAG Loader 동작 검증이나 데이터 생성기 재검증 결과로 확대하지 않는다.
