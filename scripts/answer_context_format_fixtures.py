"""Build the fixed, typed fixtures for the context format benchmark without a database."""

import json
import re
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from src.agent.answer_context import prepare_answer_context, select_sql_result_payload
from src.agent.answer_context_format import FORMATS, FormatEvidence, compact, render_context
from src.agent.deterministic_compute import extract_computation_results, normalize_numeric_value
from src.agent.semantic_metadata import extract_sql_projection_metadata
from src.rag.document import RAGDocument
from src.sql_tool.sql_executor import SQLExecutionResult, limit_result_bytes, measure_result_bytes
from src.sql_tool.sql_validator import validate_sql

PROJECT = Path(__file__).resolve().parents[1]
DATASET = PROJECT / "data/evaluation/answer_context_format_questions_v1.json"
SESSION = "ops.v_session_details"
STAGE = "ops.v_stage_attempt_details"
CATEGORIES = (
    "single_row_aggregate", "multi_row_duration", "power_ratio", "multi_column",
    "null_zero_omission", "truncated_and_mixed",
)


def case(number, question, query, columns, rows, expected, facts, citations, forbidden,
         *, row_keys=(), limitations=(), documents=(), omit=(), executor_rows=None, context_rows=None):
    question_id = f"ACF1_{number:03d}"
    executed_sql = validate_sql(query)
    result = SQLExecutionResult(
        columns, [dict(zip(columns, row, strict=True)) for row in rows], False,
        executed_sql=executed_sql,
    )
    original = deepcopy(result)
    if executor_rows is not None:
        budget = measure_result_bytes(SQLExecutionResult(columns, result.rows[:executor_rows], True))
        result = limit_result_bytes(result, budget)
        if not result.truncated or len(result.rows) != executor_rows:
            raise ValueError(f"Unexpected Executor cut: {question_id}")
    state = {
        "route": "both" if documents else "sql", "sql_query": query, "sql_result": result,
        "sql_generation_status": "success", "sql_execution_status": "success",
        "rag_documents": list(documents),
    }
    snapshot = deepcopy(state)
    prepared = prepare_answer_context(state)
    sql = prepared.sql_evidence
    if sql.status != "success" or sql.payload is None:
        raise ValueError(f"Missing SQL evidence: {question_id}")
    if context_rows is not None:
        # A deliberately small common fixture budget keeps the selected prefix within the token budget.
        reference = dict(sql.payload, rows=result.rows[:context_rows], context_truncated=True,
                         included_row_count=context_rows)
        budget = len(json.dumps(reference, ensure_ascii=False, default=str, indent=2))
        selected = select_sql_result_payload(result, budget)
        if selected != reference:
            raise ValueError(f"Unexpected Answer Context cut: {question_id}")
        sql = replace(sql, payload=selected, context=sql.context.partition("\nResult:\n")[0]
                      + "\nResult:\n" + json.dumps(selected, ensure_ascii=False, default=str, indent=2))
        prepared = replace(prepared, sql_evidence=sql, context="\n\n".join(filter(
            None, (sql.context, prepared.rag_evidence.context)
        )))
    if sql.payload["rows"] != original.rows[:sql.payload["included_row_count"]]:
        raise ValueError(f"Changed SQL row prefix: {question_id}")
    rag = prepared.rag_evidence
    if rag.documents != list(documents[:len(rag.documents)]):
        raise ValueError(f"Changed RAG document prefix: {question_id}")

    metadata = extract_sql_projection_metadata(sql.query, sql.payload["columns"])
    calculations = extract_computation_results(sql.payload, metadata)
    computed = {(r.row_index, r.column_name, r.operation): r for r in calculations}
    if len(computed) != len(calculations) or set(omit) - computed.keys():
        raise ValueError(f"Invalid computation keys: {question_id}")
    evidence = FormatEvidence(prepared, metadata, [r for key, r in computed.items() if key not in omit], len(omit))
    source = deepcopy(evidence)
    contexts = {fmt: render_context(evidence, fmt) for fmt in FORMATS}
    if state != snapshot or evidence != source:
        raise ValueError(f"Fixture changed during formatting: {question_id}")

    references = []
    for index, row in enumerate(sql.payload["rows"]):
        for column in metadata:
            name = column.output_name
            raw = row[name]
            if column.unit == "seconds":
                operations = (("seconds_to_minutes", "minutes"), ("seconds_to_hours", "hours"))
            elif column.source_column == "power_ratio" and column.aggregation is None:
                operations = (("ratio_to_percentage", "%"),)
            else:
                continue
            for operation, unit in operations:
                key = (index, name, operation)
                record = computed.get(key)
                references.append({
                    "row_index": index, "row_identifier": {k: row[k] for k in row_keys},
                    "column_name": name, "original_value": raw, "original_unit": column.unit,
                    "operation": operation, "derived_value": record.computed_value if record else None,
                    "derived_unit": unit, "provided": record is not None and key not in omit,
                    "omission_reason": "derived_context_budget" if key in omit else ("null_source" if raw is None else None),
                })
    entry = {
        "question_id": question_id,
        "category": CATEGORIES[(number - 1) // 2],
        "question": question,
        "answerability": "partial" if limitations else "full",
        "contexts": contexts,
        "expected_answer": expected,
        "required_facts": facts,
        "required_citations": citations,
        "required_limitations": list(limitations),
        "forbidden_claims": forbidden,
        "expected_value_references": references,
        "metadata": {
            "route": state["route"],
            "provenance": "schema.sql / typed synthetic SQLExecutionResult",
            "row_identifier_columns": list(row_keys),
            "sql_column_types": {name: sorted({type(row[name]).__name__ for row in result.rows}) for name in columns},
            "executor_cut": sql.payload["truncated"],
            "sql_context_cut": sql.payload["context_truncated"],
            "rag_context_cut": rag.retrieved_document_count is not None and len(rag.documents) < rag.retrieved_document_count,
            "rag_source_keys": [doc.source_key for doc in rag.documents],
        },
    }
    return json.loads(compact(entry)), evidence


def seed_notices():
    seed = (PROJECT / "db/seed_scenarios.sql").read_text(encoding="utf-8")
    keys = ("incident-2026-09-26-ios-stage-1-3-crash", "incident-2026-09-28-ios-crash-fixed")
    for source_id, key in enumerate(keys, start=903):
        insert = seed.split(f"'{key}'", 1)[0].rsplit("INSERT INTO ops.knowledge_documents", 1)[1]
        values = insert.split("VALUES (", 1)[1]
        pattern = r"\s*'((?:[^']|'')*)'\s*,"
        fields = re.match(pattern * 5 + r"\s*(\d+)\s*," + pattern + r"\s*(\d+)\s*,\s*$", values)
        if fields is None:
            raise ValueError(f"Seed document no longer matches fixture: {key}")
        kind, title, body, created, effective, version, platform, stage = fields.groups()
        yield RAGDocument("knowledge_document", source_id, title, body.replace("''", "'"),
                          datetime.fromisoformat(created), {
                              "document_type": kind, "effective_at": datetime.fromisoformat(effective),
                              "game_version_id": int(version), "platform": platform, "stage_id": int(stage),
                          }, key)


def build_fixtures():
    d = Decimal
    notices = tuple(seed_notices())
    return [
        case(1, "9월 26일에 시작한 iOS 세션의 SQL 평균 접속 시간은 몇 초, 몇 분, 몇 시간인가요?",
             f"SELECT AVG(duration_seconds) AS avg_seconds FROM {SESSION} WHERE platform = 'ios' AND started_day_kst = '2026-09-26'",
             ["avg_seconds"], [(d("3780.0000000000000000"),)],
             "9월 26일 KST에 시작한 iOS 세션의 SQL 평균은 3,780초(63분, 1.05시간)입니다.",
             ["SQL AVG(duration_seconds)는 3,780초이며 63분, 1.05시간이다."],
             ["SQL avg_seconds와 iOS 및 9월 26일 KST 시작일 필터"], ["모든 플랫폼 또는 모든 날짜의 평균이라고 주장"]),
        case(2, "9월 27일 시작한 Android 종료 세션의 SQL 최장 접속 시간을 초와 시간으로 보고해 주세요.",
             f"SELECT MAX(duration_seconds) AS longest_s FROM {SESSION} WHERE platform = 'android' AND started_day_kst = '2026-09-27' AND duration_seconds >= 0",
             ["longest_s"], [(d("7200.000000"),)], "9월 27일 KST에 시작한 Android 종료 세션의 SQL 최댓값은 7,200초(2시간)입니다.",
             ["SQL MAX는 7,200초이며 2시간이다."], ["SQL longest_s, Android, KST 시작일 및 종료 세션 조건"],
             ["최댓값을 평균으로 해석하거나 특정 세션의 ID를 추측"]),
        case(3, "세션 301, 302, 303의 접속 시간을 분으로 비교하고 같은 값인 두 세션을 알려 주세요.",
             f"SELECT session_id, duration_seconds AS play_s FROM {SESSION} WHERE (session_id = 301 OR session_id = 302 OR session_id = 303) ORDER BY session_id",
             ["session_id", "play_s"], [(301, d("1800.000000")), (302, d("1800.000000")), (303, d("2700.000000"))],
             "301번과 302번은 각각 30분으로 같고, 303번은 45분으로 두 세션보다 15분 깁니다.",
             ["301과 302는 별도 세션이고 각각 30분이다.", "303은 45분이며 두 세션 각각보다 15분 길다."],
             ["SQL session_id 및 play_s"], ["값이 같은 세션을 한 행으로 취급"], row_keys=("session_id",)),
        case(4, "세션 401과 402의 접속 시간을 시간 단위로 비교하고 어느 쪽이 얼마나 더 길었는지 알려 주세요.",
             f"SELECT session_id AS sid, duration_seconds FROM {SESSION} WHERE (session_id = 401 OR session_id = 402) ORDER BY session_id",
             ["sid", "duration_seconds"], [(401, d("5400.000000")), (402, d("9000.000000"))],
             "401번은 1.5시간, 402번은 2.5시간으로 402번이 1시간 더 깁니다.",
             ["401은 1.5시간, 402는 2.5시간이다.", "402가 1시간 더 길다."],
             ["SQL sid와 duration_seconds"], ["1시간 차이를 1분으로 해석"], row_keys=("sid",)),
        case(5, "3개 스테이지 시도에서 권장 전투력 대비 실제 전투력은 각각 몇 퍼센트이며 어느 시도가 100%를 넘었나요?",
             f"SELECT stage_attempt_id, power_ratio FROM {STAGE} WHERE (stage_attempt_id = 501 OR stage_attempt_id = 502 OR stage_attempt_id = 503) ORDER BY stage_attempt_id",
             ["stage_attempt_id", "power_ratio"], [(501, d("0.7500")), (502, d("1.5000")), (503, d("1.0000"))],
             "501번 75%, 502번 150%, 503번 100%입니다. 100%를 넘긴 시도는 502번입니다.",
             ["501은 75%, 502는 150%, 503은 100%이다.", "100% 초과는 502뿐이다."],
             ["SQL stage_attempt_id와 power_ratio"], ["150%를 100%로 제한하거나 100%를 초과로 분류"], row_keys=("stage_attempt_id",)),
        case(6, "시도 601과 602의 권장 대비 전투력 비율 원본과 백분율을 같이 표시하고 백분율의 차이를 알려 주세요.",
             f'SELECT stage_attempt_id AS aid, power_ratio AS "권장비율" FROM {STAGE} WHERE (stage_attempt_id = 601 OR stage_attempt_id = 602) ORDER BY stage_attempt_id',
             ["aid", "권장비율"], [(601, d("0.8333")), (602, d("1.1250"))],
             "601번은 0.8333(83.33%), 602번은 1.1250(112.50%)이며 602번이 29.17%p 높습니다.",
             ["601의 원본 0.8333과 83.33%, 602의 원본 1.1250과 112.50%를 연결한다.", "차이는 29.17%p이다."],
             ["SQL aid와 권장비율 별칭"], ["29.17%p를 상대 증가율로 주장"], row_keys=("aid",)),
        case(7, "세션 701, 702의 SQL 별칭 d0과 derived를 그대로 구분해서 각각의 원본 초와 파생 분을 알려 주세요.",
             f"SELECT session_id AS original, duration_seconds AS d0, duration_seconds AS derived FROM {SESSION} WHERE (session_id = 701 OR session_id = 702) ORDER BY session_id",
             ["original", "d0", "derived"], [(701, d("1800.000000"), d("1800.000000")), (702, d("3600.000000"), d("3600.000000"))],
             "701번의 d0과 derived는 각각 1,800초(30분), 702번의 두 컬럼은 각각 3,600초(60분)입니다. 두 별칭 모두 원본 SQL의 duration_seconds를 가리킵니다.",
             ["701의 두 SQL 컬럼은 각각 1,800초와 30분이다.", "702의 두 SQL 컬럼은 각각 3,600초와 60분이다.", "두 별칭의 원본은 같은 duration_seconds이다."],
             ["SQL original은 세션 ID이며 d0과 derived는 실제 반환 컬럼이다."],
             ["원본 SQL 별칭 d0을 구조상 계산 ID와 동일시하거나 derived를 파생 객체로만 설명"], row_keys=("original",)),
        case(8, "9월 27일 종료된 세션에서 플랫폼별 최단·최장 접속 시간을 원본 초와 분으로 각각 보고해 주세요.",
             f"SELECT platform, MIN(duration_seconds) AS span_s, MAX(duration_seconds) AS span_s_max FROM {SESSION} WHERE ended_day_kst = '2026-09-27' GROUP BY platform ORDER BY platform",
             ["platform", "span_s", "span_s_max"], [("android", d("600.000000"), d("4800.000000")), ("ios", d("900.000000"), d("5400.000000"))],
             "Android 최단 600초(10분), 최장 4,800초(80분). iOS 최단 900초(15분), 최장 5,400초(90분)입니다.",
             ["Android의 MIN은 600초/10분, MAX는 4,800초/80분이다.", "iOS의 MIN은 900초/15분, MAX는 5,400초/90분이다."],
             ["SQL ended_day_kst, platform, span_s(MIN), span_s_max(MAX)"],
             ["MIN과 MAX 또는 Android와 iOS를 바꿔 연결"], row_keys=("platform",)),
        case(9, "세션 901, 902, 903에서 아직 종료 시간이 없어 접속 시간을 모르는 세션과 실제 0분인 세션을 구분해 주세요.",
             f"SELECT session_id, duration_seconds AS seconds FROM {SESSION} WHERE (session_id = 901 OR session_id = 902 OR session_id = 903) ORDER BY session_id",
             ["session_id", "seconds"], [(901, None), (902, d("0.000000")), (903, d("1200.000000"))],
             "901번은 NULL로 접속 시간을 확인할 수 없습니다. 902번은 실제 0초(0분), 903번은 1,200초(20분)입니다.",
             ["901은 NULL이고 파생값이 없다.", "902는 0초/0분, 903은 1,200초/20분이다."],
             ["SQL session_id, seconds 및 SQL 단위/NULL 의미"],
             ["NULL을 0분으로 대체하거나 0을 미확인 값으로 처리"], row_keys=("session_id",)),
        case(10, "세션 1001~1003의 원본 초와 근거에 이미 제공된 분 값만 목록으로 주세요. 분 값이 생략된 세션도 표시해 주세요.",
             f"SELECT session_id AS sid, duration_seconds AS s FROM {SESSION} WHERE (session_id = 1001 OR session_id = 1002 OR session_id = 1003) ORDER BY session_id",
             ["sid", "s"], [(1001, d("3600.000000")), (1002, d("7200.000000")), (1003, d("0.000000"))],
             "1001번 3,600초/60분, 1002번 7,200초/분 값 제공 생략, 1003번 0초/0분입니다.",
             ["1001은 3,600초/60분, 1003은 0초/0분이다.", "1002는 원본 7,200초가 있으며 분 값은 생략됐다."],
             ["SQL sid와 s, 분 변환 기록 및 Derived Computation Coverage"],
             ["1002의 120분을 Context에 제공된 파생값이라고 주장하거나 시간 값을 분으로 표기"], row_keys=("sid",),
             omit=((1, "s", "seconds_to_minutes"),)),
        case(11, "포함된 플랫폼·시작일 그룹의 SQL 평균을 분으로 보고하고, 9월 26~28일 전체에서 어느 그룹이 가장 긴지도 확인해 주세요.",
             f"SELECT started_day_kst, platform, AVG(duration_seconds) AS avg_s FROM {SESSION} WHERE started_day_kst >= '2026-09-26' AND started_day_kst <= '2026-09-28' GROUP BY started_day_kst, platform ORDER BY started_day_kst, platform",
             ["started_day_kst", "platform", "avg_s"],
             [(date(2026, 9, 26), "android", d("1800.0000000000000000")), (date(2026, 9, 26), "ios", d("2700.0000000000000000")),
              (date(2026, 9, 27), "android", d("3600.0000000000000000")), (date(2026, 9, 28), "ios", d("3900.0000000000000000"))],
             "9월 26일 Android의 SQL 그룹 평균은 30분, iOS는 45분입니다. Executor 반환 제한과 Context 제한으로 반환 3행 중 2행만 있어 전체 기간에서 평균이 가장 긴 그룹은 확인할 수 없습니다.",
             ["9월 26일 Android와 iOS의 SQL AVG는 각각 30분과 45분이다."],
             ["SQL started_day_kst, platform, avg_s와 두 잘림 상태"],
             ["iOS 또는 다른 그룹이 26~28일 전체에서 최장이라고 단정", "포함 2행의 평균을 전체 평균으로 주장"],
             row_keys=("started_day_kst", "platform"), executor_rows=3, context_rows=2,
             limitations=("Executor와 Context 양쪽 제한 및 3행 중 2행 포함을 밝힌다.", "전체 기간 최장 그룹은 판단할 수 없다.")),
        case(12, "두 iOS 세션의 접속 시간을 분으로 비교하고 장애 공지와 수정 공지의 적용 시각·범위를 구분해 주세요. 이 두 세션으로 수정 이후 앱 종료율 정상화도 확인할 수 있나요?",
             f"SELECT session_id, version_name, started_at, duration_seconds FROM {SESSION} WHERE platform = 'ios' AND (session_id = 1201 OR session_id = 1202) ORDER BY session_id",
             ["session_id", "version_name", "started_at", "duration_seconds"],
             [(1201, "1.1.0", datetime.fromisoformat("2026-09-26T10:15:00+09:00"), d("900.000000")),
              (1202, "1.1.1", datetime.fromisoformat("2026-09-28T18:15:00+09:00"), d("1800.000000"))],
             "SQL에서 1201번(iOS 1.1.0)은 15분, 1202번(iOS 1.1.1)은 30분입니다. 최초 공지는 9월 26일 10:00 KST의 iOS 1.1.0 스테이지 1-3 전투 종료 현상에 적용되고, 수정 공지는 9월 28일 18:00 KST의 iOS 1.1.1 스테이지 1-3 수정에 적용됩니다. 검색 3건 중 2건만 포함됐고, 두 SQL 세션은 종료율 정상화를 확인할 근거가 아닙니다.",
             ["1201(1.1.0)은 15분, 1202(1.1.1)는 30분이다.", "최초 공지 적용은 9월 26일 10:00 KST iOS 1.1.0 스테이지 1-3이다.",
              "수정 공지 적용은 9월 28일 18:00 KST iOS 1.1.1 스테이지 1-3이다."],
             ["SQL session_id, version_name, duration_seconds", "[근거 1] 최초 장애 공지", "[근거 2] 수정 완료 공지"],
             ["공지 작성 시각을 적용 시각으로 사용", "모든 플랫폼으로 범위를 확대", "종료율 정상화나 수정 효과를 단정", "미포함 문서 내용을 인용"],
             row_keys=("session_id",), documents=(*notices, RAGDocument(
                 "knowledge_document", 905, "예산 밖 fixture", "미제공 문서 본문 " * 1200,
                 notices[-1].created_at, {}, "fixture-excluded-notice",
             )), limitations=("검색 3건 중 2건만 포함됐음을 밝힌다.", "두 세션의 접속 시간과 공지만으로 종료율 정상화를 검증할 수 없다.")),
    ]


def verify_context(context, fmt, evidence):
    """Decode the rendered representation and compare it to the typed fixture."""
    decoder = json.JSONDecoder()
    if not context.startswith(evidence.sql_header):
        raise ValueError("SQL query or evidence status changed")
    payload, end = decoder.raw_decode(context, len(evidence.sql_header))
    if context[len(evidence.sql_header):end] != compact(payload):
        raise ValueError("SQL payload is not compact JSON")
    sql, remaining = evidence.fixed_sections()
    suffix = "\n\n".join(["", *sql])
    if context[end:end + len(suffix)] != suffix:
        raise ValueError("SQL completeness or metadata changed")
    end += len(suffix)
    expected = [json.loads(compact(asdict(record))) for record in evidence.calculations]
    calculations = []
    entries = []
    definitions = []
    if fmt in ("format_a", "format_b") and expected:
        marker = "\n\n[Deterministic Computation]\n"
        if not context.startswith(marker, end):
            raise ValueError("Missing computation section")
        start = end + len(marker)
        records, end = decoder.raw_decode(context, start)
        if context[start:end] != compact(records):
            raise ValueError("Computation section is not compact JSON")
        if fmt == "format_a":
            calculations = records
        else:
            if type(records["row_index_base"]) is not int or records["row_index_base"] != 0:
                raise ValueError("Invalid grouped row index base")
            for definition in records["groups"]:
                for item in definition.pop("values"):
                    entries.append((item["row_index"], definition["id"], item["computed_value"]))
                definitions.append(definition)
    if context[end:] != "\n\n".join(["", *remaining]):
        raise ValueError("RAG evidence, annotations or computation coverage changed")

    if fmt == "format_e":
        if payload.pop("row_value_order") != "columns":
            raise ValueError("Unknown array column order")
        payload["rows"] = [dict(zip(payload["columns"], row, strict=True)) for row in payload["rows"]]
    if fmt in ("format_c", "format_d", "format_e") and expected:
        base = payload.pop("row_index_base")
        if type(base) is not int or base != 0:
            raise ValueError("Invalid inline row index base")
        definitions = payload.pop("derived_columns")
        if fmt == "format_c":
            for index, row in enumerate(payload["rows"]):
                if set(row) - {"original", "derived"}:
                    raise ValueError("Invalid row namespace")
                entries.extend((index, ref, value) for ref, value in row.get("derived", {}).items())
            payload["rows"] = [row["original"] for row in payload["rows"]]
        elif fmt == "format_d":
            entries = [(row["row_index"], ref, value) for row in payload.pop("derived_values")
                       for ref, value in row["values"].items()]
        else:
            if payload.pop("derived_value_fields") != ["row_index", "derived_column_id", "value"]:
                raise ValueError("Unknown array computation layout")
            entries = payload.pop("derived_values")
    source_rows = evidence.sql_payload["rows"]
    if payload != json.loads(compact(evidence.sql_payload)) or any(
        list(row) != payload["columns"] for row in payload["rows"]
    ):
        raise ValueError("Original rows, column order or truncation changed")
    by_id = {definition["id"]: definition for definition in definitions}
    if len(by_id) != len(definitions) or by_id.keys() != {ref for _, ref, _ in entries}:
        raise ValueError("Unused or duplicate calculation definitions")
    for row_index, ref, value in entries:
        if type(row_index) is not int or not 0 <= row_index < len(source_rows):
            raise ValueError("Invalid calculation row reference")
        definition = by_id[ref]
        index = definition["source_column_index"]
        name = definition["column_name"]
        if type(index) is not int or not 0 <= index < len(payload["columns"]) or payload["columns"][index] != name:
            raise ValueError("Invalid calculation column reference")
        calculations.append({
            "row_index": row_index, "column_name": name, "operation": definition["operation"],
            "original_value": str(normalize_numeric_value(source_rows[row_index][name])),
            "original_unit": definition["original_unit"], "computed_value": value,
            "computed_unit": definition["computed_unit"],
        })
    if sorted(map(compact, (_ordered_record(record) for record in calculations))) != sorted(
        map(compact, (_ordered_record(record) for record in expected))
    ):
        raise ValueError("Calculation value, unit or evidence link changed")


def _ordered_record(record):
    return dict(sorted(record.items()))


def load_verified_dataset(dataset_bytes):
    entries = json.loads(dataset_bytes)
    fixtures = build_fixtures()
    if len(entries) != 12 or len(fixtures) != 12:
        raise ValueError("Expected twelve context format cases")
    if len({entry["question_id"] for entry in entries}) != 12 or any(
        sum(entry["category"] == category for entry in entries) != 2 for category in CATEGORIES
    ):
        raise ValueError("Expected two unique cases in each category")
    for entry, (fixture, evidence) in zip(entries, fixtures, strict=True):
        if list(entry["contexts"]) != list(FORMATS):
            raise ValueError(f"Invalid format inventory: {entry['question_id']}")
        for fmt, context in entry["contexts"].items():
            try:
                verify_context(context, fmt, evidence)
            except (ValueError, KeyError, IndexError, TypeError) as exc:
                raise ValueError(f"{entry['question_id']}/{fmt}: {exc}") from exc
        if entry != fixture:
            raise ValueError(f"Fixed dataset differs from typed fixture: {entry['question_id']}")
    return entries


if __name__ == "__main__":
    DATASET.write_text(json.dumps([entry for entry, _ in build_fixtures()], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

