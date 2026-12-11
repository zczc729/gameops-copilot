"""Read-only verification of the Phase 6 evaluation environment."""

import ast
from collections import Counter
from dataclasses import asdict
from hashlib import sha256
import inspect
import json
import os
from pathlib import Path
import subprocess
import time
from unittest.mock import patch
from urllib.parse import urlsplit

import httpx
import numpy as np
import psycopg
from psycopg import sql
from sqlalchemy import text

from src.agent import answer, answer_node, context_budget, rag_node, router
from src.agent import sql_generation_node, text_to_sql
from src.agent.prompts import answer as answer_prompt, router as router_prompt
from src.agent.prompts import text_to_sql as sql_prompt
from src.agent.schema_context import get_schema_context
from src.rag.loader import load_knowledge_documents
from src.sql_tool import sql_executor

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/evaluation"
DATASET = DATA / "end_to_end_questions_v1.json"
VALIDATION = DATA / "end_to_end_questions_v1_validation.json"
DATA_HASH = "bd092b335825cf110de51315ddc8dd1dad5d3f797cc87bde470aff35b78f83f2"
VALIDATION_HASH = "6b2fea21e1bedbb3b2749f2a82559d56f6dbef1834388f87a123c5bb0c309319"
QUESTION_IDS = tuple(f"E2E1_{i:03d}" for i in range(1, 31))
SNAPSHOT_ID = "gameops-eval-5433-20261127T170148+0900"
MANIFEST = ROOT / f"reports/final/{SNAPSHOT_ID}.manifest.json"
ENDPOINT = ("127.0.0.1", 5433, "gameops")
MODEL = "gemma4:e4b"
MODEL_DIGEST = "eb2177adf7646d15faead94fdad6d3e170dc8015653418a3b7d5d52a6380be5b"
CONTEXT_WINDOW = 8192
INPUT_BUDGET = 6080


class IntegrityError(RuntimeError):
    """A required environment contract could not be verified."""


def require(condition, message):
    if not condition:
        raise IntegrityError(message)


def digest(data):
    return sha256(data if isinstance(data, bytes) else data.encode("utf-8")).hexdigest()


def load_hashed(path, expected):
    raw = path.read_bytes()
    require(digest(raw) == expected, f"SHA-256 mismatch: {path.name}")
    return json.loads(raw)


def load_contracts():
    questions = load_hashed(DATASET, DATA_HASH)
    validation = load_hashed(VALIDATION, VALIDATION_HASH)
    require(tuple(q["question_id"] for q in questions) == QUESTION_IDS,
            "Unexpected dataset question IDs or order.")
    require(
        Counter(q["expected_route"] for q in questions) == {"sql": 10, "rag": 10, "both": 10}
        and Counter(q["answerability"] for q in questions) == {"full": 18, "partial": 8, "none": 4}
        and sum(q["expected_sql_result"] is not None for q in questions) == 17
        and sum((q["expected_sql_contract"] or {}).get("expected_generation_status") == "rejected"
                for q in questions) == 3
        and sum(bool(q["expected_rag_sources"] and q["expected_rag_sources"]["sources"])
                for q in questions) == 17
        and sum(q["expected_rag_sources"] is not None and not q["expected_rag_sources"]["sources"]
                for q in questions) == 3,
        "Unexpected Stage 6-1 dataset distribution.",
    )
    require(validation["dataset"]["sha256"] == DATA_HASH, "Validation dataset reference mismatch.")
    db = validation["database"]
    manifest = load_hashed(MANIFEST, db["manifest_sha256"])
    source = manifest["source"]
    require(
        manifest["snapshot_id"] == db["snapshot_id"] == manifest["backup"]["snapshot_id"] == SNAPSHOT_ID
        and manifest["backup"]["sha256"] == db["dump_sha256"]
        and (source["host"], source["port"], source["database"]) == ENDPOINT
        and all(manifest["data_validation"][key] == values for key, values in db["fingerprints"].items())
        and {key: len(manifest["data_validation"][key]) for key in ("tables", "views", "sequences")}
        == {"tables": 24, "views": 7, "sequences": 19}
        and manifest["rag"]["documents"] == validation["rag_ground_truth"]["documents"],
        "Snapshot manifest and Phase 6-1 reference differ.",
    )
    return questions, validation, manifest


def _call_arguments(function, target):
    calls = [
        call for call in ast.walk(ast.parse(inspect.getsource(function)))
        if isinstance(call, ast.Call) and ast.unparse(call.func) == target
    ]
    require(len(calls) == 1, f"Cannot inspect production call {function.__name__}.{target}.")
    return calls[0]


def _keyword(call, name):
    return ast.literal_eval(next(item.value for item in call.keywords if item.arg == name))


def operational_settings():
    """Read literal call options and defaults from the production entry points."""
    from src.rag import model_loader, reranker, retriever, service_factory

    def default(function, name):
        return inspect.signature(function).parameters[name].default

    generation = {}
    for stage, function, version, prompt in (
        ("router", router.classify_route, router_prompt.DEFAULT_PROMPT_VERSION,
         router_prompt.get_router_prompt()),
        ("text_to_sql", text_to_sql.generate_sql, sql_prompt.DEFAULT_PROMPT_VERSION,
         sql_prompt.get_text_to_sql_prompt(get_schema_context())),
        ("answer", answer.generate_answer, answer_prompt.DEFAULT_PROMPT_VERSION,
         answer_prompt.get_answer_prompt()),
    ):
        call = _call_arguments(function, "client.chat.completions.create")
        generation[stage] = {
            "model": default(function, "model"),
            "prompt_version": default(function, "prompt_version"),
            "registry_default": version,
            "system_prompt_sha256": digest(prompt),
            "temperature": _keyword(call, "temperature"),
            "reasoning_effort": _keyword(call, "reasoning_effort"),
            "max_tokens": (answer.MAX_ANSWER_OUTPUT_TOKENS if stage == "answer"
                           else _keyword(call, "max_tokens")),
        }

    embedding = _call_arguments(model_loader.create_bge_m3_model, "SentenceTransformer")
    ranking = _call_arguments(model_loader.create_reranker_model, "CrossEncoder")
    query_encoding = _call_arguments(retriever.retrieve_documents, "embedding_model.encode_query")
    prediction = _call_arguments(reranker.rerank_documents, "model.predict")
    retrieval = {
        "embedding_model": ast.literal_eval(embedding.args[0]),
        "reranker_model": ast.literal_eval(ranking.args[0]),
        "reranker_prompt_name": _keyword(ranking, "default_prompt_name"),
        "top_k": _keyword(_call_arguments(rag_node.rag_node, "rag_service.search"), "top_k"),
        "normalize_query_embeddings": _keyword(query_encoding, "normalize_embeddings"),
        "query_embedding_batch_size": _keyword(query_encoding, "batch_size"),
        "reranker_batch_size": _keyword(prediction, "batch_size"),
        "device": default(service_factory.create_rag_search_service, "device"),
        "document_embedding_batch_size": default(service_factory.create_rag_search_service, "batch_size"),
        "dense_scoring": "dot product of normalized embeddings",
    }
    context_call = _call_arguments(answer_node.answer_node, "fit_answer_evidence_budget")
    _call_arguments(answer_node.answer_node, "render_answer_with_provenance")
    settings = {
        "generation": generation,
        "retrieval": retrieval,
        "answer_context": "legacy" if _keyword(context_call, "legacy_context") else "other",
        "provenance": "enabled",
        "required_context_window": CONTEXT_WINDOW,
        "input_budget": context_budget.calculate_input_token_budget(CONTEXT_WINDOW),
        "sql_executor": {
            "max_rows": sql_executor.MAX_ROWS,
            "max_result_bytes": sql_executor.MAX_RESULT_BYTES,
            "local_settings": [
                ast.literal_eval(node.args[0]) for node in ast.walk(
                    ast.parse(inspect.getsource(sql_executor.execute_read_query)))
                if isinstance(node, ast.Call) and ast.unparse(node.func) == "text"
            ],
        },
    }

    differences = {}
    for stage, version, max_tokens in (("router", "v1", 512), ("text_to_sql", "v2", 1024),
                                        ("answer", "v2", 2048)):
        for key, wanted in {"model": MODEL, "prompt_version": version, "registry_default": version,
                            "max_tokens": max_tokens, "temperature": 0, "reasoning_effort": "none"}.items():
            if generation[stage][key] != wanted:
                differences[f"{stage}.{key}"] = {"expected": wanted, "actual": generation[stage][key]}
    for key, wanted in {"embedding_model": "BAAI/bge-m3", "reranker_model": "Qwen/Qwen3-Reranker-0.6B",
                        "top_k": 3}.items():
        if retrieval[key] != wanted:
            differences[key] = {"expected": wanted, "actual": retrieval[key]}
    for key, wanted in {"answer_context": "legacy", "input_budget": INPUT_BUDGET}.items():
        if settings[key] != wanted:
            differences[key] = {"expected": wanted, "actual": settings[key]}
    if default(sql_generation_node.sql_generation_node, "model") != MODEL:
        differences["sql_node.model"] = {"expected": MODEL, "actual": default(sql_generation_node.sql_generation_node, "model")}
    if default(sql_generation_node.sql_generation_node, "prompt_version") != "v2":
        differences["sql_node.prompt_version"] = {"expected": "v2", "actual": default(sql_generation_node.sql_generation_node, "prompt_version")}
    if default(answer_node.answer_node, "model") != MODEL:
        differences["answer_node.model"] = {"expected": MODEL, "actual": default(answer_node.answer_node, "model")}
    return settings, differences


def error_record(error):
    """Keep actionable diagnostics without serializing DSNs, driver SQL or API headers."""
    cause = error
    safe_detail = str(error) if isinstance(error, (ValueError, IntegrityError, sql_executor.SQLExecutionError)) else None
    sqlstate = None
    api_status = None
    infrastructure = isinstance(error, IntegrityError)
    while cause is not None:
        orig = getattr(cause, "orig", None)
        driver = orig if isinstance(orig, psycopg.Error) else cause
        if isinstance(driver, psycopg.Error):
            sqlstate = driver.sqlstate
            safe_detail = driver.diag.message_primary or type(driver).__name__
            infrastructure |= (sqlstate is None or sqlstate.startswith(("08", "28"))
                               or sqlstate in {"42501", "57P01", "57P02", "57P03", "3D000"})
        api_status = getattr(cause, "status_code", None) or api_status
        infrastructure |= bool(getattr(cause, "connection_invalidated", False))
        infrastructure |= isinstance(cause, IntegrityError) or api_status in (401, 403, 404)
        cause = cause.__cause__
    return {"type": type(error).__name__, "message": safe_detail, "sqlstate": sqlstate,
            "http_status": api_status, "environment_error": infrastructure}


def _qualified(name):
    return sql.Identifier(*name.split("."))


def _named_object(selects):
    items = [sql.SQL("SELECT {} AS name, ({}) AS value").format(sql.Literal(name), query)
             for name, query in selects.items()]
    return sql.SQL("(SELECT jsonb_object_agg(name, value) FROM ({}) v)").format(
        sql.SQL(" UNION ALL ").join(items))


def _snapshot_query(manifest):
    data = manifest["data_validation"]
    sections = {}
    for kind in ("tables", "views"):
        sections[kind] = _named_object({
            name: sql.SQL("""
                SELECT jsonb_build_object('row_count', count(*), 'sha256',
                    encode(sha256(convert_to(coalesce(string_agg(row_json, chr(10)
                       ORDER BY row_json COLLATE "C"), ''), 'UTF8')), 'hex'))
                FROM (SELECT to_jsonb(t)::text AS row_json FROM {} t) rows
            """).format(_qualified(name))
            for name in data[kind]
        })
    sections["sequences"] = _named_object({
        name: sql.SQL("SELECT jsonb_build_object('last_value', last_value, 'is_called', is_called) FROM {}")
        .format(_qualified(name)) for name in data["sequences"]
    })
    return sql.SQL("""
        SELECT jsonb_build_object(
          'system_identifier', (SELECT system_identifier::text FROM pg_control_system()),
          'role', current_user, 'database', current_database(),
          'version', current_setting('server_version'), 'timezone', current_setting('TimeZone'),
          'read_only', current_setting('transaction_read_only'),
          'postmaster_started_at', extract(epoch FROM pg_postmaster_start_time())::text,
          'database_oid', (SELECT oid::bigint FROM pg_database WHERE datname = current_database()),
          'inventory', (SELECT jsonb_object_agg(kind, names) FROM (
            SELECT relkind AS kind, jsonb_agg(nspname || '.' || relname
                                               ORDER BY (nspname || '.' || relname) COLLATE "C") AS names
            FROM pg_class JOIN pg_namespace ON pg_namespace.oid = relnamespace
            WHERE nspname IN ('evaluation', 'ops', 'simulation') AND relkind IN ('r', 'p', 'v', 'm', 'S')
            GROUP BY relkind
          ) AS inventory),
          'tables', {}, 'views', {}, 'sequences', {}
        )
    """).format(sections["tables"], sections["views"], sections["sequences"])


def _read_snapshot(manifest):
    """Use an explicit read-only audit session, with a local Docker fallback."""
    query = _snapshot_query(manifest)
    password = os.environ.get("GAMEOPS_EVAL_AUDIT_PASSWORD")
    if password is not None:
        with psycopg.connect(host=ENDPOINT[0], hostaddr=ENDPOINT[0], port=ENDPOINT[1], dbname=ENDPOINT[2],
                             user=manifest["source"]["owner_role"], password=password,
                             connect_timeout=4,
                             options="-c default_transaction_read_only=on -c statement_timeout=10000") as conn:
            with conn.cursor() as cursor:
                cursor.execute(query)
                return cursor.fetchone()[0], "tcp_read_only_audit"

    source = manifest["source"]
    # The password remains inside the official container. Do not read Docker's Env metadata.
    try:
        container = subprocess.run(
            ["docker", "inspect", "--format", "{{.Id}}", source["container"]],
            check=True, capture_output=True, text=True, timeout=8,
        ).stdout.strip()
        require(container == source["source_container_id"], "Official PostgreSQL container ID mismatch.")
        result = subprocess.run(
            ["docker", "exec", "-i", container, "sh", "-c",
             'PGPASSWORD="$POSTGRES_PASSWORD" PGOPTIONS="-c default_transaction_read_only=on -c statement_timeout=10000" '
             'exec psql -XqAtw -v ON_ERROR_STOP=1 -U "$1" -d "$2"',
             "snapshot-audit", source["owner_role"], ENDPOINT[2]],
            input=query.as_string() + ";\n", capture_output=True, text=True, check=True, timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise IntegrityError(
            f"Official PostgreSQL Docker audit unavailable ({type(error).__name__}). "
            "Use the verified local container or supply GAMEOPS_EVAL_AUDIT_PASSWORD for read-only TCP audit."
        ) from None
    return json.loads(result.stdout), "official_container_read_only_audit"


def verify_snapshot(manifest):
    snapshot, access = _read_snapshot(manifest)
    source = manifest["source"]
    require(snapshot["system_identifier"] == source["system_identifier"]
            and snapshot["database"] == ENDPOINT[2] and snapshot["role"] == source["owner_role"]
            and snapshot["version"] == source["server_version"]
            and snapshot["timezone"] == source["timezone"] and snapshot["read_only"] == "on",
            "Official PostgreSQL snapshot identity, server version or read-only/KST session mismatch.")
    expected = manifest["data_validation"]
    inventory = {code: sorted(expected[key]) for code, key in (("r", "tables"), ("v", "views"), ("S", "sequences"))}
    require(snapshot["inventory"] == inventory, "Official PostgreSQL tables/views/sequences inventory mismatch.")
    mismatches = {key: sorted(name for name in expected[key] if snapshot[key].get(name) != expected[key][name])
                  for key in ("tables", "views", "sequences")}
    require(not any(mismatches.values()), f"Official PostgreSQL fingerprint mismatch: {mismatches}.")
    return {"snapshot_id": SNAPSHOT_ID, "endpoint": dict(zip(("host", "port", "database"), ENDPOINT)),
            "audit_access": access, **snapshot}


def verify_reader(engine, kind, snapshot, manifest):
    role = f"gameops_{kind}_reader"
    require(engine.url.host in ("127.0.0.1", "localhost")
            and (engine.url.port, engine.url.database, engine.url.username) == (*ENDPOINT[1:], role),
            f"{kind} Reader does not target the official endpoint and role.")
    with engine.connect() as conn:
        session = dict(conn.execute(text("""
            SELECT current_user AS role, session_user AS session_role, current_database() AS database,
                   current_setting('transaction_read_only') AS read_only,
                   current_setting('default_transaction_read_only') AS default_read_only,
                   current_setting('TimeZone') AS timezone,
                   current_setting('server_version') AS version,
                   extract(epoch FROM pg_postmaster_start_time())::text AS postmaster_started_at,
                   (SELECT oid::bigint FROM pg_database WHERE datname = current_database()) AS database_oid,
                   rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls AS elevated,
                   EXISTS (SELECT 1 FROM pg_auth_members WHERE member = pg_roles.oid) AS role_membership
            FROM pg_roles WHERE rolname = current_user
        """)).mappings().one())
        expected = {key: snapshot[key] for key in (
            "database", "timezone", "version", "database_oid", "postmaster_started_at"
        )}
        expected.update(role=role, session_role=role, read_only="on", default_read_only="on",
                        elevated=False, role_membership=False)
        differences = {key: {"expected": value, "actual": session[key]}
                       for key, value in expected.items() if session[key] != value}
        require(not differences, f"{kind} Reader identity, permissions or KST session mismatch: {differences}.")
        relations = manifest["data_validation"]["views"] | manifest["data_validation"]["tables"]
        allowed = {name for name in manifest["data_validation"]["views"]
                   if (name == "ops.v_rag_knowledge_documents") == (kind == "rag")}
        grants = {row["name"]: (row["read"], row["write"]) for row in conn.execute(text("""
            SELECT n.nspname || '.' || c.relname AS name,
                   has_any_column_privilege(current_user, c.oid, 'SELECT') AS read,
                   has_table_privilege(current_user, c.oid, 'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER')
                       OR has_any_column_privilege(current_user, c.oid, 'INSERT,UPDATE') AS write
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE (n.nspname || '.' || c.relname) = ANY(CAST(:names AS text[]))
        """), {"names": list(relations)}).mappings()}
    require(grants == {name: (name in allowed, False) for name in relations},
            f"{kind} Reader relation privileges differ from the official contract.")
    return {**session, "allowed_views": sorted(allowed)}


def corpus_fingerprints(documents, manifest):
    keys = ("document_type", "effective_at", "game_version_id", "platform", "stage_id")
    actual = []
    for document in sorted(documents, key=lambda doc: doc.source_id):
        metadata = {key: document.metadata[key] for key in keys}
        if metadata["effective_at"] is not None:
            metadata["effective_at"] = metadata["effective_at"].isoformat()
        metadata.update(document_id=document.source_id, source_key=document.source_key,
                        title=document.title, created_at=document.created_at.isoformat())
        require(document.source_type == "knowledge_document" and set(document.metadata) == set(keys),
                "Operating RAG document type or metadata fields differ.")
        actual.append({**metadata, "content_sha256": digest(document.content),
                       "metadata_sha256": digest(json.dumps(metadata, ensure_ascii=False,
                                                           sort_keys=True, separators=(",", ":")))})
    require(len(actual) == 6 and actual == manifest["rag"]["documents"],
            "Operating RAG corpus mismatch (source keys, body or metadata).")
    return actual


def verify_corpus(engine, manifest):
    return corpus_fingerprints(load_knowledge_documents(engine), manifest)


def verify_index(service, manifest, baseline=None):
    corpus_fingerprints(service.documents, manifest)
    vectors = service.document_vectors
    require(vectors.ndim == 2 and vectors.shape == (6, 1024) and np.isfinite(vectors).all()
            and np.allclose(np.linalg.norm(vectors, axis=1), 1, atol=1e-4),
            "Operating RAG index has invalid document vectors.")
    info = {"source_keys_in_index_order": [doc.source_key for doc in service.documents],
            "shape": list(vectors.shape), "dtype": str(vectors.dtype),
            "vectors_sha256": digest(vectors.tobytes())}
    require(baseline is None or all(baseline[key] == value for key, value in info.items()),
            "Operating RAG index changed during the run.")
    return info


def build_rag_index(engine, manifest):
    from src.rag import service_factory

    embed_documents = service_factory.embed_documents
    embedding_records = []

    def embed_once(*, documents, embedding_model, batch_size):
        require(not embedding_records, "RAG factory attempted more than one document embedding.")
        corpus_fingerprints(documents, manifest)
        vectors = embed_documents(documents, embedding_model, batch_size)
        embedding_records.append({
            "source_keys_in_index_order": [doc.source_key for doc in documents],
            "vectors_sha256": digest(vectors.tobytes()),
        })
        return vectors

    started = time.perf_counter()
    with patch.object(service_factory, "embed_documents", embed_once):
        service = service_factory.create_rag_search_service(engine)
    index = verify_index(service, manifest)
    require(len(embedding_records) == 1 and all(index[key] == value for key, value in embedding_records[0].items()),
            "Cannot link the operating RAG index to the verified document embedding inputs.")
    embedding = service.embedding_model[0].auto_model.config
    reranker = service.reranker_model.model.config
    models = {key: {"model_name_or_path": model._name_or_path,
                    "resolved_revision": getattr(model, "_commit_hash", None)}
              for key, model in (("embedding", embedding), ("reranker", reranker))}
    return service, {**index, "models": models, "initialization_seconds": time.perf_counter() - started,
                     "document_embedding_calls": len(embedding_records)}


def runtime_url():
    value = os.environ.get("GAMEOPS_OLLAMA_BASE_URL", "http://localhost:11434/v1").rstrip("/")
    url = urlsplit(value)
    require(url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}
            and not (url.username or url.password or url.query or url.fragment)
            and url.path == "/v1", "Expected a loopback Ollama HTTP /v1 URL.")
    return value


def read_runtime(client, tokenizer, observed):
    for name in ("model_digest", "runner", "tokenizer_digest", "manifest_sha256", "vocab_size", "renderer"):
        observed.setdefault("tokenizer", {})[name] = getattr(tokenizer, name)
    require(tokenizer.model_digest == MODEL_DIGEST, "Installed Gemma tokenizer/model digest differs from the baseline.")
    version = client.get("/api/version")
    version.raise_for_status()
    reported_version = version.json().get("version")
    observed["server_version"] = reported_version
    supported_versions = context_budget.SUPPORTED_OLLAMA_VERSIONS
    require(reported_version in supported_versions,
            f"Expected Ollama from {supported_versions}, observed {reported_version!r}.")
    runtime = context_budget.verify_answer_runtime(client, tokenizer)
    require(runtime.server_version == reported_version, "Ollama version changed during E2E preflight.")
    observed.update(asdict(runtime))
    require(runtime.context_window == CONTEXT_WINDOW,
            f"Expected {CONTEXT_WINDOW} runtime context tokens, observed {runtime.context_window}.")
    return observed
