from copy import deepcopy
import json

from pydantic import TypeAdapter, ValidationError
import pytest

from src.visualization.models import MAX_METRICS, MAX_ROWS, MAX_SAFE_INTEGER, Visualization


ADAPTER = TypeAdapter(Visualization)
METRIC = {"label": "세션 수", "source_column": None, "aggregation": "count", "distinct": False, "unit": "count"}
CATEGORY = {"type": "category", "label": "플랫폼", "source_column": "platform"}
DAY = {"type": "day", "label": "세션 시작일", "source_column": "started_day_kst", "timezone": "Asia/Seoul"}
SCOPES = {n: {"row_count": n, "has_filters": False, "sql_limit": None} for n in (1, 2)}
BASE = {"title": "세션 집계", "source_views": ["ops.v_session_details"]}
KPI = {**BASE, "type": "kpi", "scope": SCOPES[1], "data": [{"metric": METRIC, "value": 1}]}
BAR = {**BASE, "type": "bar", "scope": SCOPES[1], "dimension": CATEGORY, "metric": METRIC,
       "data": [{"category": "ios", "value": 4}]}
LINE = {**BASE, "type": "line", "scope": SCOPES[2], "dimension": DAY, "metric": METRIC, "data": [
    {"day": "2026-09-30", "value": 0, "segment_start": True},
    {"day": "2026-10-02", "value": 8, "segment_start": True},
]}
AVG = {**METRIC, "label": "평균 지속 시간", "aggregation": "avg", "source_column": "duration_seconds", "unit": "seconds"}
TABLE = {**BASE, "type": "table", "scope": SCOPES[1], "dimension": DAY, "metrics": [METRIC, AVG],
         "data": [{"key": "2026-09-30", "values": [1, "0.1250000000000000001"]}]}


@pytest.mark.parametrize("payload", [KPI, BAR, LINE, TABLE], ids=["kpi", "bar", "line", "table"])
def test_models_validate_and_serialize_discriminated_json(payload):
    chart = ADAPTER.validate_json(json.dumps(payload))
    assert chart.model_dump(mode="json") == payload
    assert ADAPTER.validate_json(chart.model_dump_json()) == chart


@pytest.mark.parametrize(
    ("payload", "field", "value"),
    [
        (BAR, "type", "donut"),
        (BAR, "type", "other"),
        (KPI, "data", []),
        (BAR, "data", []),
        (LINE, "data", LINE["data"][:1]),
        (TABLE, "metrics", []),
        (TABLE, "data", [{"key": "2026-09-30", "values": [1]}]),
        (TABLE, "data", [{"key": "2026-02-30", "values": [1, "1.5"]}]),
        (TABLE, "metrics", [METRIC] * (MAX_METRICS + 1)),
        (BAR, "data", [{"category": str(i), "value": 0} for i in range(MAX_ROWS + 1)]),
        (BAR, "scope", {"row_count": MAX_ROWS + 1, "has_filters": False, "sql_limit": None}),
        (LINE, "scope", {"row_count": 2, "has_filters": False, "sql_limit": 1}),
        (BAR, "source_views", ["ops.users"]),
        (KPI, "source_views", []),
        (BAR, "metric", {**METRIC, "unit": "usd"}),
        (BAR, "metric", {**METRIC, "unit": "KRW"}),
        (BAR, "metric", {**METRIC, "distinct": True}),
        (BAR, "sql", "private"),
        (BAR, "data", [{"category": "ios", "value": 4, "remark": "private"}]),
    ],
)
def test_invalid_model_fields(payload, field, value):
    with pytest.raises(ValidationError):
        ADAPTER.validate_json(json.dumps({**payload, field: value}))


@pytest.mark.parametrize("field", ["type", "title", "scope", "data", "source_views", "dimension", "metric"])
def test_missing_required_fields(field):
    with pytest.raises(ValidationError):
        ADAPTER.validate_json(json.dumps({key: value for key, value in BAR.items() if key != field}))


@pytest.mark.parametrize("value", [True, None, "9", "NaN", MAX_SAFE_INTEGER + 1, -MAX_SAFE_INTEGER - 1, float("nan"), float("inf")])
def test_coordinate_types_and_js_range(value):
    with pytest.raises(ValidationError):
        ADAPTER.validate_json(json.dumps({**BAR, "data": [{"category": "ios", "value": value}]}))


@pytest.mark.parametrize("value", ["Infinity", "9.2.4", "1E-1000", "9007199254740992", "1" * 81, None])
def test_decimal_display_value_is_finite_bounded_and_required(value):
    with pytest.raises(ValidationError):
        ADAPTER.validate_json(json.dumps({**KPI, "data": [{"metric": AVG, "value": value}]}))


@pytest.mark.parametrize(
    ("payload", "data"),
    [
        (BAR, BAR["data"] * 2),
        (LINE, LINE["data"][::-1]),
        (LINE, LINE["data"][:1] * 2),
        (LINE, [LINE["data"][0], {**LINE["data"][1], "segment_start": False}]),
        (LINE, [LINE["data"][0], {**LINE["data"][1], "day": "2026-10-01"}]),
        (TABLE, TABLE["data"] * 2),
    ],
)
def test_duplicates_order_and_gaps(payload, data):
    broken = {**deepcopy(payload), "data": data, "scope": SCOPES[2]}
    with pytest.raises(ValidationError):
        ADAPTER.validate_json(json.dumps(broken))


def test_openapi_discriminator_excludes_deferred_types():
    schema = ADAPTER.json_schema()
    assert schema["discriminator"]["propertyName"] == "type"
    assert set(schema["discriminator"]["mapping"]) == {"kpi", "bar", "line", "table"}
