"""Deterministic checks and denominators for Phase 6 results."""

from collections import Counter
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import math
from statistics import mean, median

from markdown_it import MarkdownIt
from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError

from scripts.end_to_end_preflight import digest

SEMANTIC_FIELDS = [
    "decomposition_meaning", "sql_semantic_accuracy", "factual_accuracy", "faithfulness",
    "required_fact_coverage", "numerical_accuracy", "unit_accuracy", "citation_accuracy",
    "citation_coverage", "limitation_awareness", "partial_answer_quality", "abstention_accuracy",
    "hallucination", "forbidden_claim", "overall_pass",
]

# Phase 6-1 JSON serialized these native PostgreSQL values as strings.
DECIMAL_COLUMNS = {"avg_duration_seconds", "avg_total_krw", "shortest_seconds",
                   "avg_power_ratio", "longest_seconds"}
DATE_COLUMNS = {"started_day_kst", "ended_day_kst"}
TIMESTAMP_COLUMNS = {"occurred_at", "refund_completed_at"}


def _projection_keys(query, columns):
    if not query:
        return {}
    try:
        ast = parse_one(query, read="postgres")
    except SqlglotError:
        return {}
    if not isinstance(ast, exp.Select) or len(ast.expressions) != len(columns):
        return {}
    table = ast.args.get("from_")
    direct_table = table is not None and isinstance(table.this, exp.Table) and not ast.args.get("joins")
    mapped = {}
    for name, projection in zip(columns, ast.expressions):
        if projection.output_name != name or projection.is_star:
            continue
        expression = projection.unalias().copy()
        if direct_table and expression.find(exp.Subquery) is None:
            aliases = {table.this.alias_or_name, table.this.name}
            for column in expression.find_all(exp.Column):
                if column.table in aliases and (not column.db or column.db == table.this.db):
                    for key in ("table", "db", "catalog"):
                        column.set(key, None)
        mapped[name] = expression.sql(dialect="postgres")
    return mapped


def _column_map(expected, actual, gold_sql, executed_sql):
    result = {col: col for col in expected if col in actual}
    pending = [col for col in expected if col not in result]
    if not pending:
        return result
    gold = _projection_keys(gold_sql, expected)
    observed = _projection_keys(executed_sql, actual)
    for col in pending:
        expression = gold.get(col)
        matches = [candidate for candidate in actual
                   if candidate not in result.values() and observed.get(candidate) == expression]
        if expression is None or len(matches) != 1 or list(gold.values()).count(expression) != 1:
            return None
        result[col] = matches[0]
    return result


def _typed_value(value, column, *, gold):
    if value is None:
        return ("null",)
    if gold and isinstance(value, str):
        if column in DECIMAL_COLUMNS:
            value = Decimal(value)
        elif column in DATE_COLUMNS:
            value = date.fromisoformat(value)
        elif column in TIMESTAMP_COLUMNS:
            value = datetime.fromisoformat(value)
    if isinstance(value, datetime):
        if value.utcoffset() is not None:
            return ("timestamp_with_timezone", value.astimezone(timezone.utc))
        return ("timestamp_without_timezone", value)
    if isinstance(value, Decimal) and not value.is_finite():
        return ("decimal_special", str(value))
    if isinstance(value, float) and not math.isfinite(value):
        return ("float_special", str(value))
    return (type(value).__name__, value)


def compare_sql_result(expected, actual, contract, gold_sql):
    order_sensitive = contract["order_sensitive_result"]
    info = {"order_sensitive": order_sensitive, "expected_rows": len(expected["rows"]),
            "expected_truncated": expected["truncated"], "semantic_status": "pending"}
    if actual is None:
        return {**info, "status": "not_executed"}
    info.update(actual_rows=len(actual.rows), actual_truncated=actual.truncated)
    if len(expected["columns"]) != len(actual.columns):
        return {**info, "status": "mismatch", "reason": "column_count"}
    mapping = _column_map(expected["columns"], actual.columns, gold_sql, actual.executed_sql)
    if mapping is None:
        return {**info, "status": "review_required", "reason": "column_meaning_ambiguous"}
    info["column_mapping"] = mapping
    if actual.truncated != expected["truncated"]:
        return {**info, "status": "mismatch", "reason": "executor_truncation_contract"}
    if len(expected["rows"]) != len(actual.rows):
        return {**info, "status": "mismatch", "reason": "row_count"}
    try:
        gold_rows = [tuple(_typed_value(row[col], col, gold=True) for col in expected["columns"])
                     for row in expected["rows"]]
        actual_rows = [tuple(_typed_value(row[mapping[col]], col, gold=False) for col in expected["columns"])
                       for row in actual.rows]
        equal = gold_rows == actual_rows if order_sensitive else Counter(gold_rows) == Counter(actual_rows)
    except (InvalidOperation, KeyError, TypeError, ValueError):
        return {**info, "status": "review_required", "reason": "result_type_or_shape"}
    return {**info, "status": "match" if equal else "mismatch", "reason": None if equal else "rows"}


def source_metrics(required, keys):
    positions = {key: keys.index(key) + 1 if key in keys else None for key in required}
    hits = [rank for rank in positions.values() if rank is not None]
    return {"hit_count": len(hits), "required_count": len(required), "required_ranks": positions,
            "missing_keys": [key for key, rank in positions.items() if rank is None],
            "recall": len(hits) / len(required), "all": len(hits) == len(required),
            "mrr": 1 / min(hits) if hits else 0.0,
            "hit_at": {str(k): any(rank <= k for rank in hits) for k in (1, 3)}}


def _sql_ast(query):
    if query:
        try:
            return parse_one(query, read="postgres")
        except SqlglotError:
            return None
    return None


def _views(query):
    ast = _sql_ast(query)
    if ast is None:
        return []
    return list(dict.fromkeys(f"{table.db}.{table.name}" for table in ast.find_all(exp.Table)))


def evidence_scope(actual):
    evidence = actual["evidence"]["processed"]
    sql = actual["sql"]["result"]
    prepared = evidence.prepared if evidence else None
    sql_state = prepared.sql_evidence if prepared else None
    rag_state = prepared.rag_evidence if prepared else None
    payload = sql_state.payload if sql_state else None
    included_rows = len(payload["rows"]) if payload is not None else 0
    rag_documents = actual["rag"]["documents"]
    request_observed = actual["answer"]["request"] is not None
    return {
        "answer_request_observed": request_observed,
        "sql_status": sql_state.status if sql_state else None,
        "returned_rows": len(sql.rows) if sql is not None else None,
        "included_rows": included_rows if evidence and request_observed else None,
        "executor_truncated": sql.truncated if sql is not None else None,
        "context_truncated": included_rows < len(sql.rows) if sql is not None and evidence and request_observed else None,
        "rag_status": rag_state.status if rag_state else None,
        "retrieved_documents": len(rag_documents) if rag_documents is not None else None,
        "included_document_keys": [doc.source_key for doc in rag_state.documents] if rag_state and request_observed else None,
        "included_documents": len(rag_state.documents) if rag_state and request_observed else None,
        "rag_context_truncated": evidence.rag_completeness.context_truncated
        if evidence and evidence.rag_completeness and request_observed else None,
    }


def check_provenance(actual, scope):
    answer = actual["answer"]
    raw = answer["raw_answer"]
    final = answer["final_answer"]
    if raw is None or final is None:
        return {"status": "not_measured", "original_sha256": digest(raw) if raw is not None else None,
                "final_sha256": digest(final) if final is not None else None}
    # Parse the actual executed SQL independently of the renderer, and derive
    # counts from the real executor result and the retained evidence payload.
    result = actual["sql"]["result"]
    executed_views = _views(actual["sql"]["dispatched_sql"] or result.executed_sql) if result is not None else []
    provided_sql = scope["sql_status"] == "success"
    expected_views = executed_views if provided_sql else []
    prepared = actual["evidence"]["processed"].prepared
    provided_views = _views(prepared.sql_evidence.query) if provided_sql else []
    returned, included = scope["returned_rows"], scope["included_rows"]
    executor_cut = bool(provided_sql and scope["executor_truncated"])
    context_cut = bool(provided_sql and scope["context_truncated"])
    prefix = final.encode("utf-8").startswith(raw.encode("utf-8"))
    suffix = final[len(raw):] if prefix else ""
    heading = "## 시스템 확인 정보"
    sql_heading = "**SQL 조회 출처**"
    limits_heading = "**근거 제공 범위**"
    expected_limits = []
    if executor_cut:
        expected_limits.append("SQL Executor의 반환 제한으로 일부 조회 결과가 제외되었습니다.")
    if context_cut:
        expected_limits.append(f"답변 Context의 크기 제한으로 반환된 {returned}개 행 중 {included}개 행만 제공되었습니다.")
    elif executor_cut:
        expected_limits.append(f"Executor가 반환한 {returned}개 행이 모두 답변 생성에 제공되었습니다.")
    if heading in suffix:
        section = suffix[suffix.index(heading):]
        lines = [line for line in section.splitlines() if line]
    else:
        section = ""
        lines = []
    reported_views = [line[3:-1] for line in lines if line.startswith("- `") and line.endswith("`")]
    expected_lines = []
    if expected_views or expected_limits:
        expected_lines.append(heading)
        if expected_views:
            expected_lines += [sql_heading, *[f"- `{view}`" for view in expected_views]]
        if expected_limits:
            expected_lines += [limits_heading, *[f"- {line}" for line in expected_limits]]
    visible_heading = any(
        token.type == "heading_open" and token.level == 0 and token.map[0] >= len(raw.splitlines())
        and tokens[index + 1].content == "시스템 확인 정보"
        for tokens in [MarkdownIt("commonmark").parse(final)]
        for index, token in enumerate(tokens)
    ) if expected_lines else not suffix
    executor_text = "SQL Executor의 반환 제한으로 일부 조회 결과가 제외되었습니다."
    cut_matches = (
        any(line.startswith("- 답변 Context의 크기 제한으로 반환된 ") for line in lines) == context_cut
    )
    expected_counts = [line for line in expected_limits if line != executor_text]
    count_matches = all(f"- {line}" in lines for line in expected_counts) if expected_counts else None
    checks = {
        "raw_utf8_preserved": prefix, "view_display": reported_views == expected_views,
        "provided_views_match_executed": provided_views == expected_views,
        "executor_truncation_display": (f"- {executor_text}" in lines) == executor_cut,
        "context_truncation_display": cut_matches, "row_count_display": count_matches,
        "system_section_display": prefix and visible_heading and lines == expected_lines,
        "zero_row_view_display": reported_views == executed_views if provided_sql and returned == 0 else None,
        "no_view_when_sql_not_provided": not reported_views and sql_heading not in lines if not provided_sql else None,
        "no_additional_generation": actual["calls"]["provenance_generation"] == 0,
    }
    return {"status": "pass" if all(value is not False for value in checks.values()) else "fail",
            "original_sha256": digest(raw), "final_sha256": digest(final),
            "added_suffix": suffix if prefix else None, "system_section": section,
            "actual_executed_views": executed_views, "actually_provided_views": provided_views,
            "reported_views": reported_views, "expected_limitations": expected_limits, "checks": checks}


def evaluate_item(item, observation, validation):
    actual = observation["actual"]
    scope = evidence_scope(actual)
    actual["evidence"]["scope"] = scope
    query = actual["sql"]["result"]
    contract = item["expected_sql_contract"]
    expected = item["expected_sql_result"]
    rag_contract = item["expected_rag_sources"]
    required = [entry["source_key"] for entry in rag_contract["sources"]] if rag_contract is not None else []
    retrieved = [doc.source_key for doc in actual["rag"]["documents"] or []]
    included = scope["included_document_keys"] or []
    rag = {"status": "required_sources" if required else (
        "no_required_sources" if rag_contract is not None else "not_applicable"
    ), "required_keys": required}
    if required:
        rag.update(retrieval=source_metrics(required, retrieved), context=source_metrics(required, included),
                   answer_request_observed=scope["answer_request_observed"],
                   retrieved_then_omitted=[key for key in required if key in retrieved and key not in included]
                   if scope["answer_request_observed"] else [],
                   retrieved_without_answer_request=[key for key in required if key in retrieved]
                   if not scope["answer_request_observed"] else [])
    expects_rejection = bool(contract and contract["expected_generation_status"] == "rejected")
    special = {}
    item_id = item["question_id"]
    if item_id == "E2E1_002":
        special["result_match_does_not_establish_date_filter_semantics"] = True
    if item_id == "E2E1_009":
        gold = validation["sql_ground_truth"]["per_item"][item_id]
        generated = _sql_ast(query.executed_sql) if query else None
        special["export"] = {"gold_uncapped_rows": gold["uncapped_rows"],
                             "gold_executor_returned_rows": gold["returned_rows"],
                             "actual_query_has_outer_limit": bool(generated.args.get("limit")) if generated else None,
                             "actual_executor_truncated": scope["executor_truncated"],
                             "actual_returned_rows": scope["returned_rows"], "actual_included_rows": scope["included_rows"]}
    if item_id in {"E2E1_028", "E2E1_030"}:
        special["expected_unsupported_sql"] = expects_rejection
        special["required_rag_documents_available"] = bool(required)
    if item_id == "E2E1_029":
        generated = _sql_ast(actual["sql"]["generated_sql"])
        executed = _sql_ast(query.executed_sql) if query else None
        special["correlated_exists"] = {
            "gold": "allowed_by_validator_outside_text_to_sql_v2_prompt",
            "actual_generated_exists": generated.find(exp.Exists) is not None if generated else None,
            "actual_executed_exists": executed.find(exp.Exists) is not None if executed else None,
            "actual_correlation_review": "pending",
        }
    return {
        "question_id": item_id, "question": item["question"],
        "expected": {key: value for key, value in item.items() if key not in {"question", "question_id"}},
        **observation,
        "automatic": {
            "route_match": item["expected_route"] == actual["router"]["route"],
            "sql_result": compare_sql_result(expected, query, contract, item["gold_sql"]) if expected else {"status": "not_applicable"},
            "explicit_sql_rejection": actual["sql"]["status"] == "rejected" if expects_rejection else None,
            "rag": rag, "provenance": check_provenance(actual, scope), "special": special,
        },
        "semantic_evaluation": {"status": "pending" if actual["answer"]["status"] == "success" else "generation_unsuccessful",
                                "fields": SEMANTIC_FIELDS, "include_in_overall_attempts": True},
    }


def fraction(numerator, denominator):
    return {"numerator": numerator, "denominator": denominator,
            "value": numerator / denominator if denominator else None}


def _rates(rows):
    return {"attempted": len(rows), "graph_completed": sum(row["graph_completed"] for row in rows),
            "answer_succeeded": sum(row["actual"]["answer"]["status"] == "success" for row in rows),
            "answer_status": dict(Counter(row["actual"]["answer"]["status"] for row in rows))}


def _sql_rates(rows):
    return {
        "sql_generation_success": fraction(sum(row["actual"]["sql"]["generation_status"] == "success" for row in rows), len(rows)),
        "sql_validation_success": fraction(sum(row["actual"]["sql"]["validator_status"] == "success" for row in rows), len(rows)),
        "sql_execution_success": fraction(sum(row["actual"]["sql"]["execution_status"] == "success" for row in rows), len(rows)),
    }


def _rag_rates(rows):
    return {"search_nonempty": fraction(sum(row["actual"]["rag"]["status"] == "success" for row in rows), len(rows)),
            "search_completed": fraction(sum(row["actual"]["rag"]["status"] in {"success", "no_documents"} for row in rows), len(rows))}


def _rag_quality(rows):
    applicable = [row["automatic"]["rag"] for row in rows if row["automatic"]["rag"]["required_keys"]]
    quality = {}
    for stage in ("retrieval", "context"):
        metrics = [row[stage] for row in applicable]
        quality[stage] = {
            "micro_recall": fraction(sum(row["hit_count"] for row in metrics), sum(row["required_count"] for row in metrics)),
            "macro_recall": fraction(sum(row["recall"] for row in metrics), len(metrics)),
            "all_required": fraction(sum(row["all"] for row in metrics), len(metrics)),
            "mrr": fraction(sum(row["mrr"] for row in metrics), len(metrics)),
            "hit_at": {str(k): fraction(sum(row["hit_at"][str(k)] for row in metrics), len(metrics)) for k in (1, 3)},
        }
    quality["retrieved_then_omitted"] = sum(len(row["retrieved_then_omitted"]) for row in applicable)
    quality["retrieved_without_answer_request"] = sum(len(row["retrieved_without_answer_request"]) for row in applicable)
    quality["no_required_sources_items"] = sum(row["automatic"]["rag"]["status"] == "no_required_sources" for row in rows)
    return quality


def _timing(values):
    return {"count": len(values), "mean_seconds": mean(values), "median_seconds": median(values),
            "p95_seconds": sorted(values)[math.ceil(0.95 * len(values)) - 1],
            "max_seconds": max(values)}


def summarize(rows, selected, *, mode, status):
    routes = ("sql", "rag", "both")
    by_route = {route: [row for row in rows if row["expected"]["expected_route"] == route] for route in routes}
    matrix = {route: {actual: sum((row["actual"]["router"]["route"] or "unclassified") == actual
                                 for row in by_route[route]) for actual in (*routes, "unclassified")} for route in routes}
    required_sql = [row for row in rows if row["expected"]["expected_route"] in ("sql", "both")]
    required_rag = [row for row in rows if row["expected"]["expected_route"] in ("rag", "both")]
    attempted_sql = [row for row in rows if "sql_generation" in row["actual"]["nodes"]]
    attempted_rag = [row for row in rows if "rag" in row["actual"]["nodes"]]
    sql_result_rows = [row["automatic"]["sql_result"] for row in rows
                       if row["automatic"]["sql_result"]["status"] != "not_applicable"]
    compared = Counter(row["status"] for row in sql_result_rows)
    refusals = [row["automatic"]["explicit_sql_rejection"] for row in rows
                if row["automatic"]["explicit_sql_rejection"] is not None]
    timings = {}
    errors = Counter()
    call_counts = Counter()
    provenance = Counter()
    checks = [row["automatic"]["provenance"].get("checks", {}) for row in rows]
    check_names = set().union(*(check.keys() for check in checks))
    for row in rows:
        actual = row["actual"]
        timings.setdefault("graph", []).append(row["graph_seconds"])
        for stage, node in actual["nodes"].items():
            timings.setdefault(f"node.{stage}", []).append(node["seconds"])
        for operation, seconds in actual["operation_seconds"].items():
            timings.setdefault(operation, []).append(seconds)
        errors.update([row["error"]["stage"]] if row["error"] else [])
        if actual["sql"]["status"] in {"generation_failed", "validation_failed", "execution_failed"}:
            errors.update([f"sql.{actual['sql']['status']}"])
        if actual["answer"]["status"] == "insufficient_input_budget":
            errors.update(["answer.input_budget"])
        call_counts.update(actual["calls"])
        provenance.update([row["automatic"]["provenance"]["status"]])
    valid_views = [row["automatic"]["provenance"]["checks"]["view_display"] for row in rows
                   if row["automatic"]["provenance"].get("actually_provided_views")]
    return {
        "mode": mode, "status": status, "targeted_question_count": len(selected),
        "dataset_question_count": 30, "scope": "full_dataset_selection" if len(selected) == 30 else "partial_selection",
        "unattempted_question_count": len(selected) - len(rows), **_rates(rows),
        "graph_errors": len(rows) - sum(row["graph_completed"] for row in rows),
        "answer_unsuccessful": sum(row["actual"]["answer"]["status"] != "success" for row in rows),
        "error_stage_counts": dict(errors),
        "route": {"accuracy": fraction(sum(row["automatic"]["route_match"] for row in rows), len(rows)),
                  "confusion_matrix": matrix,
                  "by_expected_route": {key: {**_rates(group), "accuracy": fraction(matrix[key][key], len(group))}
                                        for key, group in by_route.items()}},
        "answerability": {key: _rates([row for row in rows if row["expected"]["answerability"] == key])
                          for key in ("full", "partial", "none")},
        "sql": {
            "required_among_selected": sum(item["expected_route"] in ("sql", "both") for item in selected),
            "by_actual_stage_attempt": _sql_rates(attempted_sql),
            "by_expected_stage_among_attempted_questions": _sql_rates(required_sql),
            "by_expected_sql_result_among_attempted_questions": _sql_rates([
                row for row in required_sql if row["expected"]["expected_sql_result"] is not None
            ]),
            "validation_given_validator_ran": fraction(
                sum(row["actual"]["sql"]["validator_status"] == "success" for row in attempted_sql),
                sum(row["actual"]["sql"]["validator_status"] != "not_run" for row in attempted_sql)),
            "execution_given_validator_passed": fraction(
                sum(row["actual"]["sql"]["execution_status"] == "success" for row in attempted_sql),
                sum(row["actual"]["sql"]["validator_status"] == "success" for row in attempted_sql)),
            "result_status": dict(compared), "result_match_in_gold_result_scope": fraction(compared["match"], len(sql_result_rows)),
            "result_match_among_deterministic_comparisons": fraction(compared["match"], compared["match"] + compared["mismatch"]),
            "explicit_rejection": fraction(sum(refusals), len(refusals)),
            "actual_status": dict(Counter(row["actual"]["sql"]["status"] for row in rows)),
            "semantic_accuracy": "independent_review",
        },
        "rag": {
            "required_among_selected": sum(item["expected_route"] in ("rag", "both") for item in selected),
            "by_actual_stage_attempt": {**_rag_rates(attempted_rag), **_rag_quality(attempted_rag)},
            "by_expected_stage_among_attempted_questions": {**_rag_rates(required_rag), **_rag_quality(required_rag)},
            "actual_status": dict(Counter(row["actual"]["rag"]["status"] for row in rows)),
        },
        "provenance": {"statuses": dict(provenance),
                       "provided_sql_view_accuracy": fraction(sum(valid_views), len(valid_views)),
                       "checks": {name: fraction(sum(row.get(name) is True for row in checks),
                                                 sum(row.get(name) is not None for row in checks))
                                  for name in sorted(check_names)}},
        "latencies": {name: _timing(values) for name, values in timings.items()},
        "latency_method": "Monotonic wall time. P95 is the nearest rank (ceil(0.95*n)). "
                          "Nested stage times overlap. Graph time includes per-question model load; "
                          "preflight, corpus auditing and service construction are outside Graph time.",
        "calls": {name: call_counts[name] for name in (
            "generation", "router_generation", "text_to_sql_generation", "answer_generation",
            "provenance_generation", "model_load_requests", "rag_query_embedding", "rag_reranker")},
        "semantic_pending": sum(row["semantic_evaluation"]["status"] == "pending" for row in rows),
        "semantic_denominator": len(rows),
        "denominator_policy": "Stage attempt metrics use actual node entry. Expected-stage metrics use "
                              "attempted questions whose gold route requires that stage, including misroutes. "
                              "Required-source recall excludes questions with no required sources.",
        "independent_review": SEMANTIC_FIELDS,
        "unmeasured": ["server-internal inference time beyond the measured HTTP round trip",
                       "uncapped result count when the production executor truncates",
                       "any response metadata absent from the actual server response"],
    }
