# 6-2A-2 RAG 운영 문서 조회 View 구현·검증

> 역사적 검증 보고서의 공개판입니다. 보관 원자료와 실행 당시 환경은 기술 문서 인덱스에서 확인할 수 있습니다. [기술 문서와 보관 범위](README.md#보관-자료)

2026-11-12 (Asia/Seoul)에 View SQL 구현과 격리 PostgreSQL 검증을 완료했다.
기존 로컬 `gameops`에는 READ ONLY 점검만 수행했으며 Migration은 미적용이다.

## 사전 확인

`db/schema.sql`, `db/migrations/README.md`, `CURRENT_STATUS.md`, 통합 컨텍스트,
기존 분석 View·Reader 권한 SQL, 6-1G Migration 적용 보고서를 검토했다.
작업 디렉터리에 Git 메타데이터가 없어 수정 전 사본과 파일 해시로 변경 범위를 확인했다.

실제 로컬 `gameops` / `gameops_admin` / PostgreSQL 16.14에
`default_transaction_read_only=on`과 `REPEATABLE READ READ ONLY`를 적용해
사전·사후 카탈로그를 조회했다.

- 신규 View는 두 점검 모두 미존재했다. 원본은 `gameops_admin` 소유이며 RLS는 꺼져 있다.
- 원본 컬럼의 이름·자료형이 schema와 일치했다. 문서는 6행이며 원본의 명시적 ACL은 NULL이다.
- SQL Reader는 기존 두 분석 View의 SELECT를 보유하며 원본 문서 SELECT 권한은 없다.
- 관계 객체에 대한 사용자 정의 기본 ACL은 없고 함수 기본 ACL만 존재한다.
- Migration runner·이력 테이블은 없으며 기존 두 Migration의 결과를 카탈로그로 확인했다.
  환불 CHECK는 `purchase_regret`을 포함하고 Snapshot 테이블도 존재한다.
  두 건은 2026-11-11 적용 보고서와 일치한다.

## View와 자료형

```sql
CREATE VIEW ops.v_rag_knowledge_documents
WITH (security_invoker = false) AS
SELECT
    document_id,
    source_key,
    document_type,
    title,
    content,
    created_at,
    effective_at,
    game_version_id,
    platform,
    stage_id
FROM ops.knowledge_documents;
```

| 순서 | 컬럼 | PostgreSQL 자료형 | 원본 NULL 허용 |
|---|---|---|---|
| 1 | document_id | bigint | 불가 |
| 2 | source_key | character varying(200) | 불가 |
| 3 | document_type | character varying(30) | 불가 |
| 4 | title | character varying(200) | 불가 |
| 5 | content | text | 불가 |
| 6 | created_at | timestamp with time zone | 불가 |
| 7 | effective_at | timestamp with time zone | 허용 |
| 8 | game_version_id | smallint | 허용 |
| 9 | platform | character varying(10) | 허용 |
| 10 | stage_id | smallint | 허용 |

10개 컬럼을 직접 선택하며 본문·출처·메타데이터 값을 그대로 반환한다.
필터·변환·NULL 대체·중복 제거·집계·정렬이 없다. 표의 NULL 허용 여부는 원본 제약이다.
일반 View의 카탈로그에는 원본 NOT NULL 제약이 그대로 복제되지 않으므로 실제 값의
보존과 컬럼 자료형을 각각 검증했다.

## 신규 DB와 기존 DB 적용

- 신규 빈 DB는 `db/schema.sql`로 View를 생성한다. 기존 분석 View와 별도 섹션에 정의했다.
- 기존 DB는 `db/migrations/20261112_01_add_rag_knowledge_documents_view.sql`을
  대상·계정·소유자·기본 ACL 확인 후 수동 적용한다. 이번 단계의 기존 로컬 DB 상태는 미적용이다.
- Migration은 기존 명명 규칙과 `BEGIN`/`COMMIT`, 잠금 대기 5초·문장 60초 제한을 따른다.
  `CREATE OR REPLACE VIEW`로 재실행하며 기존 View의 소유자·ACL을 보존한다.
  동명 객체와 기존 정의는 실행 전에 검토한다.
- 두 SQL 파일의 SELECT와 COMMENT는 동일하다. Migration에는 역할·권한 SQL과
  원본 테이블 INSERT·UPDATE·DELETE가 없다.

접속 문자열을 명시하는 적용 명령과 사전 확인 절차는 Migration 안내에 있다.
[Migration 안내](../db/migrations/README.md)

## 격리 검증 환경

기존 로컬 이미지 `postgres:16.14`를 `--pull=never`로 사용했다.
새 컨테이너에 `--network none`을 적용하고 포트를 공개하지 않았다.
PGDATA는 256MiB tmpfs로 지정했으며 bind mount·named volume을 연결하지 않았다.
검증 종료 후 이 컨테이너만 제거했다.

기존 DB 경로는 수정 전 schema 사본으로 만든 `gameops_verify_existing`, 신규 DB 경로는
수정된 schema로 만든 `gameops_verify_new`에서 검증했다. 기준 데이터 seed는 격리 DB에만
적용하고, 문서 표본은 COPY로 입력했다. 운영 문서 원본 테이블에 대한
INSERT·UPDATE·DELETE 문장을 실행하지 않았다. 기존 로컬 문서의 복사·재적재도 없다.

문서 표본은 다음 네 행으로 구성했다.

- 네 nullable 메타데이터가 모두 NULL인 문서. 한글·이모지·탭·다중 행·앞뒤 공백이 있는
  213,029 bytes 본문을 사용했다.
- 적용 시각·버전·플랫폼·스테이지를 모두 채운 문서.
- 같은 본문을 공유하면서 `document_id`와 `source_key`가 다른 문서 두 개.

## 검증 결과

| 검증 항목 | 결과 |
|---|---|
| 신규 schema의 View 생성 | 성공 |
| 수정 전 schema에 Migration 적용 | 성공 |
| 컬럼 순서·이름·자료형 | 두 경로 모두 10개 일치. 타입 OID·typmod·collation도 원본과 일치 |
| 원본·View 행 수 | 두 경로 모두 4행 대 4행 |
| 전체 필드·중복 보존 | 명시적 10개 컬럼의 양방향 EXCEPT ALL 차이 0행 |
| 출처 보존 | document_id·source_key를 포함한 전체 필드 동일 |
| NULL 보존 | effective_at·game_version_id·platform·stage_id 각각 NULL 3행 보존 |
| 본문 보존 | 최대 213,029 bytes. 한글·줄바꿈·공백을 포함한 전체 값 동일 |
| 원본 데이터 보존 | 적용 전·최초 적용 후·각 재실행 후 모든 기존 테이블의 행 수·digest 동일 |
| 기존 객체 보존 | 기존 관계의 소유자·ACL·옵션·COMMENT, 함수·제약·시퀀스·역할·기본 ACL 동일 |
| 분석 View 영향 | 두 View의 정의·소유자·ACL·조회 결과 동일 |
| 반복 실행 | 기존 DB 경로 총 3회, 신규 schema 경로 Migration 2회 성공. View OID·소유자·ACL 보존 |
| 두 생성 경로 비교 | View 정의·COMMENT·옵션·소유자·ACL 일치 |
| 동명 테이블 충돌 | 별도 격리 DB에서 Migration 실패. 동명 테이블 OID·종류 보존 |
| SQL 정적 검토 | 신규 View SELECT AST 일치. 직접 컬럼 선택과 필터·집계·정렬 부재 확인 |

격리 DB의 분석 View 두 개는 각각 0행인 fixture에서 결과를 비교했다.
SQL Tool 98건 회귀와 17G 전체 회귀는 이번 검증에 포함하지 않았다.

첫 검증 시 임시 도구의 COPY CSV 입력에서 줄바꿈 오류가 발생했다.
임시 컨테이너를 제거한 뒤 COPY 텍스트 입력으로 수정하고, 새 컨테이너에서 전체 경로를
다시 실행해 통과했다. 배포 SQL 수정이나 기존 DB 쓰기는 발생하지 않았다.

## 기존 로컬 DB 점검 결과

사전·사후 READ ONLY 결과를 구조 비교해 동일함을 확인했다.
원본 문서 6행 전체의 `row_to_json` 값을 document_id 순서로 연결한 MD5는
`7ed4787e208613cc54bf03766df8a64d`로 두 번 모두 같았다.
기존 두 분석 View의 정의·소유자·ACL, SQL Reader의 점검 권한, 기본 ACL도 일치했다.
RAG View는 두 번 모두 미존재이며 신규 RAG 역할도 없다.

인증·HBA·기존 Docker 볼륨, SQL Validator·Executor, Python RAG 로더,
17G 동결 데이터와 Bootstrap/Batch에 대한 작업은 수행하지 않았다.

## 권한 설계와 남은 단계

이 View는 원본 문서 전체와 본문을 노출한다. 향후 RAG Reader에는 DB CONNECT와
`ops` USAGE를 전제로 **이 View의 SELECT만** 허용하고 원본 테이블 권한은 부여하지 않는다.

`security_invoker = false`는 원본 테이블 접근을 View 소유자 권한으로 검사한다.
향후 적용 계정과 소유자의 원본 SELECT 권한을 확인하고, Reader를 소유자와 분리한다.
이 단순 View는 자동 갱신 가능하므로 SELECT 전용 ACL이 읽기 전용 사용의 조건이다.
PUBLIC·역할 상속·기본 ACL·소유자 역할 멤버십을 포함해 DML 권한 유입을 점검해야 한다.
RAG Reader 역할 생성·권한 부여·접속 검증과 Python 로더 구현은 다음 단계다.
[PostgreSQL 16 CREATE VIEW](https://www.postgresql.org/docs/16/sql-createview.html),
[PostgreSQL 16 Privileges](https://www.postgresql.org/docs/16/ddl-priv.html)

## 변경 파일

- `db/schema.sql`
- `db/migrations/20261112_01_add_rag_knowledge_documents_view.sql`
- `db/migrations/README.md`
- `CURRENT_STATUS.md`
- `docs/PROJECT_CONTEXT_FOR_CHATGPT.md`
- `docs/RAG_KNOWLEDGE_VIEW_6-2A-2.md`

수정 전 사본·기존 파일 해시, 임시 검증 도구와 실행 JSON은
`[검증 당시 로컬 경로]` 및
`[검증 당시 로컬 경로]`, `[검증 당시 로컬 경로]`에 있다.
이 경로는 임시 작업 증빙이며 운영 RAG 수집 대상에서 제외한다.
