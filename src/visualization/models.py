"""차트 라이브러리와 독립적인 공개 시각화 응답 계약."""

from datetime import date
from decimal import Decimal
from math import isfinite
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator


MAX_SAFE_INTEGER = 2**53 - 1
MAX_ROWS = 50
MAX_METRICS = 6

Unit = Literal["count", "KRW", "seconds", "stamina", "power", "ratio"]
Aggregation = Literal["count", "sum", "avg", "min", "max"]
SourceView = Literal[
    "ops.v_stage_attempt_details",
    "ops.v_session_details",
    "ops.v_crash_event_details",
    "ops.v_commerce_events",
    "ops.v_user_payment_summary",
    "ops.v_user_cohort_base",
]
Label = Annotated[str, Field(min_length=1, max_length=120)]
CategoryKey = Annotated[str, Field(min_length=1, max_length=64)]
RowCount = Annotated[int, Field(ge=1, le=MAX_ROWS)]
SafeLimit = Annotated[int, Field(ge=1, le=MAX_SAFE_INTEGER)]


def _check_number(value: int | float) -> int | float:
    if not -MAX_SAFE_INTEGER <= value <= MAX_SAFE_INTEGER or not isfinite(value):
        raise ValueError("Value is outside the visualization number range.")
    return value


SafeNumber = Annotated[
    int | float,
    Field(ge=-MAX_SAFE_INTEGER, le=MAX_SAFE_INTEGER),
    AfterValidator(_check_number),
]


def _check_decimal_text(value: str) -> str:
    number = Decimal(value)
    if number.copy_abs() > MAX_SAFE_INTEGER:
        raise ValueError("Value is outside the visualization number range.")
    return value


ExactDecimal = Annotated[
    str,
    Field(
        max_length=80,
        pattern=r"^-?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]{1,3})?$",
        description="손실 없이 표시할 PostgreSQL Decimal 문자열",
    ),
    AfterValidator(_check_decimal_text),
]
DisplayValue = SafeNumber | ExactDecimal


def _check_day(value: str) -> str:
    date.fromisoformat(value)
    return value


Day = Annotated[
    str,
    Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", json_schema_extra={"format": "date"}),
    AfterValidator(_check_day),
]


class _Contract(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, allow_inf_nan=False)


class QueryScope(_Contract):
    row_count: RowCount
    has_filters: bool
    sql_limit: SafeLimit | None

    @model_validator(mode="after")
    def _check_limit(self) -> Self:
        if self.sql_limit is not None and self.sql_limit < self.row_count:
            raise ValueError("SQL limit cannot be smaller than the output row count.")
        return self


class Metric(_Contract):
    label: Label
    source_column: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,62}$")] | None
    aggregation: Aggregation
    distinct: bool
    unit: Unit

    @model_validator(mode="after")
    def _check_aggregation(self) -> Self:
        if self.aggregation == "count" and self.unit != "count":
            raise ValueError("COUNT must use the count unit.")
        if self.distinct and (self.aggregation != "count" or self.source_column is None):
            raise ValueError("DISTINCT requires COUNT with a source column.")
        return self


class CategoryDimension(_Contract):
    type: Literal["category"]
    label: Label
    source_column: Literal["product_code", "platform", "stage_code", "result", "end_reason"]


class DayDimension(_Contract):
    type: Literal["day"]
    label: Label
    source_column: Literal[
        "started_day_kst", "ended_day_kst", "occurred_day_kst", "event_day_kst",
        "refund_completed_day_kst", "signup_day_kst", "d1_day_kst",
    ]
    timezone: Literal["Asia/Seoul"]


Dimension = Annotated[CategoryDimension | DayDimension, Field(discriminator="type")]


class _Visualization(_Contract):
    title: Label
    source_views: Annotated[tuple[SourceView, ...], Field(min_length=1, max_length=1)]
    scope: QueryScope

    def _check_rows(self, keys: tuple[str, ...]) -> None:
        if len(keys) != self.scope.row_count or len(set(keys)) != len(keys):
            raise ValueError("Data keys must be unique and match the SQL row count.")


class KpiValue(_Contract):
    metric: Metric
    value: DisplayValue


class KpiVisualization(_Visualization):
    type: Literal["kpi"]
    data: Annotated[tuple[KpiValue, ...], Field(min_length=1, max_length=MAX_METRICS)]

    @model_validator(mode="after")
    def _check_scope(self) -> Self:
        self._check_rows(("kpi",))
        return self


class BarPoint(_Contract):
    category: CategoryKey
    value: SafeNumber


class BarVisualization(_Visualization):
    type: Literal["bar"]
    dimension: CategoryDimension
    metric: Metric
    data: Annotated[tuple[BarPoint, ...], Field(min_length=1, max_length=MAX_ROWS)]

    @model_validator(mode="after")
    def _check_data(self) -> Self:
        self._check_rows(tuple(point.category for point in self.data))
        return self


class LinePoint(_Contract):
    day: Day
    value: SafeNumber
    segment_start: bool


class LineVisualization(_Visualization):
    type: Literal["line"]
    dimension: DayDimension
    metric: Metric
    data: Annotated[tuple[LinePoint, ...], Field(min_length=2, max_length=MAX_ROWS)]

    @model_validator(mode="after")
    def _check_data(self) -> Self:
        self._check_rows(tuple(point.day for point in self.data))
        previous = None
        for point in self.data:
            day = date.fromisoformat(point.day)
            if previous is not None and day <= previous:
                raise ValueError("Line days must be in ascending order.")
            segment_start = previous is None or (day - previous).days > 1
            if point.segment_start != segment_start:
                raise ValueError("Line segments must split across missing days.")
            previous = day
        return self


class TableRow(_Contract):
    key: CategoryKey
    values: Annotated[tuple[DisplayValue, ...], Field(min_length=1, max_length=MAX_METRICS)]


class TableVisualization(_Visualization):
    type: Literal["table"]
    dimension: Dimension
    metrics: Annotated[tuple[Metric, ...], Field(min_length=1, max_length=MAX_METRICS)]
    data: Annotated[tuple[TableRow, ...], Field(min_length=1, max_length=MAX_ROWS)]

    @model_validator(mode="after")
    def _check_data(self) -> Self:
        keys = tuple(row.key for row in self.data)
        self._check_rows(keys)
        if any(len(row.values) != len(self.metrics) for row in self.data):
            raise ValueError("Each table row must match the metric columns.")
        if isinstance(self.dimension, DayDimension):
            days = tuple(date.fromisoformat(key) for key in keys)
            if tuple(day.isoformat() for day in sorted(days)) != keys:
                raise ValueError("Table days must be canonical and in ascending order.")
        return self


Visualization = Annotated[
    KpiVisualization | BarVisualization | LineVisualization | TableVisualization,
    Field(discriminator="type"),
]
