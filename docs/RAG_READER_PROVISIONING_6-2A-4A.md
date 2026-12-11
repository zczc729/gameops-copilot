# 6-2A-4A RAG Reader 최소 권한

2026-11-12 (Asia/Seoul). 별도 PostgreSQL 16.14에서 구현·격리 검증을 완료했다.
기존 로컬 `gameops`에 접속하거나 Migration·역할·권한을 적용한 작업은 없다.

## 파일과 실행 방식

- `db/roles/rag_reader/01_guard_and_create.sql`은 대상, PUBLIC, 기본 ACL, View와 원본 소유자,
  기존 역할 및 실제 유효 권한을 검사한다. 쓰기 트랜잭션에서 역할이 없을 때만 생성한다.
- `02_grant_rag_view.sql`은 DB CONNECT, ops USAGE, RAG View SELECT를 부여한다.
- `03_configure_session.sql`은 RAG Reader의 gameops별 세션 기본값을 설정한다.
- `scripts/provision_rag_reader.py`는 R1의 대상·서버 신원 검사 함수를 재사용한다.
  기본 READ ONLY 검사, 누락 정책 적용, 단일 트랜잭션 및 advisory lock 패턴을 따른다.
- `tests/rag/check_rag_reader_provisioning.py`는 pytest bootstrap을 피하는 독립 unittest다.
- 최종 실행 로그는 `reports/rag_reader_6_2a_4a/verification.log`에 보관한다.
- `CURRENT_STATUS.md`에 구현·미적용 상태를 반영했다.

기존 SQL Reader SQL 8개, 실행기, 인증 코드, SQL Tool, schema, Migration,
Compose를 포함한 사전 기준 파일 25개는 SHA-256 대조에서 모두 동일했다.
새 공통 계층이나 기존 코드의 리팩터링은 추가하지 않았다.

## 역할과 권한

최초 역할은 다음 속성으로 생성한다.

```sql
CREATE ROLE gameops_rag_reader NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
    NOREPLICATION NOBYPASSRLS NOINHERIT CONNECTION LIMIT 2;
```

| 대상 | 허용 권한 |
|---|---|
| gameops | CONNECT |
| ops | USAGE |
| ops.v_rag_knowledge_documents | SELECT |

원본, 분석 View, simulation·evaluation의 관계 객체와 컬럼, 시퀀스, 업무 함수에는
권한을 부여하지 않는다. DB CREATE/TEMP, 스키마 CREATE, View DML과 GRANT OPTION도 거부한다.
SQL Reader의 두 분석 View ACL에는 RAG Reader를 추가하지 않는다. 기존 SQL Reader가
RAG View 또는 원본의 SELECT·컬럼 SELECT를 이미 보유하면 적용을 중단하고 기존 ACL을 보존한다.

R1과 동일하게 기본 읽기 전용, statement 5s, lock 2s, 유휴 트랜잭션 15s,
search_path=ops, 연결 한도 2를 선택했다. 이 값은 신규 연결의 기본값이며 사용자가 변경할 수 있다.
쓰기 차단의 근거는 SELECT 전용 ACL이다. SELECT도 일반적인 읽기 잠금을 취득할 수 있다.

기존 역할은 LOGIN·비밀번호·만료 시각을 보존한다. 관리 속성, INHERIT, 연결 한도,
양방향 역할 멤버십, 소유권, 추가 ACL, GRANT OPTION, 컬럼 ACL, 다른 DB의 직접 권한,
기본 ACL 의존성, 충돌하는 세션 설정은 자동 수리 없이 중단한다.
NOINHERIT 상태에서도 가능한 SET ROLE 경로를 차단하기 위해 양방향 멤버십을 검사한다.

View는 `gameops_admin` 소유, 명시적 `security_invoker=false`, 검토된 10개 컬럼의
직접 projection이어야 한다. 원본도 관리자 소유여야 하며 RLS/강제 RLS는 꺼져 있어야 한다.
원본 SELECT를 View 소유자 기준으로 확인하고, 정의가 변경되면 적용을 중단한다.
정의 검사는 PostgreSQL 16의 `pg_get_viewdef` 출력에서 공백을 제거해 비교한다.
[PostgreSQL 16 CREATE VIEW](https://www.postgresql.org/docs/16/sql-createview.html)

## PUBLIC 및 기본 ACL 충돌

PUBLIC TEMP/CREATE, 금지 스키마 접근, 업무 관계·컬럼·시퀀스 권한,
업무 함수 EXECUTE를 발견하면 `P6A01`로 중단한다. 함수의 ACL이 NULL이면 PostgreSQL의
암묵적 기본 ACL을 펼쳐 검사한다. PUBLIC CONNECT와 ops/public의 일반 USAGE는
허용 범위에 포함되며 그대로 보존한다. RAG CONNECT는 별도로 명시적 부여한다.
PUBLIC에 RAG View SELECT가 열려 있는 경우에도 기존 SQL Reader에 권한이 섞이므로 중단한다.
[PostgreSQL 16 GRANT](https://www.postgresql.org/docs/16/sql-grant.html)

명시적 기본 ACL의 위험한 PUBLIC 부여와 관리자 생성 함수의 암묵적 PUBLIC EXECUTE는
`P6A02`로 중단한다. 타입의 기본 USAGE는 허용한다. RAG 역할이 수혜자 또는 소유자인
기본 ACL 의존성도 거부한다. 새로운 테이블·View에 대한 자동 SELECT는 설정하지 않는다.
[PostgreSQL 16 ALTER DEFAULT PRIVILEGES](https://www.postgresql.org/docs/16/sql-alterdefaultprivileges.html)

격리 시험의 schema 직후 초기 상태는 PUBLIC TEMP와 함수 EXECUTE가 있어 적용이 거부됐다.
역할 생성과 공유 ACL 변경은 발생하지 않았다. 정상 fixture는 같은 새 격리 DB에만 기존 R1을
실행해 준비했다. RAG 실행기에서 R1을 자동 호출하는 경로는 없다.

실제 환경에서 충돌하면 해당 DB·스키마·객체·생성자의 ACL을 읽기 전용으로 조사한다.
PUBLIC 권한을 사용하는 역할과 필요한 권한을 확인한 뒤, 승인된 별도 변경에서 필요한
역할에 직접 권한을 보장하고 충돌하는 PUBLIC 항목 및 해당 생성자의 기본 ACL을 조정한다.
그 후 RAG 검사부터 다시 실행한다. 이 프로비저너는 REVOKE나 ALTER DEFAULT PRIVILEGES를
실행하지 않는다. 기존 SQL Reader 전체 프로비저닝을 충돌 해결 수단으로 자동 재실행하지 않는다.

## 검사와 향후 적용

지원 대상은 명시적 local host/port, `gameops`, superuser이자 DB 소유자인
`gameops_admin`, PostgreSQL 16 primary다. 앱 .env는 읽지 않는다.
다음 명령의 포트와 식별자는 허용된 대상에서 확인한 값을 사용한다.
이번 단계에서 기존 로컬 DB에 이 명령을 실행한 기록은 없다.

```sh
gameops/bin/python -B scripts/provision_rag_reader.py \
  --host 127.0.0.1 --port <확인한_포트> \
  --database gameops --admin gameops_admin
```

기본 검사는 명시적 READ ONLY 트랜잭션이며 역할 생성 없이 pending과 system_identifier를
반환한다. View가 없으면 검사 단계에서 중단한다. 향후 별도 승인된 DB 적용에서 먼저
6-2A-2 View Migration을 적용하고 소유자·정의·PUBLIC·기본 ACL을 확인해야 한다.

```sh
gameops/bin/python -B scripts/provision_rag_reader.py \
  --host 127.0.0.1 --port <동일한_포트> \
  --database gameops --admin gameops_admin \
  --expected-system-identifier <확인한_ID> --apply
```

관리자 비밀은 숨김 프롬프트 또는 저장소 밖 0600 passfile과 PGPASSFILE로 제공한다.
그 외 PG* 환경변수는 거부하며 SCRAM require_auth 지원 libpq가 필요하다.
예외 출력은 종류·SQLSTATE와 고정된 PUBLIC/기본 ACL 안내만 포함한다.

적용 트랜잭션에서 신원을 재확인하고 lock을 취득한 뒤 검사·생성·누락 GRANT/설정·사후 검사를
수행한다. 모두 성공해야 commit한다. 정상 재실행의 applied는 빈 배열이다.
SQL 오류와 사후 검사 실패 시 역할 생성·GRANT·설정 전체가 rollback된다.
연결 종료로 commit 여부가 불명확하면 기본 검사부터 재실행한다.
SQL 파일은 실행기가 트랜잭션을 관리하므로 개별 autocommit 실행을 피한다.
다른 관리자의 동시 DDL·권한 변경이 없는 작업 시간에 적용한다.

## 격리 검증

```sh
gameops/bin/python -B tests/rag/check_rag_reader_provisioning.py --docker
```

캐시된 `postgres:16.14` 이미지를 `--pull=never`로 실행했다.
새 무작위 컨테이너, tmpfs PGDATA 256MiB, 동적 127.0.0.1 포트이며 5432는 거부한다.
bind mount·named volume을 사용하지 않고, 컨테이너 내부와 호스트 연결의 클러스터 ID를 대조한다.
종료 시 생성한 컨테이너 ID만 제거한다. 기존 Compose 프로젝트와 DB에는 연결하지 않는다.

최종 결과는 **29 tests, OK, 실패·오류·skip 0, 7.644초**다.
단위 5개와 별도 PostgreSQL 통합 24개이며 subTest는 별도 테스트 수에 합산하지 않았다.

| 검증 | 결과 |
|---|---|
| 최초 생성과 기본 검사 | NOLOGIN·비밀번호 없음, 검사 시 생성 없음 |
| 정상 재실행 | applied=[]와 관련 카탈로그 xmin 보존 |
| 누락 권한·설정 보충 | 필요한 SQL 파일만 적용 |
| 동시 실행 | 2개 실행 중 하나만 생성·부여, 다른 실행은 no-op |
| 기존 상태 | 기존 역할·설정·소유자·정규화 ACL·기본 ACL·함수 보존 |
| 업무 데이터 | seed/DML 없이 빈 업무 테이블의 행 수와 시퀀스 값 보존 |
| 유효 권한 | 모든 업무 관계·컬럼, 시퀀스·함수·DB·스키마 권한 검사 |
| 기존 SQL Reader 권한 유입 | View·원본·컬럼 권한과 내장 읽기 역할 상속 발견 시 보존·중단 |
| 역할 우회 | 양방향 멤버십, INHERIT FALSE/SET TRUE, 내장 읽기 역할 부여 거부 |
| PUBLIC/기본 ACL | 현재·미래 부여, 컬럼 부여, NULL 함수 ACL 거부. 허용 CONNECT 보존 |
| View 계약 | 누락·소유자·invoker·필터 변경과 원본 RLS 변경 거부 |
| 실패 복구 | 생성 도중·기존 역할 보충 도중·사후 검사 실패의 전체 rollback 후 정상 재실행 |
| CLI | 실제 subprocess로 검사·적용·no-op, 보호된 passfile, 비밀 출력 부재 |
| 잘못된 대상 | 클러스터 ID·DB·세션 역할 불일치 거부 |

관리자 세션에서 `SET SESSION AUTHORIZATION`으로 실제 current_user를 각각 Reader로
전환해 조회했다. RAG Reader의 RAG View 조회, SQL Reader의 두 분석 View 조회는 성공했다.
RAG의 원본·분석 View·숨은 스키마 조회와 SQL Reader의 RAG View 조회는 42501로 거부됐다.
RAG의 DML EXPLAIN, SELECT FOR UPDATE, CREATE/TEMP, 다른 Reader/관리자 SET ROLE도 거부됐다.
DML EXPLAIN에는 ANALYZE를 사용하지 않았으며 데이터 변경 문장은 실행하지 않았다.
RAG 적용 후 기존 R1 실행도 applied=[]였다.
[PostgreSQL 16 권한 조회 함수](https://www.postgresql.org/docs/16/functions-info.html)

초기 검증에서 View deparser 출력의 테이블 한정자 차이와 시퀀스 함수의 평가 순서 오류를
수정했다. 보존 비교에서는 NULL ACL의 암묵적 소유자 권한을 정규화하도록 수정했다.
각 시험은 별도 새 클러스터에서 수행했고 마지막 전체 실행이 위 29건을 통과했다.

## 실제 적용 전 남은 작업과 한계

- 기존 DB의 View Migration 적용과 RAG 역할 적용은 별도 작업이다. 현재 상태는 미적용이다.
- NOLOGIN을 유지했으므로 새 RAG 로그인 연결, 인증, HBA 경로, 다른 DB 차단은 후속 검증이다.
  현재 SQL Reader용 R2 인증 실행기는 RAG 인증 프로비저너로 사용하지 않는다.
- 세션 기본값은 카탈로그의 다섯 설정으로 검증했다. 새 RAG 로그인 세션에서의 자동 적용과
  실제 시간 만료 동작은 후속 인증·연결 단계에서 검증해야 한다.
- 빈 schema에서 조회 권한을 검사했다. 데이터 반환 내용·성능·실제 문서 로딩 검증은 후속 범위다.
- 다른 DB의 명시적 RAG 의존성은 거부한다. 다른 DB의 PUBLIC CONNECT/TEMP와 시스템 기본
  카탈로그·함수 접근은 해당 환경의 인증·권한 정책으로 추가 검토해야 한다.
- 미래에 다른 생성자를 도입하거나 관리자 권한·View·기본 ACL을 변경하면 검사를 다시 실행한다.
  관리자의 이후 권한 변경을 지속적으로 감시하거나 방지하는 기능은 없다.
- SQL Tool 98건 및 17G 전체 회귀는 이번 실행 결과에 포함하지 않는다.
