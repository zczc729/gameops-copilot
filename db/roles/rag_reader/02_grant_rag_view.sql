-- 실행기가 누락 시에만 실행한다. 다른 Reader 및 PUBLIC ACL을 변경하지 않는다.
GRANT CONNECT ON DATABASE gameops TO gameops_rag_reader;
GRANT USAGE ON SCHEMA ops TO gameops_rag_reader;
GRANT SELECT ON TABLE ops.v_rag_knowledge_documents TO gameops_rag_reader;
