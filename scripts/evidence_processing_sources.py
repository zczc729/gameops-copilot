"""Recover Evaluation A evidence from authenticated readers and archived fingerprints."""

import hashlib
import json

from contextlib import ExitStack
from dataclasses import asdict, replace

from sqlalchemy import text

from src.agent.answer_context import (
    build_sql_result_payload,
    format_selected_rag_evidence,
    format_selected_sql_evidence,
)
from src.rag.loader import load_knowledge_documents
from src.rag.reader_engine import create_rag_reader_engine
from src.sql_tool.reader_engine import create_sql_reader_engine
from src.sql_tool.sql_executor import execute_read_query, limit_result_bytes


def sha(value):
    if isinstance(value, str):
        value = value.encode("utf-8")
    return hashlib.sha256(value).hexdigest()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str, allow_nan=False)


def sql_fingerprint(result):
    data = asdict(result)
    del data["executed_sql"]
    return sha(canonical(data))


def value_types(columns, rows):
    return {column: sorted({type(row[column]).__name__ for row in rows}) for column in columns}


def legacy_evidence(entry):
    """Read the stored display payload without converting its serialized values."""
    context = entry["context"]
    sql_text, separator, rag_tail = context.partition("\n\n[RAG Evidence]\n")
    if context.startswith("[RAG Evidence]\n"):
        sql_text, rag_text = "", context
    else:
        rag_text = "[RAG Evidence]\n" + rag_tail if separator else ""

    sql_meta = entry["metadata"]["sql"]
    rag_meta = entry["metadata"]["rag"]
    payload = None
    if sql_meta["context_status"] == "success":
        payload = json.loads(sql_text.split("\n\nResult:\n", 1)[1])
        if (
            payload["included_row_count"] != len(payload["rows"])
            or payload["included_row_count"] != sql_meta["context_included_row_count"]
            or payload["original_row_count"] != sql_meta["executor_row_count"]
            or payload["truncated"] is not sql_meta["executor_truncated"]
            or payload["context_truncated"] is not sql_meta["context_truncated"]
            or format_selected_sql_evidence(sql_meta["validated_query"], payload) != sql_text
        ):
            raise ValueError("Stored SQL Context and metadata disagree.")

    originals = rag_meta["documents"]
    included = sum(item["included"] for item in originals)
    if rag_meta["context_status"] is not None and (
        len(originals) != rag_meta["retrieved_count"]
        or included != rag_meta["included_count"]
        or any(item["included"] != (i < included) for i, item in enumerate(originals))
    ):
        raise ValueError("Stored RAG counts or document order disagree.")

    return sql_text, payload, rag_text


def replay_sql(engine, metadata, legacy_sql, payload):
    """Check the full Executor fingerprint and compare the delivered prefix byte for byte."""
    executed_sql = metadata["validated_query"]
    result = execute_read_query(engine, executed_sql)
    limit = metadata["executor_row_limit"]
    if len(result.rows) > limit:
        result = replace(result, rows=result.rows[:limit], truncated=True)
    result = limit_result_bytes(result, metadata["executor_byte_limit"])

    observed = {
        "executed_sql": result.executed_sql,
        "columns": result.columns,
        "executor_row_count": len(result.rows),
        "executor_truncated": result.truncated,
        "result_sha256": sql_fingerprint(result),
        "python_cell_types": value_types(result.columns, result.rows),
    }
    expected = {
        "executed_sql": executed_sql,
        "executor_row_count": metadata["executor_row_count"],
        "executor_truncated": metadata["executor_truncated"],
        "result_sha256": metadata["result_sha256"],
    }
    if payload is not None:
        expected["columns"] = payload["columns"]
        prefix = build_sql_result_payload(result, min(len(result.rows), len(payload["rows"])))
        prefix_matches = format_selected_sql_evidence(executed_sql, prefix) == legacy_sql
        observed["legacy_prefix_match"] = prefix_matches
        observed["legacy_json_cell_types"] = value_types(payload["columns"], payload["rows"])
        observed["serialized_string_columns_with_non_string_db_types"] = [
            column
            for column, types in value_types(result.columns, prefix["rows"]).items()
            if "str" in observed["legacy_json_cell_types"][column]
            and any(kind not in ("str", "NoneType") for kind in types)
        ] if prefix_matches else []
    else:
        prefix_matches = True
        observed["legacy_prefix_match"] = None

    observed["verified"] = prefix_matches and all(observed[k] == v for k, v in expected.items())
    if observed["verified"]:
        observed["rows"] = result.rows
    else:
        observed["mismatching_fields"] = [
            key for key, value in expected.items() if observed[key] != value
        ] + ([] if prefix_matches else ["legacy_sql_prefix"])
    return result, observed


def verify_document(document, record, snapshot_record):
    """Use current native values only when their archived metadata and body both agree."""
    snapshot_metadata = {
        "document_id": document.source_id,
        "source_key": document.source_key,
        "title": document.title,
        "created_at": document.created_at.isoformat(),
        **document.metadata,
    }
    if snapshot_metadata["effective_at"] is not None:
        snapshot_metadata["effective_at"] = snapshot_metadata["effective_at"].isoformat()
    current = {
        key: value for key, value in asdict(document).items() if key != "content"
    }
    current["content_sha256"] = sha(document.content)
    captured = {key: value for key, value in record.items() if key != "included"}
    return (
        canonical(current) == canonical(captured)
        and current["content_sha256"] == snapshot_record["content_sha256"]
        and sha(canonical(snapshot_metadata)) == snapshot_record["metadata_sha256"]
    )


def reader_identity(engine, snapshot):
    source = snapshot["source"]
    if engine.url.port != source["port"]:
        raise ValueError(f"Expected official evaluation port {source['port']}.")
    with engine.connect() as connection:
        identity = dict(connection.execute(text(
            "SELECT current_user AS role, current_database() AS database, "
            "current_setting('TimeZone') AS timezone, "
            "current_setting('transaction_read_only') AS transaction_read_only, "
            "current_setting('server_version_num') AS server_version_num"
        )).mappings().one())
    for key in ("database", "timezone", "server_version_num", "transaction_read_only"):
        if identity[key] != source[key]:
            raise RuntimeError(f"Official evaluation reader mismatch for {key}.")
    return {"host": engine.url.host, "port": engine.url.port, **identity}


def verify_sources(entries, snapshot):
    """Return typed states only where every requested source has verified provenance."""
    with ExitStack() as resources:
        sql = create_sql_reader_engine()
        resources.callback(sql.dispose)
        rag = create_rag_reader_engine()
        resources.callback(rag.dispose)
        identities = {"sql": reader_identity(sql, snapshot), "rag": reader_identity(rag, snapshot)}
        documents = {doc.source_id: doc for doc in load_knowledge_documents(rag)}
        snapshot_documents = {
            doc["document_id"]: doc for doc in snapshot["rag"]["documents"]
        }
        return identities, [verify_question(entry, sql, documents, snapshot_documents) for entry in entries]


def verify_question(entry, engine, documents, snapshot_documents):
    metadata = entry["metadata"]
    sql, rag = metadata["sql"], metadata["rag"]
    sql_text, payload, rag_text = legacy_evidence(entry)
    state = {"question": entry["question"], "route": entry["route"], "rag_documents": []}
    errors = []
    sql_audit = {"verified": True, "status": sql["context_status"], "source": sql["evidence_source"]}
    if entry["route"] in ("sql", "both"):
        state.update(sql_generation_status=sql["generation_status"],
                     sql_execution_status=sql["execution_status"])
    if sql["execution_status"] == "success":
        try:
            result, observed = replay_sql(engine, sql, sql_text, payload)
            sql_audit.update(observed)
            if observed["verified"]:
                state["sql_result"] = result
            else:
                errors.append("sql_replay_mismatch")
        except (ValueError, RuntimeError) as exc:
            sql_audit.update(verified=False, error=f"{type(exc).__name__}: {exc}")
            errors.append("sql_replay_error")

    document_audits = []
    for record in rag["documents"]:
        document_id = record["source_id"]
        document = documents.get(document_id)
        reference = snapshot_documents.get(document_id)
        is_database = record["source_type"] == "knowledge_document"
        verified = (
            is_database and document is not None and reference is not None
            and verify_document(document, record, reference)
        )
        document_audit = {**record, "verified": verified}
        if verified:
            state["rag_documents"].append(document)
            document_audit.update(
                content=document.content,
                snapshot_metadata_sha256=reference["metadata_sha256"],
                python_metadata_types={key: type(value).__name__ for key, value in document.metadata.items()},
                python_created_at_type=type(document.created_at).__name__,
            )
        else:
            reason = "rag_database_document_mismatch" if is_database else "rag_fixture_typed_source_unavailable"
            document_audit["reason"] = reason
            errors.append(reason)
        document_audits.append(document_audit)

    rag_prefix_matches = None
    if rag["context_status"] == "success" and all(
        doc["verified"] for doc in document_audits if doc["included"]
    ):
        rag_prefix_matches = format_selected_rag_evidence(
            state["rag_documents"][:rag["included_count"]], rag["retrieved_count"]
        ) == rag_text
        if not rag_prefix_matches:
            errors.append("rag_legacy_prefix_mismatch")

    audit = {
        "question_id": entry["question_id"],
        "evidence_origin": metadata["evidence_origin"],
        "fixture_types": metadata["fixture_types"],
        "legacy_context_sha256": sha(entry["context"]),
        "sql": sql_audit,
        "rag": {"status": rag["context_status"], "documents": document_audits,
                "legacy_prefix_match": rag_prefix_matches},
        "source_verified": not errors,
        "source_errors": sorted(set(errors)),
        "original_counts": {"sql_rows": sql["executor_row_count"], "rag_documents": rag["retrieved_count"]},
        "legacy_counts": {"sql_rows": sql["context_included_row_count"], "rag_documents": rag["included_count"]},
        "legacy_executor_truncated": sql["executor_truncated"],
        "legacy_context_truncated": {"sql": sql["context_truncated"], "rag": rag["context_truncated"]},
    }
    return (None if errors else state), audit
