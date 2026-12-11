from dataclasses import dataclass, asdict
import json
from decimal import (
    Context,
    Decimal,
    DecimalException,
    DivisionByZero,
    InvalidOperation,
    Overflow,
    ROUND_HALF_EVEN,
    Underflow,
)
from typing import Literal, Optional, List, Any, Dict
from src.agent.semantic_metadata import SQLProjectionMetadata

# Unconstrained PostgreSQL NUMERIC allows this many digits on each side.
_MAX_INTEGER_DIGITS = 131_072
_MAX_FRACTIONAL_DIGITS = 16_383
_MAX_INPUT_DIGITS = _MAX_INTEGER_DIGITS + _MAX_FRACTIONAL_DIGITS
_MAX_INTEGER_BITS = 435_412  # Bit length of the largest supported integer.
_MIN_PRECISION = 28


@dataclass
class ComputationResult:
    """원본 SQL 근거로부터 계산된 보조 값을 보존한다."""

    operation: Literal[
        "seconds_to_minutes",
        "seconds_to_hours",
        "ratio_to_percentage",
    ]
    row_index: int
    column_name: str
    original_value: Decimal
    original_unit: str
    computed_value: Decimal
    computed_unit: str


def normalize_numeric_value(
    value: Any,
) -> Optional[Decimal]:
    """지원하는 숫자 자료형을 Decimal로 정규화한다."""

    if isinstance(value, bool):
        return None

    if isinstance(value, Decimal):
        return_value = value
    elif isinstance(value, int):
        if value.bit_length() > _MAX_INTEGER_BITS:
            return None
        return_value = Decimal(value)
    elif isinstance(value, float):
        return_value = Decimal(str(value))
    else:
        return None

    if not return_value.is_finite():
        return None

    return return_value


def convert_numeric_unit(
    value: Decimal,
    operation: str,
) -> Optional[Decimal]:
    """지원하는 단위 변환 연산을 수행한다."""

    if not value.is_finite():
        return None

    if value.is_signed() and not value.is_zero():
        return None

    if operation not in (
        "seconds_to_minutes",
        "seconds_to_hours",
        "ratio_to_percentage",
    ):
        return None

    if not -_MAX_FRACTIONAL_DIGITS <= value.adjusted() < _MAX_INTEGER_DIGITS:
        return None

    # Allow the adjusted exponent to grow by 2 for percent or fall by 4 for hours.
    context = Context(
        prec=_MAX_INPUT_DIGITS,
        rounding=ROUND_HALF_EVEN,
        Emin=-_MAX_FRACTIONAL_DIGITS - 4,
        Emax=_MAX_INTEGER_DIGITS + 1,
        capitals=1,
        clamp=0,
        flags=[],
        traps=[InvalidOperation, DivisionByZero, Overflow, Underflow],
    )
    try:
        # Checking at the input's own exponent is exact. It rejects oversized
        # coefficients before as_tuple() would allocate a tuple for every digit.
        _, digits, exponent = context.quantize(value, value).as_tuple()
        if exponent < -_MAX_FRACTIONAL_DIGITS:
            return None

        # Multiplying by 100 can add two coefficient digits. A terminating
        # division by 60 or 3600 adds at most one (the factors of 3 must cancel).
        context.prec = max(_MIN_PRECISION, len(digits) + 2)
        if operation == "seconds_to_minutes":
            result = context.divide(value, 60)
        elif operation == "seconds_to_hours":
            result = context.divide(value, 3600)
        else:
            result = context.multiply(value, 100)
    except DecimalException:
        return None

    if not result.is_finite() or (result.is_zero() and not value.is_zero()):
        return None
    return result


def extract_computation_results(
    payload: Dict[str, Any],
    metadata_list: List[SQLProjectionMetadata],
) -> List[ComputationResult]:
    """SQL 근거와 의미 메타데이터를 기반으로 보조 계산을 수행한다."""

    result = []

    rows = payload["rows"]

    for index, row in enumerate(rows):
        for metadata in metadata_list:
            output_name = metadata.output_name

            value = normalize_numeric_value(row.get(output_name))

            if value is None:
                continue

            if metadata.unit == "seconds":
                operations = [
                    ("seconds_to_minutes", "minutes"),
                    ("seconds_to_hours", "hours"),
                ]
            elif (
                metadata.unit == "ratio"
                and metadata.source_view == "ops.v_stage_attempt_details"
                and metadata.source_column == "power_ratio"
                and metadata.aggregation is None
            ):
                operations = [
                    ("ratio_to_percentage", "%"),
                ]

            else:
                continue

            for operation, computed_unit in operations:
                computed_value = convert_numeric_unit(
                    value=value,
                    operation=operation,
                )

                if computed_value is None:
                    continue

                result.append(
                    ComputationResult(
                        operation=operation,
                        row_index=index,
                        column_name=output_name,
                        original_value=value,
                        original_unit=metadata.unit,
                        computed_value=computed_value,
                        computed_unit=computed_unit,
                    )
                )

    return result


def format_computation_results(
    results: List[ComputationResult],
) -> str:
    """결정론적 계산 결과를 문자열로 변환한다."""

    if not results:
        return ""

    return "[Deterministic Computation]\n" + json.dumps(
        [asdict(result) for result in results],
        ensure_ascii=False,
        default=str,
        indent=2,
    )


def group_computation_results(
    results: List[ComputationResult],
    columns: List[str],
) -> Dict[str, Any]:
    """계산 결과를 SQL 반환 컬럼과 연산별로 그룹화한다."""

    positions = {name: index for index, name in enumerate(columns)}

    groups = {}

    for record in results:
        key = (record.column_name, record.operation)

        if key not in groups:
            groups[key] = {
                "id": f"d{len(groups)}",
                "source_column_index": positions[record.column_name],
                "column_name": record.column_name,
                "operation": record.operation,
                "original_unit": record.original_unit,
                "computed_unit": record.computed_unit,
                "values": [],
            }

        groups[key]["values"].append(
            {
                "row_index": record.row_index,
                "computed_value": str(record.computed_value),
            }
        )

    return {
        "row_index_base": 0,
        "groups": list(groups.values()),
    }


def format_grouped_computation_results(
    grouped_results: Dict[str, Any],
) -> str:
    """그룹화된 결정론적 계산 결과를 Context 문자열로 변환한다."""

    if not grouped_results["groups"]:
        return ""
    
    return "[Deterministic Computation]\n" + json.dumps(
        grouped_results,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
        allow_nan=False
    )