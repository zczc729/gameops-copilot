-- SQL Reader와 동일한 읽기 기본값 및 timeout. 새 연결 시 적용된다.
ALTER ROLE gameops_rag_reader IN DATABASE gameops SET default_transaction_read_only = on;
ALTER ROLE gameops_rag_reader IN DATABASE gameops SET statement_timeout = '5s';
ALTER ROLE gameops_rag_reader IN DATABASE gameops SET lock_timeout = '2s';
ALTER ROLE gameops_rag_reader IN DATABASE gameops SET idle_in_transaction_session_timeout = '15s';
ALTER ROLE gameops_rag_reader IN DATABASE gameops SET search_path = ops;
