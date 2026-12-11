# 수동 DB Migration 안내

이 프로젝트에는 기존 migration runner나 이력 테이블이 없다. 변경은 수동 SQL
마이그레이션으로 제공한다. `db/schema.sql`은 신규 DB 생성용이며, 파일 수정이나
기존 Docker 컨테이너 재시작만으로 기존 DB 객체가 갱신되지 않는다.

## 환불 사유 확장

대상 파일: `20261016_01_add_purchase_regret_refund_reason.sql`

### 적용 전

1. 대상 DB와 계정을 명시하고 접속 정보를 확인한다. 아래 명령은 프로젝트 루트 기준이다.
   비밀번호는 `.pgpass` 또는 대화형 프롬프트를 사용한다.
2. 대상 테이블 소유자 또는 해당 DDL 권한이 있는 계정으로 현재 정의를 확인한다.
   아래 두 쿼리는 읽기 전용이다.

```sh
psql -X -h localhost -p 5432 -U gameops_admin -d gameops -v ON_ERROR_STOP=1 \
  -c "SELECT current_database(), current_user, inet_server_addr(), inet_server_port();" \
  -c "SELECT conname, convalidated, pg_get_constraintdef(oid)
      FROM pg_constraint WHERE conrelid = 'ops.refunds'::regclass ORDER BY conname;"
```

현재 `ck_refunds_reason`이 `payment_error`, `balance_complaint`만 허용하는지 확인한다.
예상과 다른 정의라면 대상과 스키마 이력을 먼저 확인한다. 이 SQL은 기존 이름의 제약이
없으면 실패하며, 제약이 없는 상태를 조용히 정상 처리하지 않는다.

### 적용

대상과 작업 시점을 검토한 후 수동으로 실행한다. 기존 적용 결과는 아래 적용 기록을 참고한다.

```sh
psql -X -h localhost -p 5432 -U gameops_admin -d gameops -v ON_ERROR_STOP=1 \
  -f db/migrations/20261016_01_add_purchase_regret_refund_reason.sql
```

SQL 자체의 `BEGIN`/`COMMIT`으로 원자적으로 교체하므로 `--single-transaction`은 추가하지
않는다. `DROP CONSTRAINT`와 `ADD CONSTRAINT`는 하나의 ALTER TABLE 안에서 실행된다.
행을 수정하거나 삭제하지 않으며, 다른 제약조건·인덱스·Trigger·함수는 변경하지 않는다.
새 CHECK는 기존 행까지 검증한다. 기존 두 사유는 모두 새 조건을 만족한다.

ALTER TABLE은 ACCESS EXCLUSIVE 잠금을 획득하며 기존 행 검증 중 조회/쓰기 대기가
발생할 수 있다. 트래픽이 적은 시점에 실행한다. 잠금 대기는 5초, 각 문장은 60초로
제한한다. 시간 초과 또는 검증 실패 시 트랜잭션이 실패하고 연결 종료 시 원복되므로
원인을 확인한 후 다시 실행한다. 대화형 연결을 유지했다면 `ROLLBACK;`을 실행한다.
대용량 테이블이라 60초 내 검증이 어려우면 별도 작업 시간을 계획한 후 제한을 검토한다.

### 적용 후

```sql
SELECT current_database(), conname, convalidated, pg_get_constraintdef(oid)
FROM pg_constraint
WHERE conrelid = 'ops.refunds'::regclass AND conname = 'ck_refunds_reason';
```

세 사유 `payment_error`, `balance_complaint`, `purchase_regret`와
`convalidated = true`를 확인하고 적용 일시·대상·파일명을 작업 기록에 남긴다.
개발 DB에 확인용 환불 행을 만들 필요는 없다. 같은 파일을 다시 실행해도 최종 허용 값은
같지만, 매번 잠금과 기존 행 검증이 발생하므로 불필요하게 재실행하지 않는다.

### 되돌리기

적용 트랜잭션 실패 시 기존 제약이 유지된다. 성공 후 두 사유로 되돌리려면 먼저
`purchase_regret` 행의 존재를 읽기 전용으로 확인해야 한다.

```sql
SELECT EXISTS (SELECT 1 FROM ops.refunds WHERE reason = 'purchase_regret');
```

해당 행이 있으면 기존 두 사유의 CHECK를 다시 추가할 수 없다. 자동 down migration과
데이터 삭제/치환은 제공하지 않는다. 별도 데이터 보존 방침을 먼저 결정해야 한다.

### 격리 DB 회귀 테스트

기존 pytest DB 안전장치를 유지한다. 최신 스키마와 기준 seed가 준비되고 사용자/결제
데이터가 비어 있는 `gameops_test_*` 또는 `gameops_verify_*` DB를 명시한다.
개발 DB에서는 실행하지 않는다. 기존 DB를 테스트용으로 초기화하지 않는다.

```sh
POSTGRES_DB=<isolated-test-db> gameops/bin/python -m pytest -q \
  tests/test_schema.py tests/integration/test_refund_postgres.py \
  tests/repositories/test_payment_repository.py
```

이전 스키마로 준비한 격리 DB에는 위 마이그레이션 파일을 먼저 적용한 후 같은 테스트를
실행할 수 있다. `tests/integration/test_refund_postgres.py`의 새 표본은 테스트 transaction
안에서만 생성하며 종료 시 rollback한다. 전체 suite의 기존 fixture 동작은 그대로다.


## 적용 기록 확인

Migration 파일은 `YYYYMMDD_NN_설명.sql` 규칙을 사용한다. 자동 실행 순서나 DB 이력
테이블에 의존하지 않으며, 적용 보고서와 실제 카탈로그를 함께 확인한다.

| 파일 | 기존 로컬 `gameops` 상태 |
|---|---|
| `20261016_01_add_purchase_regret_refund_reason.sql` | 2026-11-11 적용. `purchase_regret` 포함 CHECK 확인 |
| `20261103_01_add_historical_payment_grant_snapshots.sql` | 2026-11-11 적용. Snapshot 테이블 존재 확인 |
| `20261112_01_add_rag_knowledge_documents_view.sql` | 2026-11-12 격리 검증 완료. 기존 로컬 DB 미적용 |

앞선 두 건의 작업 시각과 증빙은 6-1G 보고서에 보관한다. 2026-11-12 읽기 전용
재점검에서도 두 결과와 RAG View 미존재를 확인했다.
[기존 적용 보고서](../../docs/README.md#도메인과-실행)

## RAG 운영 문서 조회 View

`20261112_01_add_rag_knowledge_documents_view.sql`은
`ops.knowledge_documents`의 전체 행을 `ops.v_rag_knowledge_documents`로 노출한다.
컬럼 순서는 `document_id`, `source_key`, `document_type`, `title`, `content`,
`created_at`, `effective_at`, `game_version_id`, `platform`, `stage_id`다.
본문·출처·NULL을 그대로 전달하며 필터·중복 제거·집계·정렬을 추가하지 않는다.

### 신규 DB

새 빈 DB에는 `db/schema.sql`로 View까지 생성한다. Compose의 기존 최초 초기화 경로에도
포함된다. 이미 초기화된 DB는 별도 Migration을 사용한다.

### 기존 DB

이번 단계에서는 기존 로컬 `gameops`에 적용하지 않았다. 후속 적용 시 대상 DB·접속 계정,
원본 테이블의 10개 컬럼 자료형, 동명 객체, 소유자와 기본 ACL을 먼저 확인한다.
아래 변수는 검토한 대상의 명시적 접속 문자열로 설정한다. 비밀번호는 `.pgpass`나
대화형 프롬프트로 전달한다.

```sh
psql -X --dbname="$RAG_VIEW_TARGET_DSN" -v ON_ERROR_STOP=1 \
  -f db/migrations/20261112_01_add_rag_knowledge_documents_view.sql
```

View 생성에는 `ops` CREATE와 참조 스키마 USAGE가 필요하다. View 소유자가 원본
테이블을 SELECT할 수 있어야 한다. 기존 환경의 `gameops_admin`이 원본과 분석 View를
소유하므로 후속 적용도 소유자를 확인한 계정으로 수행한다.

SQL의 `BEGIN`/`COMMIT`, 잠금 대기 5초·문장 60초 제한을 사용한다.
`CREATE OR REPLACE VIEW`로 같은 정의를 재실행할 수 있으며 기존 View의 소유자·ACL을
보존한다. 동명 테이블이나 호환되지 않는 컬럼 정의는 오류로 중단되며 트랜잭션이 원복된다.
기존 동명 View가 있으면 정의·옵션·COMMENT를 검토한 후 실행한다.

### 권한 설계와 후속 작업

향후 RAG Reader에는 DB CONNECT·`ops` USAGE와 **해당 View의 SELECT만** 허용하고,
원본 `ops.knowledge_documents` 권한은 부여하지 않는다. View는 본문을 포함한 전체
문서를 노출하므로 이 범위 자체가 허용된 데이터 계약이어야 한다.

`security_invoker = false`를 명시해 원본 접근 시 View 소유자의 권한을 사용한다.
향후 Reader는 소유자 역할과 분리하고 소유자 역할 멤버십을 부여하지 않는다.
이 단순 View는 자동 갱신 가능하므로 읽기 전용 사용을 위해 View와 원본에 대한 DML
권한, PUBLIC·역할 상속·기본 ACL을 함께 점검해야 한다. 기존 View를 교체할 때도 ACL은
보존되므로 사전에 확인한다. PostgreSQL 16의 소유자 권한 처리와 교체 동작을 따른다.
[CREATE VIEW](https://www.postgresql.org/docs/16/sql-createview.html),
[Privileges](https://www.postgresql.org/docs/16/ddl-priv.html)

RAG Reader 생성·권한 부여·인증 설정과 Python 로더는 후속 단계다.
검증 환경·결과와 이번 단계의 변경 범위는 별도 보고서에 기록한다.
[6-2A-2 검증 보고서](../../docs/RAG_KNOWLEDGE_VIEW_6-2A-2.md)

## 2026-11-13 RAG 운영 문서 canonical 동기화 (실제 DB 미적용)

`20261113_01_reconcile_rag_knowledge_documents.sql`은 검토된 legacy 6행 또는 canonical 6행만 허용하며 ID를 유지한 UPDATE로 문서 3·4·6을 시드에 맞춘다. 단독 자동 실행 대상이 아니다. 외부 키 참조 확인·백업·클러스터 ID 보호 설정이 필요하다.

독립 tmpfs PostgreSQL 16.14에서 15개 unittest가 통과했다. 실제 적용 명령, 백업/검증 SQL 및 UPDATE 전용 복구 파일은 [복구 설계/Runbook](../../docs/RAG_KNOWLEDGE_VIEW_6-2A-2.md)에 있다. 이 작업으로 실제 gameops가 동기화됐다고 간주하지 않는다.

## 장애 이벤트 상세 View

신규 DB는 `db/schema.sql`에서 `ops.v_crash_event_details`를 생성한다. 기존 DB는 대상과
소유자를 검토한 후 아래 SQL을 적용한다. `CRASH_VIEW_TARGET_DSN`에는 검토한 대상 접속 정보를 지정한다.

```sh
psql -X --dbname="$CRASH_VIEW_TARGET_DSN" -v ON_ERROR_STOP=1 \
  -f db/migrations/20261123_03_add_crash_event_details_view.sql
```

잠금 대기는 5초, 각 문장은 60초로 제한한다. 동일 정의의 재실행은 View의 소유자와
ACL을 보존한다. 기본 ACL 또는 기존 ACL로 SQL Reader, RAG Reader, PUBLIC 중 하나라도
View 전체나 컬럼을 조회할 수 있으면 트랜잭션을 원복한다. 오류가 발생하면 대상의 기본 ACL과
기존 View 권한을 확인한다.

SQL Reader를 연결할 때는 View Migration을 먼저 적용한다. 이후 [Reader 프로비저닝](../../docs/READER_PROVISIONING_6-1G-R1.md)으로
SELECT 권한을 적용하고 SQL Tool에서 조회를 검증한다. SQL Reader에 SELECT를 부여한 뒤에는
위 Migration의 ACL 검사가 재실행을 거부한다. View가 이미 생성됐다면 정의와 ACL을 확인한 후
프로비저닝 단계로 진행한다.
