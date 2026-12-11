"""Automatic Router regression metrics computed from the attempt journal."""

from collections import Counter, defaultdict

from try_router_response_format_poc import FIELDS_BY_ROUTE, measurement

ROUTES = ("sql", "rag", "both")
OUTCOMES = (*ROUTES, "invalid", "failed", "unattempted")
FOCUS_IDS = ("E2E1_010", "E2E1_011", "E2E1_017", "E2E1_021",
             "E2E1_024", "E2E1_025", "E2E1_029")
CONTRACT_CHECKS = ("json_parsed", "is_object", "required_fields", "valid_route",
                   "active_strings", "active_nonblank", "inactive_null",
                   "no_additional_fields", "schema_valid", "raw_contract_pass")


def rate(count, denominator):
    return {"numerator": count, "denominator": denominator,
            "value": count / denominator if denominator else None}


def preservation(payload, question):
    if not isinstance(payload, dict) or payload.get("route") not in ROUTES:
        return None
    route = payload["route"]
    active = FIELDS_BY_ROUTE[route]
    inactive = {"sql_question", "rag_question"} - active
    return {
        "route": route,
        "single_original": payload.get(f"{route}_question") == question if route != "both" else None,
        "inactive_null": all(field in payload and payload[field] is None for field in inactive)
        if inactive else None,
        "both_active": all(isinstance(payload.get(field), str) and payload[field].strip()
                           for field in active) if route == "both" else None,
    }


def _preservation_rates(rows, source):
    checks = [row["preservation"][source] for row in rows if row["preservation"][source] is not None]
    results = {}
    for label, key, routes in (
        ("sql_original", "single_original", {"sql"}),
        ("rag_original", "single_original", {"rag"}),
        ("inactive_null", "inactive_null", {"sql", "rag"}),
        ("both_active", "both_active", {"both"}),
    ):
        applicable = [check[key] for check in checks if check["route"] in routes]
        results[label] = rate(sum(applicable), len(applicable))
    return results


def _costs(rows):
    fields = ("input_tokens", "output_tokens", "total_tokens", "cached_input_tokens",
              "request_wall_seconds", "router_wall_seconds")
    costs = {}
    for field in fields:
        values = [row["cost"][field] for row in rows if row["cost"][field] is not None]
        costs[field] = {**measurement(values), "sum": sum(values) if values else None}
    server = defaultdict(list)
    for row in rows:
        for key, value in row["server_timing"].items():
            if type(value) in (int, float):
                server[key].append(value)
    return {
        **costs,
        "server_reported_fields": {key: {**measurement(values), "sum": sum(values)}
                                   for key, values in sorted(server.items())},
        "local_input_token_match": rate(
            sum(row["cost"]["local_input_token_match"] is True for row in rows),
            sum(row["cost"]["local_input_token_match"] is not None for row in rows),
        ),
    }


def summarize_slice(plan, rows_by_sequence):
    rows = [rows_by_sequence[step["sequence"]] for step in plan if step["sequence"] in rows_by_sequence]
    attempted = len(rows)
    returned = sum(row["router_returned"] for row in rows)
    raw_correct = sum(row["raw_route_match"] for row in rows)
    final_correct = sum(row["final_route_match"] for row in rows)
    matrices = {source: {route: dict.fromkeys(OUTCOMES, 0) for route in ROUTES}
                for source in ("raw", "final")}
    for step in plan:
        row = rows_by_sequence.get(step["sequence"])
        for source, matrix in matrices.items():
            outcome = row[f"{source}_outcome"] if row else "unattempted"
            matrix[step["expected_route"]][outcome] += 1

    stability = {
        "http_success": sum(row["http_success"] for row in rows),
        "normal_finish": sum(row["finish_reason"] == "stop" for row in rows),
        "json_parse_success": sum(row["raw_contract"]["json_parsed"] for row in rows),
        "router_returned": returned,
    }
    for kind in ("router_response", "sdk", "other", "integrity", "interrupted"):
        stability[f"{kind}_error"] = sum(row["error_kind"] == kind for row in rows)

    contract = {check: rate(sum(row["raw_contract"][check] is True for row in rows), attempted)
                for check in CONTRACT_CHECKS}
    return {
        "planned": len(plan),
        "attempted": attempted,
        "failed": sum(row["final_outcome"] in {"invalid", "failed"} for row in rows),
        "unattempted": len(plan) - attempted,
        "generation_requests": sum(row["generation_request_count"] for row in rows),
        "stability": {name: rate(count, attempted) for name, count in stability.items()},
        "http_success_per_request": rate(stability["http_success"],
                                         sum(row["generation_request_count"] for row in rows)),
        "raw_contract": contract,
        "route_accuracy": {
            "raw_route_accuracy": rate(raw_correct, attempted),
            "final_route_accuracy": rate(final_correct, attempted),
            "conditional_final_route_accuracy": rate(final_correct, returned),
            "end_to_end_route_accuracy": {**rate(final_correct, len(plan)),
                                          "value": final_correct / len(plan) if attempted else None},
        },
        "confusion_matrix": matrices,
        "preservation": {key: _preservation_rates(rows, key) for key in ("raw", "final")},
        "gold_both_active_by_planned": {
            source: rate(
                sum(row["expected_route"] == "both"
                    and (row["preservation"][source] or {}).get("both_active") is True for row in rows),
                sum(step["expected_route"] == "both" for step in plan),
            ) for source in ("raw", "final")
        },
        "performance": _costs(rows),
    }


def _slices(plan, rows_by_sequence, field):
    slices = defaultdict(list)
    for step in plan:
        slices[step[field] or "not_provided"].append(step)
    return {key: summarize_slice(steps, rows_by_sequence) for key, steps in sorted(slices.items())}


def _paired(plan, rows_by_sequence, groups):
    paired = defaultdict(dict)
    for step in plan:
        row = rows_by_sequence.get(step["sequence"])
        if row is not None:
            paired[(step["dataset"], step["question_id"])][step["group"]] = row
    comparisons = {}
    for left, right in (("A", "B"), ("B", "C"), ("A", "C")):
        if left not in groups or right not in groups:
            continue
        common = [(arms[left], arms[right]) for arms in paired.values()
                  if left in arms and right in arms]
        comparisons[f"{left}_vs_{right}"] = {
            "attempted_pairs": len(common),
            "both_correct": sum(a["final_route_match"] and b["final_route_match"] for a, b in common),
            "left_only_correct": sum(a["final_route_match"] and not b["final_route_match"] for a, b in common),
            "right_only_correct": sum(b["final_route_match"] and not a["final_route_match"] for a, b in common),
            "neither_correct": sum(not a["final_route_match"] and not b["final_route_match"] for a, b in common),
        }
    return comparisons


def summarize(run, rows, preflight):
    plan = run["schedule"]
    rows_by_sequence = {row["sequence"]: row for row in rows}
    group_results = {}
    for group, group_plan in _group_plan(plan).items():
        group_rows = [row for row in rows if row["group"] == group]
        group_results[group] = {
            "combined": summarize_slice(group_plan, rows_by_sequence),
            **{f"by_{field}": _slices(group_plan, rows_by_sequence, field)
               for field in ("dataset", "expected_route", "category", "difficulty")},
            "by_dataset_breakdown": {
                dataset: {f"by_{field}": _slices(steps, rows_by_sequence, field)
                          for field in ("expected_route", "category", "difficulty")}
                for dataset, steps in _group_plan(group_plan, "dataset").items()
            },
            "by_order_in_question": _slices(group_plan, rows_by_sequence, "order_in_question"),
            "first_completion_request": next(
                ({"sequence": row["sequence"], "cost": row["cost"]} for row in group_rows
                 if row["generation_request_count"]), None),
        }
    return {
        "run_id": run["run_id"], "mode": run["mode"], "scope": run["scope"], "status": run["status"],
        "runtime_status": preflight["runtime_status"],
        "run_wall_seconds": run["wall_seconds"],
        "p95_method": "nearest rank (ceil(0.95 * n), 1-indexed); missing measurements excluded",
        "denominators": {
            "stability_and_raw_contract": "attempted rows (including errors); HTTP per request also shown",
            "raw_and_final_route_accuracy": "attempted rows, including failures",
            "conditional_final_route_accuracy": "normal Router returns",
            "end_to_end_route_accuracy": "all planned rows, including unattempted; null before any attempt",
            "preservation": "applicable route emitted by each source; Gold Both opportunity also shown",
        },
        "overall": summarize_slice(plan, rows_by_sequence),
        "groups": group_results,
        "paired_final_route_comparisons": {
            "combined": _paired(plan, rows_by_sequence, run["groups"]),
            **{dataset: _paired(steps, rows_by_sequence, run["groups"])
               for dataset, steps in _group_plan(plan, "dataset").items()},
        },
        "focus_comparison": {
            question_id: {
                step["group"]: _focus_row(step, rows_by_sequence.get(step["sequence"]))
                for step in plan if step["question_id"] == question_id
            } for question_id in FOCUS_IDS
        },
        "unattempted": [step for step in plan if step["sequence"] not in rows_by_sequence],
        "attempt_issues": [
            {key: row[key] for key in ("sequence", "dataset", "question_id", "group", "expected_route",
                                      "raw_outcome", "final_outcome", "finish_reason", "error")}
            for row in rows if not row["final_route_match"] or not row["raw_route_match"]
            or not row["raw_contract"]["raw_contract_pass"] or row["error"]
        ],
        "error_stages": dict(Counter(row["failure_stage"] for row in rows if row["failure_stage"])),
        "model_load_requests": sum(record["method"] == "POST" for record in preflight["native_requests"]),
        "runtime_get_requests": sum(record["method"] == "GET" for record in preflight["native_requests"]),
        "semantic_review": {
            "status": "pending" if any(row["raw_model_response"] is not None for row in rows) else "not_evaluated",
            "automatic_semantic_scores": None,
            "e2e_holdout": False,
        },
    }


def _group_plan(plan, field="group"):
    slices = defaultdict(list)
    for step in plan:
        slices[step[field]].append(step)
    return dict(slices)


def _focus_row(step, row):
    if row is None:
        return {"status": "unattempted", "expected_route": step["expected_route"]}
    return {key: row[key] for key in ("sequence", "question", "expected_route", "gold",
                                     "raw_model_response", "raw_parsed_output", "raw_contract",
                                     "router_result", "error", "semantic_review")}
