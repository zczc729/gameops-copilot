-- Existing databases only. Run against an explicitly reviewed target.
-- psql -X -v ON_ERROR_STOP=1 -d <explicit-target> -f <this-file>
-- Future RAG Reader: SELECT on this view only, no base-table privileges.
BEGIN;

SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

CREATE OR REPLACE VIEW ops.v_rag_knowledge_documents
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

COMMENT ON VIEW ops.v_rag_knowledge_documents IS
'RAG 운영 문서 조회용. 전체 문서의 본문·출처·NULL 메타데이터를 보존한다. 향후 RAG Reader에는 이 뷰의 SELECT만 허용하고 원본 테이블 권한은 부여하지 않는다.';

COMMIT;
