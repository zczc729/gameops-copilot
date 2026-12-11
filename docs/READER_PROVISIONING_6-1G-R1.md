# 6-1G-R1 — Reader 역할·권한 준비

2026-11-11, Python 3.9.12 / PostgreSQL 16.14. R1은 역할·권한 준비 단계다.
기존 로컬 gameops DB에는 적용하지 않았다. 기존 17G 데이터·증빙·생성기 동결을 유지한다.
비밀번호·LOGIN·HBA 적용과 인증 경로 전체 검증은 후속 **6-1G-R2** 범위다.

**R2 후속 완료:** 현재 인증·HBA 실행 절차와 격리 검증 결과는 [R2 Runbook](READER_AUTH_6-1G-R2.md)을 참고한다. 아래 R2 예정 표기는 R1 당시의 단계 구분이며, 기존 로컬 DB에는 R1/R2 모두 재적용하지 않았다.

## 계약과 파일

- 실행기: `scripts/provision_sql_reader.py`. 앱 `.env`, 관리자 Engine, pytest bootstrap을 import하지 않는다.
- 대상: 명시한 로컬 host/port, DB `gameops`, superuser이자 DB 소유자인 `gameops_admin`, PostgreSQL 16 primary.
- `db/roles/01_create_sql_reader_role.sql`: 대상·스키마·역할 사전 검사 후 필요한 경우에만 NOLOGIN 역할 생성.
- `02`~`07`: 기존 스키마·뷰·DB 권한과 세션 기본값. 실행기가 누락된 파일만 번호순 실행한다.
- `08`: 기존 함수와 미래 관리자 생성 함수의 PUBLIC EXECUTE 회수. **자체 BEGIN/COMMIT을 제거했으며 실행기가 트랜잭션을 관리한다.**
- `.env.example`: SQL_READER_* 다섯 항목. 비밀번호는 빈 값이며 비공개 설정에서 별도로 제공한다.

새 역할은 NOSUPERUSER/NOCREATEDB/NOCREATEROLE/NOREPLICATION/NOBYPASSRLS/NOINHERIT,
연결 한도 2다. ops USAGE, 분석 뷰 두 개 SELECT와 gameops CONNECT만 부여한다.
gameops의 PUBLIC CONNECT/TEMP 및 기존 ops 함수 10개의 PUBLIC EXECUTE를 회수한다.
Reader별 gameops 기본값은 읽기 전용, statement 5s, lock 2s, idle-in-transaction 15s, search_path=ops다.

## 검사와 적용

기본 실행은 **명시적 READ ONLY 트랜잭션**이다. 역할이 없어도 생성하지 않고 `pending` 파일명과
비밀이 아닌 클러스터 `system_identifier`를 출력한다. 적용에는 `--apply`와 해당 식별자가 모두 필요하다.
명령의 host와 port는 작업할 환경에서 확인한 값으로 직접 지정한다. 아래는 변수 자리표시자다.

```sh
gameops/bin/python -B scripts/provision_sql_reader.py \
  --host 127.0.0.1 --port <확인한_포트> \
  --database gameops --admin gameops_admin
```

허용된 대상에서만 검사 결과를 확인한 뒤 적용한다. **기존 개발 DB에는 이 R1 작업에서 실행하지 않는다.**

```sh
gameops/bin/python -B scripts/provision_sql_reader.py \
  --host 127.0.0.1 --port <동일한_포트> \
  --database gameops --admin gameops_admin \
  --expected-system-identifier <검사에서_확인한_ID> --apply
```

관리자 비밀번호는 숨김 프롬프트에 입력한다. 또는 저장소 밖의 보호된 passfile(0600)을 사용하고
`PGPASSFILE`에는 경로만 지정한다. CLI는 다른 PG* 환경변수를 거부하며 SCRAM 인증을 강제한다.
libpq가 SCRAM `require_auth`를 지원해야 한다. 현재 psycopg/libpq 환경에서 검증했다.
비밀 DSN·비밀번호 인자를 사용하지 않으며 driver 예외는 종류와 SQLSTATE만 출력한다.

적용은 새 트랜잭션에서 서버 신원을 다시 확인하고 advisory lock을 취득한다. 사전 검사를 다시
수행한 뒤 필요한 정책만 적용하고, 전체 guard와 누락 검사에 통과해야 commit한다.
SQL 오류·사후 검증 오류는 즉시 전파되어 변경 전체가 rollback된다. 정상 재실행의 `applied`는 빈 배열이다.
`07`의 일부 설정만 누락된 경우에는 해당 파일의 다섯 설정을 함께 재확인한다.

SQL을 수동으로 각각 실행하는 방법은 권장하지 않는다. 특히 `08`만 단독 autocommit으로 실행하면
파일 중간 실패 시 앞 문장의 변경이 남을 수 있다. 실행기를 사용해 01~08의 경계를 유지한다.

## 신규 환경

1. 새 개발 환경의 Compose에서 DB 및 schema → master seed → scenario seed 초기화를 완료한다.
   현재 `compose.yaml`에는 Reader SQL과 HBA 자동 적용이 없다. 기존 볼륨에서 init SQL은 재실행되지 않는다.
2. 관리자 SCRAM 접속, DB·관리자·소유자·서버 버전을 확인한다. schema/seed 실패를 R1으로 수리하지 않는다.
3. 위 검사 명령을 실행해 대상 식별자와 pending을 검토한다.
4. 같은 대상으로 적용한다. 신규 Reader는 **NOLOGIN**으로 남는다.
5. 검사 명령을 다시 실행해 pending이 비어 있는지 확인한다.
6. R2에서 Reader 비밀번호, 최종 LOGIN, HBA 전체 적용·백업·복구와 새 Reader 접속을 검증한다.
7. R2의 비밀번호를 비공개 SQL_READER_PASSWORD에 반영한다. 변수 선언 자체는 DB 비밀번호 설정이 아니다.

schema/seed만으로 SQL Tool 기존 테스트의 500행 조건이 준비되지는 않는다. 데이터 fixture는 별도 격리 환경에 마련하며,
이를 위해 기존 17G 데이터를 생성하거나 변경하지 않는다.

## 기존 환경

1. 먼저 검사만 실행한다. LOGIN·NOLOGIN과 기존 비밀번호·만료 시각은 보존한다.
2. 역할이 없으면 생성 대상이다. 정상 역할에서 허용 권한·세션 설정이 누락된 경우에만 보충한다.
3. 관리 권한, INHERIT, 연결 제한 차이, 양방향 역할 멤버십, 소유권, 다른 DB의 직접 ACL 등은 중단 사유다.
4. 허용 객체의 GRANT OPTION·컬럼 추가 GRANT, 원본/함수/시퀀스 권한, 업무 객체 PUBLIC 권한,
   미래 객체의 예상 밖 ACL, 충돌하는 역할별 세션 설정도 자동 제거하지 않고 중단한다.
5. DB PUBLIC CONNECT/TEMP와 기존 함수 10개의 PUBLIC EXECUTE는 알려진 초기 상태로서 회수 가능하다.
   다른 LOGIN 역할이 발견되면 공유 PUBLIC 정책 영향을 검토해야 하므로 중단한다.
6. 같은 ID를 지정해 필요한 변경만 적용하고 재검사한다. 이미 정상이라면 역할·ACL·기본값을 다시 쓰지 않는다.

누락된 세션 설정은 보충하되, 기존의 다른 값은 자동 덮어쓰지 않는다. 예를 들어 `5000ms`처럼 의미가 같은
다른 문자열도 현재 계약의 `5s`와 다르면 보수적으로 중단한다. 값을 정규화하는 자동 수리 기능은 없다.

## 실패와 복구

실행기 오류는 종료 코드 1이다. 잘못된 대상이나 guard 오류라면 진행하지 말고 상태를 다시 조사한다.
변경 트랜잭션이 실패하면 신규 역할·GRANT·PUBLIC 회수·기본 ACL·세션 설정이 함께 rollback된다.
연결 장애로 commit 결과가 불명확하면 **검사부터 다시 실행**해 상태를 확인한다. 비밀번호나 LOGIN을 초기화하지 않는다.

성공한 변경을 나중에 되돌려야 한다면 변경 전 상태를 기준으로 별도의 검토된 SQL을 작성한다.
실행기는 성공한 commit의 자동 역변환 기능을 제공하지 않는다. DROP OWNED, 볼륨 삭제, 데이터 초기화,
광역 trust 추가를 기존 환경의 복구 수단으로 사용하지 않는다. HBA를 수정하지 않으므로 R1 자체에는 HBA 복구 단계가 없다.

## 테스트와 격리

루트 `conftest.py`는 pytest 수집 때 DB를 준비한다. 이 테스트는 해당 경로를 피하는 독립 unittest 진입점이다.
일반 pytest 패턴으로 자동 수집되지 않도록 `check_reader_provisioning.py`로 분리했다.

DB 없이 단위 테스트만 실행:

```sh
PYTHONDONTWRITEBYTECODE=1 gameops/bin/python -B tests/sql_tool/check_reader_provisioning.py
```

Docker가 허용된 환경에서 실제 PostgreSQL 검증:

```sh
PYTHONDONTWRITEBYTECODE=1 gameops/bin/python -B tests/sql_tool/check_reader_provisioning.py --docker
```

Docker 시험은 캐시된 `postgres:16.14` 이미지만 사용한다. 새 무작위 이름의 컨테이너를 생성하고,
PGDATA를 tmpfs로만 구성한다. host bind/named volume은 연결하지 않으며 기존 Compose 프로젝트도 사용하지 않는다.
새 임의 loopback 포트(5432 제외), tmpfs 메타데이터, 컨테이너 내부/호스트 SQL의 클러스터 ID 일치를
확인해야 테스트를 시작한다. 환경의 PG* 설정도 거부한다. 종료 시 생성한 컨테이너 ID만 제거한다.
강제 프로세스 종료로 정리가 안 되면 `gameops.reader-r1-test=true` label과 생성 기록을 대조해 해당 컨테이너만 정리한다.

최종 실행 결과: **18 tests, OK, skip 0, 2.590s** — 단위 6개, 별도 PostgreSQL 통합 12개.
최초 생성·정상 no-op·누락 정책 보충·LOGIN/verifier 보존·CLI 실제 실행·잘못된 대상·관리자·ID 거부,
관리 속성·멤버십·추가 ACL·소유권 거부, 마지막 SQL 오류의 전체 rollback을 검증했다.
전체 업무 테이블의 행 수/내용 digest 보존과 정상 재실행의 관련 카탈로그 xmin 보존도 확인했다.
초기 시험은 Docker Desktop의 tmpfs 메타데이터 표현 차이로 쓰기 시험 전에 중단됐고 컨테이너를 정리했다.
HostConfig.Tmpfs와 Mounts를 함께 검증하도록 수정한 뒤 전체 시험을 통과했다.
기존 SQL Tool 98건·17G 6,064건은 재실행하지 않았고 이번 결과와 합산하지 않는다.

## 제한과 R2

- R1은 현재 schema 계약과 ACL의 검사이며 뷰/함수 본문·전체 스키마의 동일성 감사는 아니다.
- 다른 DB의 명시적 Reader 의존성은 거부하지만, 다른 DB PUBLIC CONNECT/TEMP와 시스템 기본 접근은 유지한다.
  다른 DB 접속 차단은 R2 HBA 규칙과 새 연결 시험으로 검증해야 한다.
- 기본 함수 ACL은 현재 gameops에서 gameops_admin이 생성하는 함수에 적용된다. 다른 생성자까지 자동 관리하지 않는다.
- advisory lock은 이 실행기끼리만 조정한다. 다른 관리자의 동시 DDL·권한 변경이 없는 작업 시간에 실행한다.
- R2: 현 HBA 백업/검증/적용/reload/복구, 관리자 새 접속 보존, SCRAM 비밀번호와 최종 LOGIN,
  잘못된 비밀번호/다른 DB 거부, socket·내부 TCP·호스트 TCP 경로, DDL/쓰기 차단과 관리자 테스트 DB 수명주기 회귀.
- 과거 인증 Runbook의 NOLOGIN·trust·고정 HBA 해시·포트 상태는 11월 4일 기록이다. 현재 적용 명령으로 그대로 사용하지 않는다.

## 6-2A-4E 활성 RAG 역할 호환 (2026-11-12)

활성 `gameops_rag_reader`는 R1 실행기가 RAG 4A guard와 누락 정책 검사를 먼저 수행한다.
이 검사가 통과하면 기존 SQL Reader 프로비저닝과 공존한다.
다른 추가 LOGIN 역할과 RAG의 권한·View·세션 계약 차이는 기존처럼 적용을 중단한다.
정상 RAG LOGIN 이후 R1 no-op과 기존 SQL Reader 인증정보 보존을 격리 검증했다.
현재 계약과 검증 결과는 [4E Runbook](RAG_READER_AUTH_6-2A-4E.md)에 기록한다.
