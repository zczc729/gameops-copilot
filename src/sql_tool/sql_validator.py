"""SQLGlot AST 허용 목록으로 단일 PostgreSQL SELECT의 조회 범위를 제한한다."""

import sqlglot
from sqlglot.errors import ParseError, TokenError, UnsupportedError
from sqlglot import exp

# DB의 뷰 SELECT 권한과 함께 적용한다. 원본 테이블과 숨은 스키마는 허용하지 않는다.
ALLOWED_VIEWS = {
    ("ops", "v_user_payment_summary"),
    ("ops", "v_stage_attempt_details"),
    ("ops", "v_session_details"),
    ("ops", "v_user_cohort_base"),
    ("ops", "v_crash_event_details"),
    ("ops", "v_commerce_events"),
}

# SQLGlot은 FROM 절에서 쉼표로 연결된 입력도 Join으로 파싱한다.
FORBIDDEN_EXPRESSIONS = (exp.With, exp.Lock, exp.Into, exp.Cast, exp.Join)

ALLOWED_FUNCTION_TYPES = (
    exp.Count,
    exp.Sum,
    exp.Avg,
    exp.Min,
    exp.Max,
)

WHERE_LOGICAL_TYPES = (exp.And, exp.Or)
WHERE_ONLY_NODE_TYPES = (
    exp.GT,
    exp.GTE,
    exp.LT,
    exp.LTE,
    exp.NEQ,
    *WHERE_LOGICAL_TYPES,
    exp.Paren,
)
PARENTHESIZED_CONDITION_TYPES = (exp.EQ, exp.Exists, exp.Boolean, *WHERE_ONLY_NODE_TYPES)

ALLOWED_AST_NODE_TYPES = (
    # SELECT 기본 구조
    exp.Select,
    exp.From,
    exp.Table,
    exp.Identifier,
    exp.Column,
    exp.Star,
    exp.Literal,
    exp.Alias,
    # 조건, 그룹화 및 정렬
    exp.Where,
    exp.EQ,
    *WHERE_ONLY_NODE_TYPES,
    exp.Group,
    exp.Order,
    exp.Ordered,
    exp.Limit,
    # 서브쿼리
    exp.Exists,
    exp.Subquery,
    # 허용된 집계 함수
    exp.Count,
    exp.Distinct,
    exp.Sum,
    exp.Avg,
    exp.Min,
    exp.Max,
    exp.Boolean,
)


class SQLValidationError(ValueError):
    """입력 SQL이 파싱·허용 목록·PostgreSQL 변환 검증에 실패했음을 나타낸다."""

    pass


def parse_single_statement(sql: str):
    """PostgreSQL 방언으로 SQL을 파싱해 유효한 문장 하나의 AST를 반환한다.

    Args:
        sql: 파싱할 SQL 문자열. SELECT 여부와 접근 대상은 별도로 검증한다.

    Returns:
        단일 문장의 SQLGlot Expression.

    Raises:
        SQLValidationError: 빈 입력, 파싱·토큰 오류, 다중 문장 또는 유효 AST 부재.
    """
    if not sql.strip():
        raise SQLValidationError("SQL이 비어 있습니다.")

    try:
        parse_result = sqlglot.parse(sql, read="postgres")
    except (ParseError, TokenError) as exc:
        raise SQLValidationError("SQL 파싱 실패") from exc

    if len(parse_result) != 1:
        raise SQLValidationError("SQL 문장은 하나만 허용합니다.")

    if parse_result[0] is None:
        raise SQLValidationError("유효한 SQL 문장이 없습니다.")

    return parse_result[0]


def ensure_select_statement(ast: exp.Expression) -> None:
    """
    AST의 최상위 문장이 SELECT인지 검증한다. UNION 등은 허용하지 않는다.

    Args:
        ast: SQLGlot으로 파싱한 AST.

    Raises:
        SQLValidationError: 최상위 문장이 SELECT가 아닌 경우.
    """
    if not isinstance(ast, exp.Select):
        raise SQLValidationError("SELECT 문장만 허용합니다.")


def ensure_allowed_tables(ast: exp.Expression) -> None:
    """
    서브쿼리를 포함한 모든 조회 대상이 스키마까지 명시된 허용 뷰인지 검증한다.

    Args:
        ast: 검사할 SQLGlot AST.

    Raises:
        SQLValidationError: 대상 부재, DB 이름 명시 또는 허용 목록 밖의 대상 참조.
    """
    tables = list(ast.find_all(exp.Table))

    if not tables:
        raise SQLValidationError("조회 대상 테이블 또는 뷰가 없습니다.")

    for table in tables:
        if table.catalog:
            raise SQLValidationError(
                f"데이터베이스 이름을 명시한 조회는 허용하지 않습니다: {table.catalog}"
            )

        table_info = (table.db, table.name)

        if table_info not in ALLOWED_VIEWS:
            raise SQLValidationError(
                f"허용되지 않은 테이블 또는 뷰입니다: {table.sql()}"
            )


def ensure_no_forbidden_constructs(ast: exp.Expression) -> None:
    """
    AST 전체에서 CTE·잠금·SELECT INTO·명시적 형변환·JOIN을 거부한다.

    Args:
        ast: 검사할 SQLGlot AST.

    Raises:
        SQLValidationError: 금지된 구문이 하나라도 존재하는 경우.
    """

    for expression in FORBIDDEN_EXPRESSIONS:
        if ast.find(expression) is not None:
            raise SQLValidationError(
                f"허용되지 않은 SQL 구문입니다: {expression.__name__}"
            )


def ensure_allowed_functions(ast: exp.Expression) -> None:
    """
    허용된 집계 함수만 통과시킨다. EXISTS와 중위 AND·OR는 별도로 처리한다.

    Args:
        ast: 검사할 SQLGlot AST.

    Raises:
        SQLValidationError: 허용되지 않은 함수가 존재하는 경우.
    """

    nodes = list(ast.find_all(exp.Func))

    for node in nodes:
        if isinstance(node, exp.Exists):
            continue

        # SQLGlot은 중위 연산과 달리 "AND"(...)·"OR"(...) 호출에 토큰 위치를 기록한다.
        if type(node) in WHERE_LOGICAL_TYPES and "start" not in node.meta:
            continue

        if not isinstance(node, ALLOWED_FUNCTION_TYPES):
            raise SQLValidationError(f"허용되지 않은 SQL 함수입니다: {node.sql_name()}")


def validate_sql(sql: str) -> str:
    """
    단일 SELECT에 허용 목록 검증을 적용하고 PostgreSQL SQL로 정규화한다.

    Args:
        sql: 검증할 SQL 문자열.

    Returns:
        모든 검증을 통과한 PostgreSQL SQL 문자열. 원문과 공백·표현이 다를 수 있다.

    Raises:
        SQLValidationError: 파싱·구문·대상·함수·AST 검증 또는 엄격한 SQL 변환 실패.
    """

    ast = parse_single_statement(sql)

    ensure_select_statement(ast)

    ensure_no_forbidden_constructs(ast)

    ensure_allowed_tables(ast)

    ensure_allowed_functions(ast)

    ensure_allowed_ast_nodes(ast)

    try:
        return ast.sql(
            dialect="postgres",
            unsupported_level=sqlglot.ErrorLevel.RAISE,
        )
    except UnsupportedError as exc:
        raise SQLValidationError(
            "SQL을 PostgreSQL 구문으로 안전하게 변환할 수 없습니다."
        ) from exc


def ensure_allowed_ast_nodes(ast: exp.Expression) -> None:
    """
    AST 전체의 노드 타입, WHERE 전용 노드의 위치와 GROUP BY 키를 검사한다.

    Args:
        ast: 검사할 SQLGlot AST. 서브쿼리의 자식 노드도 검사한다.

    Raises:
        SQLValidationError: 허용되지 않은 노드 타입·위치·괄호 그룹화가 존재하는 경우.
    """

    # 하위 클래스까지 암묵적으로 허용하지 않아 새 AST 타입도 기본적으로 차단한다.
    for node in ast.walk():
        node_type = type(node)
        if node_type not in ALLOWED_AST_NODE_TYPES:
            raise SQLValidationError(
                f"허용되지 않은 SQL AST 노드입니다: {node_type.__name__}"
            )

        if node_type is exp.Distinct and not (
            type(node.parent) is exp.Count
            and node.arg_key == "this"
            and set(node.args) == {"expressions"}
            and len(node.expressions) == 1
            and type(node.expressions[0]) is exp.Column
            and type(node.expressions[0].this) is exp.Identifier
        ):
            raise SQLValidationError("DISTINCT는 COUNT의 단일 컬럼 인수로만 허용합니다.")

        if node_type is exp.Group:
            ensure_plain_group_by(node)

        if node_type not in WHERE_ONLY_NODE_TYPES:
            continue

        # 안쪽 SELECT의 출력식 등에서 바깥 SELECT의 WHERE까지 거슬러 올라가지 않는다.
        # Where의 유일한 자식은 조건식(this)이며, SELECT의 where 절인지도 확인한다.
        where = node.find_ancestor(exp.Where, exp.Select)
        if not (
            type(where) is exp.Where
            and type(where.parent) is exp.Select
            and where.arg_key == "where"
        ):
            raise SQLValidationError(
                f"허용되지 않은 SQL AST 노드입니다: {node_type.__name__} "
                "(SELECT의 WHERE 조건식에서만 허용)"
            )

        if node_type is exp.Paren and type(node.this) not in PARENTHESIZED_CONDITION_TYPES:
            raise SQLValidationError("허용되지 않은 SQL AST 노드입니다: Paren (조건식 그룹화만 허용)")


def ensure_plain_group_by(group: exp.Group) -> None:
    """SELECT의 GROUP BY에는 수정자 없이 입력 컬럼 참조만 허용한다."""
    if (
        type(group.parent) is not exp.Select
        or group.arg_key != "group"
        or set(group.args) != {"expressions"}
    ):
        raise SQLValidationError("허용되지 않은 SQL 구문입니다: Group")

    if not group.expressions or any(
        type(key) is not exp.Column or type(key.this) is not exp.Identifier
        for key in group.expressions
    ):
        raise SQLValidationError("GROUP BY에는 컬럼 참조만 허용합니다.")

    # 출력 별칭을 통한 그룹화 식 참조를 막는다. 한정된 이름은 입력 컬럼을 참조한다.
    output_aliases = {
        projection.alias.lower()
        for projection in group.parent.expressions
        if type(projection) is exp.Alias
    }
    if any(not key.table and key.name.lower() in output_aliases for key in group.expressions):
        raise SQLValidationError("GROUP BY에는 SELECT 출력 별칭을 허용하지 않습니다.")
