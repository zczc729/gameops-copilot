# 6-1G-R2 — Reader 인증·HBA 재현성

2026-11-11. Python 3.9.12 / PostgreSQL 16.14 / psycopg 3.2.13.
**구현과 별도 클러스터 검증을 완료했다. 기존 로컬 gameops에는 적용하지 않았다.**
기존 로컬 Reader는 정상 작동하므로 재적용·비밀번호 초기화 대상이 아니다. 17G 동결을 유지한다.

## 구현과 순서

R1(`scripts/provision_sql_reader.py`)은 역할·권한만 준비한다. R2는 다음 세 단계로 분리한다.

1. `scripts/configure_reader_auth.py --apply-hba`: 변경 직전 HBA 백업 → 전체 파일 교체 → 파싱/순서 검증 → reload → 새 관리자 접속 검증.
2. `db/auth/prepare_reader_password.psql`: 준비된 신규 NOLOGIN·비밀번호 없음 역할에만 psql 숨김 입력으로 SCRAM 비밀번호 설정. LOGIN은 유지한다.
3. `scripts/configure_reader_auth.py --activate-login`: R1 완료·HBA·SCRAM·관리자 접속·다른 DB 거부·관리자와 다른 비밀을 확인한 뒤 LOGIN commit → 새 Reader 연결 및 거부 시험.

R2 실행기의 기본 동작은 상태 검사다. .env를 읽거나 비밀번호를 설정/회전하지 않는다.
상태 출력의 password_present/password_scram은 불리언뿐이다. hba_disk_matches는 **디스크 파일의 상태**이며,
모든 인증 경로를 실제 접속 시험했다는 뜻이 아니다.

적용/복구 옵션에는 명시적 host·port·DB·관리자와 클러스터 system_identifier가 필요하다.
HBA 적용/복구는 Docker 컨테이너 ID와 PGDATA의 pg_controldata 식별자까지 대조한다.
지원 경로는 `/var/lib/postgresql/data/pg_hba.conf`와 `/var/lib/postgresql/data`다.
컨테이너 이름은 처음에 전체 ID로 해석하여 작업 도중 이름 재사용의 영향을 줄인다.
파일은 postgres 소유, 0600, 일반 파일, 단일 hard link인 구성을 지원한다.

## 신규 환경 설치

아래 명령은 **향후 허용된 새 환경에 대한 실행 안내**다. 이번 작업에서는 기존 개발 환경에 실행하지 않았다.
쉘 변수에는 비밀을 넣지 않는다. 포트·컨테이너·식별자는 작업할 환경에서 직접 확인한 값을 지정한다.

```sh
R2_HOST=127.0.0.1
R2_PORT=<확인한_포트>
R2_CONTAINER=<확인한_컨테이너_ID>
```

1. 새 환경에서 현재 Compose로 DB·schema·master seed·scenario seed 초기화를 완료한다.
   기존 볼륨에는 초기화 SQL이 재실행되지 않는다. Compose 자체는 Reader SQL/HBA를 자동 적용하지 않는다.
2. [R1 절차](READER_PROVISIONING_6-1G-R1.md)에 따라 검사하고, 확인한 system_identifier를 지정해 역할·권한을 적용한다.
   신규 Reader는 NOLOGIN이고 비밀번호가 없어야 한다. schema/seed 불일치는 R2가 수리하지 않는다.
3. R2 기본 검사로 상태와 클러스터 식별자를 확인한다.

```sh
gameops/bin/python -B scripts/configure_reader_auth.py \
  --host "$R2_HOST" --port "$R2_PORT" --database gameops --admin gameops_admin
```

```sh
R2_CLUSTER_ID=<검사에서_확인한_system_identifier>
gameops/bin/python -B scripts/configure_reader_auth.py \
  --host "$R2_HOST" --port "$R2_PORT" --database gameops --admin gameops_admin \
  --expected-system-identifier "$R2_CLUSTER_ID" --container "$R2_CONTAINER" --apply-hba
```

관리자 비밀번호는 숨김 프롬프트 또는 저장소 밖 0600 passfile로 제공한다. PGPASSFILE에는 경로만 지정한다.
그 외 PG* 환경변수는 실행기가 거부한다. libpq의 `require_auth=scram-sha-256` 지원이 필요하다.
관리자 제어 연결을 유지한 채 gameops와 postgres에 **새 관리자 연결**을 열어 신원·SCRAM을 검증한다.
pg_isready/healthy는 인증 성공 판정에 사용하지 않는다.

## 비밀번호 설정과 최종 LOGIN

먼저 R2 상태에서 `login=false`, `password_present=false`, `hba_disk_matches=true`를 확인한다.
기존 비밀번호가 있거나 LOGIN 중인 계정에는 다음 비밀번호 설정 스크립트를 재실행하지 않는다.
기존 비밀번호가 있는 NOLOGIN 역할은 해당 비밀번호를 알고 있다면 최종 활성화 단계만 진행한다.

프로젝트 루트에서 비밀 없는 psql 스크립트를 확인한 컨테이너에 복사한다.

```sh
docker cp db/auth/prepare_reader_password.psql "$R2_CONTAINER":/tmp/prepare_reader_password.psql
docker exec -it -e PGREQUIREAUTH=scram-sha-256 "$R2_CONTAINER" \
  psql -X -W -h /var/run/postgresql -U gameops_admin -d gameops \
  -v expected_cluster="$R2_CLUSTER_ID" -f /tmp/prepare_reader_password.psql
```

관리자 인증 후 새로운 Reader 비밀번호를 숨김 프롬프트에 두 번 입력한다. **관리자와 다른 비밀**을 사용한다.
스크립트는 대상 DB·관리자·버전·클러스터·신규 NOLOGIN 역할을 검사하고,
트랜잭션 안에서 password_encryption을 SCRAM으로 지정한 뒤 `\password`를 실행한다.
실패 시 ON_ERROR_STOP으로 종료하여 commit 전 변경을 rollback한다. 기존 비밀번호나 LOGIN이 있으면 입력 전에 거부한다.
일시적인 psql custom setting은 해당 트랜잭션의 식별자 비교에만 사용한다.

평문/인증 verifier를 SQL 파일·명령행·화면 녹화·로그·Trace에 기록하지 않는다.
`\password`는 평문을 SQL 히스토리나 서버 로그에 넣지 않도록 처리하지만 verifier도 비밀이다.
SQL 추적·감사·세션 녹화가 활성화된 환경은 별도 확인한다. [PostgreSQL 16 psql](https://www.postgresql.org/docs/16/app-psql.html)

```sh
gameops/bin/python -B scripts/configure_reader_auth.py \
  --host "$R2_HOST" --port "$R2_PORT" --database gameops --admin gameops_admin \
  --expected-system-identifier "$R2_CLUSTER_ID" --activate-login
```

Reader의 **기존 값 확인** 프롬프트에 방금 설정한 비밀번호를 입력한다. 이 명령은 비밀번호를 변경하지 않는다.
새 Reader의 세션 기본값·두 뷰 조회·잘못된 비밀번호 거부·다른 DB HBA 거부를 검증한다.
Reader 비밀로 관리자 인증이 성공하면 비밀 분리가 안 된 상태로 판단해 중단한다.
완료 후 비공개 `.env`의 SQL_READER_*에 연결 정보를 반영한다. 환경변수 선언이 DB 비밀번호 설정을 대신하지 않는다.
psql 스크립트 사본은 비밀을 포함하지 않으며 필요에 따라 제거한다.

## HBA 적용·순서·복구

적용 전 지원하는 기존 HBA는 PG16 이미지의 알려진 초기 7개 규칙 또는 목표 10개 규칙이다.
다른 정책, include, 옵션, 파싱 오류, 다른 소유권/경로, 예상 밖 역할 권한은 자동 덮어쓰지 않고 중단한다.
초기 파일의 기존 trust를 백업할 수는 있지만 **새 trust나 관리자 임시 우회 규칙은 추가하지 않는다.**

목표 순서는 socket Reader gameops 허용 → Reader 다른 DB 거부 → TCP Reader gameops 허용 → 다른 DB 거부 →
정확한 관리자 all DB SCRAM → 물리 복제 거부 → 다른 역할 거부다.
설정안은 append하지 않고 전체 파일로 적용한다. 첫 일치 규칙으로 결정되며 실패해도 뒤 규칙으로 넘어가지 않는다.
[PostgreSQL 16 HBA](https://www.postgresql.org/docs/16/auth-pg-hba-conf.html)

변경 직전 파일의 SHA-256을 계산해 `pg_hba.conf.r2.<무작위_ID>.backup`에 cp -p로 백업하고 비교한다.
옆의 `.backup.json`에는 클러스터 ID·백업 경로·원본 해시만 0600으로 기록한다. 비밀은 포함하지 않는다.
이 복구 기록은 설치 전에 만들어지므로 프로세스가 중단돼도 PGDATA에서 해당 작업의 기록을 확인할 수 있다.
CLI는 파일 교체 전에 hba_backup_ready 이벤트로 정확한 경로·해시·클러스터 ID도 출력한다. 해당 작업의 기록을 보존하고 임의의 최신 백업을 고르지 않는다.
호스트/백업 저장소 사본도 필요한 환경에서는 기록한 **정확한 백업 경로**를 별도로 복사한다.
이 백업은 HBA 복구용이며 DB 데이터 백업이 아니다. 실행기는 백업을 자동 삭제하지 않는다.

같은 파일시스템의 staging 파일에 소유자·모드를 보존하고 rename한다.
설치 바이트와 PostgreSQL 파서의 전체 규칙·순서·오류를 확인한 뒤 reload한다.
pg_conf_load_time 변경을 기다리고 새 관리자 접속을 시험한다. 기존 Reader가 LOGIN이면 해당 비밀을 확인받아 Reader도 시험한다.
`pg_hba_file_rules`는 현재 디스크 파일을 보여주므로 실제 신규 접속과 함께 판단한다.
[pg_hba_file_rules 설명](https://www.postgresql.org/docs/16/view-pg-hba-file-rules.html)

실패 시 변경 직전 백업을 원자적으로 복원하고 OS 사용자 postgres의 `pg_ctl reload` 경로로 reload한다.
SQL 제어 세션이 끊겨도 파일 복원과 reload는 실행할 수 있다. 새 관리자 접속 확인까지 성공해야 자동 복구 완료로 보고한다.
출력의 hba_restored와 admin_reconnected를 각각 확인한다. 복구가 실패하면 추가 적용하지 않고 기록된 백업으로 중단 상태를 해결한다.

SQL 접속이 불가능한 상태에서도 다음 명령은 클러스터·백업 경로·해시·복구 기록을 검증하여 복원할 수 있다.

```sh
gameops/bin/python -B scripts/configure_reader_auth.py \
  --host "$R2_HOST" --port "$R2_PORT" --database gameops --admin gameops_admin \
  --expected-system-identifier "$R2_CLUSTER_ID" --container "$R2_CONTAINER" \
  --restore-backup <이번_작업의_정확한_백업_경로> --backup-sha256 <기록한_원본_해시>
```

백업 무결성·클러스터가 다르면 복원하지 않는다. 오래된 Runbook의 고정 해시나 trust 상태를 복구 기준으로 사용하지 않는다.
변경 직전이 초기 trust 환경이었다면 복구도 그 바이트로 돌아간다. 이후 원인을 해결하고 다시 검증한다.
Docker/OS 접근까지 상실하면 이 복구 경로를 사용할 수 없으므로 인프라 접근 복구가 필요하다.

## 기존 정상 환경 검사·재실행

기존 로컬 gameops는 이번 작업의 적용 대상이 아니다. 향후 상태 확인이 필요하면 기본 검사만 사용한다.
정상 LOGIN·SCRAM·R1 정책·HBA가 준비된 환경에서는 비밀번호 스크립트를 건너뛴다.
명시적으로 활성화 검증을 재실행해도 기존 LOGIN/비밀번호를 유지한다.
HBA 규칙이 이미 일치하면 파일 교체·백업·reload를 생략한다. 주석 차이만으로 파일을 교체하지 않는다.

기존 LOGIN 역할의 Reader 검증 실패는 비밀번호 회전이나 NOLOGIN 변경으로 수리하지 않는다.
새 NOLOGIN 역할을 활성화한 뒤 인증 확인이 실패하면 NOLOGIN으로 보상 복구한다. 이미 설정한 SCRAM 비밀번호는 보존한다.
유지한 제어 연결을 잃으면 새 관리자 연결로 NOLOGIN 복구를 시도한다. reader_nologin_restored=false라면 안전 상태가 확인되지 않은 것이므로 추가 작업을 중단하고, 확인한 신규 역할의 상태를 관리자에게서 복구한다.
HBA 파일 작업과 LOGIN commit은 원자적이지 않으므로 각각의 결과를 출력한다.
신규 LOGIN commit과 검증/보상 사이에 짧은 LOGIN 구간이 존재한다.
SIGKILL·호스트 장애처럼 보상 코드를 실행할 수 없는 중단은 자동 복구를 보장하지 않는다.
작업을 재개할 때 HBA 복구 기록, 역할 LOGIN 상태와 새 접속을 먼저 확인한다. 기존 정상 계정을 임의로 비활성화하지 않는다.

advisory lock은 R1/R2 실행기 간 동시 적용을 조정한다. 다른 관리자의 수동 DDL·HBA 편집·reload는 같은 시간에 하지 않는다.

## 격리 검증 결과

실제 로컬 DB에 접속하지 않고 R1 fixture가 만든 새 PostgreSQL 16.14 컨테이너를 사용한다.
PGDATA는 tmpfs뿐이며 기존 bind/named volume과 Compose 네트워크를 사용하지 않는다.
임의 loopback 포트(5432 제외), 저장소 metadata, 컨테이너 내부와 호스트 SQL의 system_identifier를 검증한 뒤 쓰기 시험을 시작한다.
Docker bridge 시험은 추가 일회용 클라이언트 컨테이너에서 수행하고 종료 시 제거한다.

```sh
PYTHONDONTWRITEBYTECODE=1 gameops/bin/python -B tests/sql_tool/check_reader_auth.py --docker
PYTHONDONTWRITEBYTECODE=1 gameops/bin/python -B tests/sql_tool/check_reader_provisioning.py --docker
```

| 항목 | 결과 |
|---|---|
| R2 | 20 tests, OK, skip 0, 23.148s (2026-11-11) |
| R1 기존 회귀 | 18 tests, OK, skip 0, 2.454s |
| 최초 설치 | R1 NOLOGIN → HBA → 실제 psql 비밀번호 설정 → 최종 LOGIN → 두 뷰 성공 |
| 거부·권한 | 오답 비밀번호, postgres/template1/새 테스트 DB, 원본/숨은/Snapshot 조회, DML·DDL·TEMP, 기존 함수 실행 거부 |
| 세션·재실행 | 읽기 전용·5s/2s/15s/search_path 유지, 기존 verifier/LOGIN/HBA/로드 시각 보존, 멤버십 누적 없음 |
| 장애 | 구문/순서 오류 주입, 새 관리자 인증 실패, Reader 인증 실패, HBA/LOGIN 단계의 제어 SQL 연결 상실, NOLOGIN 보상, 비밀번호 입력 불일치 rollback, 잘못된 백업/클러스터 거부 |
| 관리자 | gameops/postgres 새 SCRAM 접속, 동적 테스트 DB CREATE TEMPLATE template0 → 접속 → OID 확인 → DROP 보존 |

초기 Docker bridge 시험은 클라이언트 stdin 전달 누락으로 실패했다. -i를 보완한 뒤 해당 경로를 포함한 전체 시험이 통과했다.
구문/순서 오류는 격리 파일에 의도적으로 주입하여 PostgreSQL 파싱/순서 검사와 변경 직전 바이트 복원을 확인했다.
새 관리자 실패는 의도적인 오답 관리자 인증 실패를 적용 후 검증 단계에 주입했다. 별도 시험에서는 모든 신규 접속을 실제 거부한 뒤
유지 SQL 세션도 닫고 OS 복구 CLI로 새 관리자 접속을 되살렸다. 신규 LOGIN의 오답 비밀 시험은 commit 후 NOLOGIN 복귀를 확인했다.

## 인증 경로와 미검증 범위

| 경로 | 실제 시험 |
|---|---|
| 호스트 127.0.0.1 임의 포트 → Docker 전달 | 새 Reader/관리자 SCRAM, 오답 비밀번호·다른 DB 거부 |
| 컨테이너 127.0.0.1:5432 | Reader/관리자 SCRAM, 오답 비밀번호·다른 DB 거부 |
| 컨테이너 [::1]:5432 | Reader/관리자 SCRAM, 오답 비밀번호·다른 DB 거부 |
| Unix socket | Reader/관리자 SCRAM, 오답 비밀번호·다른 DB 거부 |
| 별도 Docker bridge 클라이언트 | 새 Reader SCRAM 및 DB/역할 확인 |
| 호스트 ::1 공개 포트 | 포트를 공개하지 않았으므로 미시험. 현재 Compose도 IPv4 loopback 공개만 사용 |
| 외부 LAN·실제 운영 경로 | 미시험·이번 적용 범위 밖 |

실제 파싱된 순서에서 Reader gameops의 최초 일치는 socket 1번/TCP 3번, 다른 DB는 socket 2번/TCP 4번임을 대조했다.
허용 접속에는 require_auth=SCRAM을 강제하고, 오답 비밀번호 거부도 시험하여 trust 통과와 구분했다.
psycopg 접속 단계 오류는 SQLSTATE가 없을 수 있다. 알려진 영어 서버 거부 문구를 메모리에서만 분류하며 원문은 출력하지 않는다.
다른 언어의 서버 오류는 예상하지 못한 실패로 중단할 수 있다.

기존 SQL Tool 98건은 실행하지 않았다. 루트 conftest는 수집 단계에 DB를 준비하고 안전 장치가 localhost:5432로 고정되어 있으며,
Reader 테스트는 기존 gameops 및 전투 뷰 500행 fixture에 의존한다. 현재 임의 포트 격리 클러스터에 그대로 실행할 수 없고,
안전 장치를 완화하거나 기존 DB를 사용하지 않았다. 전체 pytest·Migration·Bootstrap/Batch·합성 데이터 재생성도 실행하지 않았다.
R1/R2의 작은 검증 fixture만 새 클러스터에 준비했으며 기존 17G 데이터·Ground Truth 파일은 변경하지 않았다.

주소 all은 네트워크 allowlist가 아니며 SCRAM은 전송 내용 전체를 암호화하지 않는다. 현재 TLS는 꺼져 있다.
호스트 포트 공개와 Docker 내부 네트워크는 다른 경계다. 관리자 superuser, Docker/OS 접근, 비밀 배포·보관, TLS/방화벽은 별도 관리 대상이다.
미래 함수 기본 권한은 gameops_admin/gameops 범위이며, 새로운 역할·생성자·복제/백업 도구를 추가하면 정책을 다시 검토한다.

## 6-2A-4E 확장 정책 호환 (2026-11-12)

RAG 인증 실행기와 14개 HBA 정책을 추가했다. 기존 R2 10개 정책은 계속 지원한다.
R2 상태 검사와 최종 SQL Reader 활성화는 두 정책을 모두 수용한다.
이미 확장 정책이면 R2 HBA 재실행은 파일·백업·reload를 보존한다.
RAG 규칙 추가는 별도 실행기로 수행하며 기존 SQL Reader의 실제 SCRAM 인증을 선행 검증한다.
활성 RAG 역할은 R1에서 4A guard와 누락 정책 검사를 거쳐야 한다.
이 보완과 격리 회귀의 결과·실제 적용 순서는 [4E Runbook](RAG_READER_AUTH_6-2A-4E.md)에 기록한다.
위 2026-11-11 검증 수치는 당시 실행 결과다.
