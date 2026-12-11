"""최종 답변에 제공된 SQL 행에서 하나의 시각화 또는 생략 사유를 결정한다."""

from datetime import date
from decimal import Decimal
from enum import Enum
from math import isfinite
import re

from sqlglot import exp

from src.agent.answer_provenance import build_sql_provenance
from src.agent.evidence_processor import ProcessedAnswerEvidence
from src.agent.semantic_metadata import (
    SQLProjectionMetadata,
    build_sql_projection_metadata,
    extract_sql_source_view,
    parse_sql_select,
    resolve_sql_column,
)
from src.visualization.models import (
    MAX_METRICS,
    MAX_ROWS,
    MAX_SAFE_INTEGER,
    BarPoint,
    BarVisualization,
    CategoryDimension,
    DayDimension,
    KpiValue,
    KpiVisualization,
    LinePoint,
    LineVisualization,
    Metric,
    QueryScope,
    TableRow,
    TableVisualization,
    Visualization,
)


class OmissionReason(str, Enum):
    NO_EVIDENCE = "no_evidence"
    NOT_REQUESTED = "not_requested"
    REJECTED = "rejected"
    FAILED = "failed"
    VALIDATION_FAILED = "validation_failed"
    EXECUTION_FAILED = "execution_failed"
    CONTEXT_LIMIT_EXCEEDED = "context_limit_exceeded"
    EXECUTOR_TRUNCATED = "executor_truncated"
    CONTEXT_TRUNCATED = "context_truncated"
    BOTH_TRUNCATED = "both_truncated"
    NO_ROWS = "no_rows"
    SIZE_LIMIT = "size_limit"
    UNSUPPORTED_QUERY = "unsupported_query"
    UNSUPPORTED_GROUP = "unsupported_group"
    UNSUPPORTED_METRIC = "unsupported_metric"
    INVALID_EVIDENCE = "invalid_evidence"
    INVALID_DIMENSION = "invalid_dimension"
    DUPLICATE_DIMENSION = "duplicate_dimension"
    INVALID_VALUE = "invalid_value"


STAGE = "ops.v_stage_attempt_details"
SESSION = "ops.v_session_details"
CRASH = "ops.v_crash_event_details"
COMMERCE = "ops.v_commerce_events"
PAYMENT_SUMMARY = "ops.v_user_payment_summary"
COHORT = "ops.v_user_cohort_base"

_ROW_LABELS = {
    STAGE: "도전",
    SESSION: "세션",
    CRASH: "강제 종료 이벤트",
    COMMERCE: "커머스 이벤트",
    PAYMENT_SUMMARY: "사용자 결제 요약 행",
    COHORT: "가입 코호트 사용자",
}
_MEASURE_LABELS = {
    (STAGE, "stamina_spent"): "소비 스태미나",
    (STAGE, "user_power_snapshot"): "시도 당시 사용자 전투력",
    (STAGE, "recommended_power_snapshot"): "스테이지 권장 전투력",
    (STAGE, "power_ratio"): "권장 전투력 대비 비율",
    (SESSION, "duration_seconds"): "종료된 세션의 지속 시간",
    (CRASH, "reconnect_seconds"): "재접속까지 걸린 시간",
    (PAYMENT_SUMMARY, "total_payment_krw"): "사용자별 누적 성공 결제 금액",
    (PAYMENT_SUMMARY, "successful_payment_count"): "사용자별 누적 성공 결제 건수",
}
_COUNT_LABELS = {
    (SESSION, "user_id", True): "고유 접속 사용자 수",
    (CRASH, "reconnected_session_id", False): "재접속 세션이 기록된 강제 종료 이벤트 수",
}
_AGGREGATION_LABELS = {"sum": "합계", "avg": "평균", "min": "최솟값", "max": "최댓값"}

_CATEGORIES = {
    (STAGE, "stage_code"): ("스테이지", r"[0-9]+(?:-[0-9]+)+"),
    (STAGE, "platform"): ("플랫폼", r"ios|android"),
    (STAGE, "result"): ("전투 결과", r"win|loss|interrupted"),
    (SESSION, "platform"): ("플랫폼", r"ios|android"),
    (SESSION, "end_reason"): ("종료 사유", r"logout|inactive|crash|completed"),
    (CRASH, "platform"): ("플랫폼", r"ios|android"),
    (COMMERCE, "product_code"): ("상품", r"[A-Z][A-Z0-9_]*"),
    (COHORT, "platform"): ("계정 플랫폼", r"ios|android"),
}
_DAYS = {
    (SESSION, "started_day_kst"): "세션 시작일",
    (SESSION, "ended_day_kst"): "세션 종료일",
    (CRASH, "occurred_day_kst"): "강제 종료 발생일",
    (COMMERCE, "event_day_kst"): "커머스 이벤트 기준일",
    (COMMERCE, "refund_completed_day_kst"): "환불 완료일",
    (COHORT, "signup_day_kst"): "가입일",
    (COHORT, "d1_day_kst"): "가입 다음 날",
}

# 시간 범위와 운영 기준으로 필터링된 집계만 허용한다. 사용자/세션/거래 식별자는 제외한다.
_FILTER_COLUMNS = {
    STAGE: {"stage_code", "stage_id", "platform", "game_version_id", "result",
            "attempted_at", "ended_at", "is_first_attempt", "has_adena"},
    SESSION: {"platform", "game_version_id", "version_name", "started_at", "ended_at",
              "started_day_kst", "ended_day_kst", "end_reason"},
    CRASH: {"platform", "game_version_id", "version_name", "occurred_at",
            "occurred_day_kst", "crash_code"},
    COMMERCE: {"product_code", "event_type", "status", "event_at", "event_day_kst",
               "refund_completed_at", "refund_completed_day_kst"},
    PAYMENT_SUMMARY: {"calculated_payment_grade"},
    COHORT: {"platform", "signup_at", "signup_day_kst", "d1_day_kst"},
}
_FILTER_EXPRESSIONS = (
    exp.And, exp.Or, exp.Paren, exp.EQ, exp.NEQ, exp.LT, exp.LTE, exp.GT, exp.GTE,
    exp.Boolean, exp.Literal, exp.Column, exp.Identifier,
)
_SELECT_ARGS = {"expressions", "from_", "where", "group", "order", "limit"}
_COMMERCE_AMOUNT_LABELS = {
    ("payment", "succeeded"): "성공 결제 금액",
    ("refund", "completed"): "완료 환불 금액",
}


def _supported_filters(where: exp.Where | None, view: str, alias: str) -> bool:
    if where is None:
        return True
    for node in where.this.walk():
        if not isinstance(node, _FILTER_EXPRESSIONS):
            return False
        if isinstance(node, exp.Column):
            column = resolve_sql_column(node, view, alias)
            if column is None or column.column_name not in _FILTER_COLUMNS[view]:
                return False
    return True


def _supported_order(
    order: exp.Order | None, metadata_list: list[SQLProjectionMetadata], view: str, alias: str,
) -> bool:
    if order is None:
        return True
    for ordered in order.expressions:
        key = ordered.this
        if isinstance(key, exp.Column):
            name = key.name if key.this.quoted or not key.name.isascii() else key.name.lower()
            if not key.table and any(name == metadata.output_name for metadata in metadata_list):
                continue
            source = resolve_sql_column(key, view, alias)
            if source and any(
                metadata.aggregation is None and source.column_name == metadata.source_column
                for metadata in metadata_list
            ):
                continue
        if isinstance(key, exp.Literal) and key.is_int and 1 <= int(key.this) <= len(metadata_list):
            continue
        if any(key.sql(dialect="postgres") == metadata.expression for metadata in metadata_list):
            continue
        return False
    return True


def _commerce_amount_label(where: exp.Where | None, alias: str) -> str | None:
    """AND로 보장되는 이벤트 종류와 상태를 확인한다."""
    if where is None:
        return None
    filters: dict[str, set[str]] = {"event_type": set(), "status": set()}
    pending = [where.this]
    while pending:
        node = pending.pop()
        if isinstance(node, exp.Paren):
            pending.append(node.this)
        elif isinstance(node, exp.And):
            pending.extend((node.this, node.expression))
        elif isinstance(node, exp.EQ):
            column, literal = node.this, node.expression
            if isinstance(literal, exp.Column):
                column, literal = literal, column
            if isinstance(column, exp.Column) and isinstance(literal, exp.Literal) and literal.is_string:
                metadata = resolve_sql_column(column, COMMERCE, alias)
                if metadata and metadata.column_name in filters:
                    filters[metadata.column_name].add(literal.this)

    for (event_type, status), label in _COMMERCE_AMOUNT_LABELS.items():
        if filters == {"event_type": {event_type}, "status": {status}}:
            return label
    return None


def _metric(metadata: SQLProjectionMetadata, commerce_label: str | None) -> Metric | None:
    view, column, aggregate = metadata.source_view, metadata.source_column, metadata.aggregation
    if aggregate == "count":
        label = f"{_ROW_LABELS[view]} 수" if column is None else _COUNT_LABELS.get(
            (view, column, metadata.distinct)
        )
    elif aggregate in _AGGREGATION_LABELS and not metadata.distinct:
        label = _MEASURE_LABELS.get((view, column))
        if view == COMMERCE and column == "amount_krw":
            label = commerce_label
        # 비율의 합계는 별도의 합산 의미가 필요하다.
        if label and not (aggregate == "sum" and metadata.unit == "ratio"):
            label = f"{label} {_AGGREGATION_LABELS[aggregate]}"
        else:
            return None
    else:
        return None
    if label is None or metadata.unit not in ("count", "KRW", "seconds", "stamina", "power", "ratio"):
        return None
    return Metric(
        label=label, source_column=column, aggregation=aggregate,
        distinct=metadata.distinct, unit=metadata.unit,
    )


def _display_value(value: object, metric: Metric) -> int | float | str | None:
    if metric.aggregation == "count" and (type(value) is not int or value < 0):
        return None
    if type(value) in (int, float):
        if -MAX_SAFE_INTEGER <= value <= MAX_SAFE_INTEGER and isfinite(value):
            return value
    if type(value) is Decimal and value.is_finite() and value.copy_abs() <= MAX_SAFE_INTEGER:
        if abs(value.as_tuple().exponent) <= 999 and len(text := str(value)) <= 80:
            return text
    return None


def _coordinate(value: int | float | str) -> int | float | None:
    if not isinstance(value, str):
        return value
    decimal_value = Decimal(value)
    converted = float(decimal_value)
    if Decimal.from_float(converted) == decimal_value:
        return int(decimal_value) if converted.is_integer() else converted
    return None


def _group_dimension(
    group: exp.Group, metadata: SQLProjectionMetadata, view: str, alias: str,
) -> CategoryDimension | DayDimension | None:
    if len(group.expressions) != 1 or not isinstance(group.expressions[0], exp.Column):
        return None
    if any(value for key, value in group.args.items() if key != "expressions"):
        return None
    column = resolve_sql_column(group.expressions[0], view, alias)
    if column is None or metadata.aggregation is not None or column.column_name != metadata.source_column:
        return None
    key = (view, column.column_name)
    if key in _CATEGORIES:
        return CategoryDimension(type="category", label=_CATEGORIES[key][0], source_column=key[1])
    if key in _DAYS and metadata.unit == "date":
        return DayDimension(type="day", label=_DAYS[key], source_column=key[1], timezone="Asia/Seoul")
    return None


def _key(
    value: object, dimension: CategoryDimension | DayDimension, view: str,
) -> str | None:
    if isinstance(dimension, DayDimension):
        return value.isoformat() if type(value) is date else None
    pattern = _CATEGORIES[view, dimension.source_column][1]
    if type(value) is str and 1 <= len(value) <= 64 and re.fullmatch(pattern, value):
        return value
    return None


def _grouped_visualization(
    rows: list[dict],
    dimension_column: str,
    metric_columns: tuple[str, ...],
    dimension: CategoryDimension | DayDimension,
    metrics: tuple[Metric, ...],
    view: str,
    scope: QueryScope,
) -> Visualization | OmissionReason:
    data = {}
    for row in rows:
        key = _key(row[dimension_column], dimension, view)
        if key is None:
            return OmissionReason.INVALID_DIMENSION
        if key in data:
            return OmissionReason.DUPLICATE_DIMENSION
        values = tuple(_display_value(row[column], metric) for column, metric in zip(metric_columns, metrics))
        if None in values:
            return OmissionReason.INVALID_VALUE
        data[key] = values

    keys = sorted(data) if isinstance(dimension, DayDimension) else list(data)
    if len(metrics) == 1:
        metric = metrics[0]
        title = f"{dimension.label}별 {metric.label}"
        coordinates = [_coordinate(data[key][0]) for key in keys]
        if None not in coordinates:
            if isinstance(dimension, CategoryDimension):
                return BarVisualization(
                    type="bar", title=title, source_views=(view,), scope=scope,
                    dimension=dimension, metric=metric,
                    data=tuple(BarPoint(category=key, value=value) for key, value in zip(keys, coordinates)),
                )
            if len(keys) >= 2:
                previous = None
                points = []
                for key, value in zip(keys, coordinates):
                    day = date.fromisoformat(key)
                    points.append(LinePoint(
                        day=key, value=value, segment_start=previous is None or (day - previous).days > 1,
                    ))
                    previous = day
                return LineVisualization(
                    type="line", title=title, source_views=(view,), scope=scope,
                    dimension=dimension, metric=metric, data=tuple(points),
                )

    return TableVisualization(
        type="table", title=f"{dimension.label}별 집계", source_views=(view,), scope=scope,
        dimension=dimension, metrics=metrics,
        data=tuple(TableRow(key=key, values=data[key]) for key in keys),
    )


def build_visualization(evidence: ProcessedAnswerEvidence | None) -> Visualization | OmissionReason:
    """검증을 통과해 답변에 전달된 Evidence만 읽는다."""
    if not isinstance(evidence, ProcessedAnswerEvidence):
        return OmissionReason.NO_EVIDENCE
    sql = evidence.prepared.sql_evidence
    if sql.status != "success":
        return OmissionReason(sql.status)

    payload = sql.payload
    completeness = evidence.sql_completeness
    if payload is None or completeness is None or not sql.query:
        return OmissionReason.INVALID_EVIDENCE
    executor_truncated = payload.get("truncated") or completeness.executor_truncated
    context_truncated = payload.get("context_truncated") or completeness.context_truncated
    if executor_truncated and context_truncated:
        return OmissionReason.BOTH_TRUNCATED
    if executor_truncated:
        return OmissionReason.EXECUTOR_TRUNCATED
    if context_truncated:
        return OmissionReason.CONTEXT_TRUNCATED

    rows, columns = payload.get("rows"), payload.get("columns")
    if (
        not isinstance(rows, list) or not isinstance(columns, list)
        or any(type(column) is not str for column in columns)
        or payload.get("truncated") is not False or payload.get("context_truncated") is not False
    ):
        return OmissionReason.INVALID_EVIDENCE
    row_count = len(rows)
    if not completeness.all_query_result_rows_included or any(
        count != row_count for count in (
            payload.get("original_row_count"), payload.get("included_row_count"),
            completeness.executor_returned_row_count, completeness.included_row_count,
        )
    ):
        return OmissionReason.INVALID_EVIDENCE
    if row_count == 0:
        return OmissionReason.NO_ROWS
    if row_count > MAX_ROWS or len(columns) > MAX_METRICS + 1:
        return OmissionReason.SIZE_LIMIT
    column_names = set(columns)
    if len(column_names) != len(columns) or any(
        not isinstance(row, dict) or row.keys() != column_names for row in rows
    ):
        return OmissionReason.INVALID_EVIDENCE

    select = parse_sql_select(sql.query)
    if select is None or any(value for key, value in select.args.items() if key not in _SELECT_ARGS):
        return OmissionReason.UNSUPPORTED_QUERY
    if sum(1 for _ in select.find_all(exp.Select)) != 1:
        return OmissionReason.UNSUPPORTED_QUERY
    source = extract_sql_source_view(select)
    if source is None:
        return OmissionReason.UNSUPPORTED_QUERY
    view, alias = source
    where = select.args.get("where")
    if not _supported_filters(where, view, alias):
        return OmissionReason.UNSUPPORTED_QUERY

    limit = select.args.get("limit")
    sql_limit = None
    if limit is not None:
        if not isinstance(limit, exp.Limit) or not isinstance(limit.expression, exp.Literal):
            return OmissionReason.UNSUPPORTED_QUERY
        if not limit.expression.is_int or not row_count <= int(limit.expression.this) <= MAX_SAFE_INTEGER:
            return OmissionReason.UNSUPPORTED_QUERY
        sql_limit = int(limit.expression.this)

    if len(select.expressions) != len(columns) or len(evidence.sql_metadata) != len(columns):
        return OmissionReason.UNSUPPORTED_METRIC
    metadata_list = evidence.sql_metadata
    for projection, column, metadata in zip(select.expressions, columns, metadata_list):
        if metadata != build_sql_projection_metadata(projection, column, view, alias):
            return OmissionReason.INVALID_EVIDENCE
    if not _supported_order(select.args.get("order"), metadata_list, view, alias):
        return OmissionReason.UNSUPPORTED_QUERY
    if build_sql_provenance(evidence) != [view]:
        return OmissionReason.INVALID_EVIDENCE

    scope = QueryScope(row_count=row_count, has_filters=where is not None, sql_limit=sql_limit)
    group = select.args.get("group")
    dimensions = [metadata for metadata in metadata_list if metadata.aggregation is None]
    dimension = None
    if group is not None:
        if len(dimensions) != 1:
            return OmissionReason.UNSUPPORTED_GROUP
        dimension = _group_dimension(group, dimensions[0], view, alias)
        if dimension is None:
            return OmissionReason.UNSUPPORTED_GROUP
    elif dimensions or row_count != 1:
        return OmissionReason.UNSUPPORTED_QUERY

    aggregate_metadata = [metadata for metadata in metadata_list if metadata.aggregation is not None]
    if len(aggregate_metadata) > MAX_METRICS:
        return OmissionReason.SIZE_LIMIT
    if not aggregate_metadata:
        return OmissionReason.UNSUPPORTED_METRIC
    commerce_label = _commerce_amount_label(where, alias) if view == COMMERCE else None
    metrics = tuple(_metric(metadata, commerce_label) for metadata in aggregate_metadata)
    if None in metrics or len(set(metrics)) != len(metrics):
        return OmissionReason.UNSUPPORTED_METRIC
    metric_columns = tuple(metadata.output_name for metadata in aggregate_metadata)
    if dimension is not None:
        return _grouped_visualization(
            rows, dimensions[0].output_name, metric_columns, dimension, metrics, view, scope,
        )

    kpis = []
    for column, metric in zip(metric_columns, metrics):
        value = _display_value(rows[0][column], metric)
        if value is None:
            return OmissionReason.INVALID_VALUE
        kpis.append(KpiValue(metric=metric, value=value))
    return KpiVisualization(
        type="kpi", title=metrics[0].label if len(metrics) == 1 else "주요 집계",
        source_views=(view,), scope=scope, data=tuple(kpis),
    )
