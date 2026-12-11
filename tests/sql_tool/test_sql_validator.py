"""SQL 허용 목록과 차단 정책, 파싱·재생성의 의미 보존을 검증한다."""

import pytest
from sqlglot import exp
import sqlglot
from sqlglot.errors import UnsupportedError

from src.sql_tool.sql_validator import (
    SQLValidationError,
    parse_single_statement,
    ensure_select_statement,
    ensure_allowed_tables,
    ensure_no_forbidden_constructs,
    ensure_allowed_functions,
    validate_sql,
    ensure_allowed_ast_nodes,
)


def test_parse_single_statement_accepts_valid_sql():
    result = parse_single_statement("SELECT 1")

    assert isinstance(result, exp.Select)
    assert not isinstance(result, list)


@pytest.mark.parametrize(
    "sql",
    [
        "",
        "   \n  ",
        "SELECT 1; SELECT 2",
        ";",
        "SELECT (",
    ],
)
def test_parse_single_statement_rejects_invalid_sql(sql):
    with pytest.raises(SQLValidationError):
        parse_single_statement(sql)


def test_ensure_select_statement_accepts_select():
    ast = parse_single_statement("SELECT 1")
    ensure_select_statement(ast)


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM ops.users",
        "UPDATE ops.users SET user_id = 1",
        "CREATE TABLE example (id INT)",
        "SELECT 1 UNION SELECT 2",
    ],
)
def test_ensure_select_statement_rejects_non_select(sql):
    ast = parse_single_statement(sql)

    with pytest.raises(SQLValidationError):
        ensure_select_statement(ast)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM ops.v_user_payment_summary",
        "SELECT * FROM ops.v_stage_attempt_details",
        "SELECT COUNT(*) FROM ops.v_user_payment_summary",
    ],
)
def test_ensure_allowed_tables_accepts_allowed_views(sql):
    ast = parse_single_statement(sql)

    ensure_allowed_tables(ast)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "SELECT * FROM ops.users",
        "SELECT * FROM v_user_payment_summary",
        "SELECT * FROM gameops.ops.v_user_payment_summary",
        "SELECT * FROM ops.v_user_payment_summary JOIN ops.users ON TRUE",
        "SELECT * FROM ops.v_user_payment_summary WHERE EXISTS (SELECT 1 FROM ops.users)",
    ],
)
def test_ensure_allowed_tables_rejects_disallowed_tables(sql):
    ast = parse_single_statement(sql)
    with pytest.raises(SQLValidationError):
        ensure_allowed_tables(ast)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "SELECT * FROM ops.v_user_payment_summary",
        "SELECT COUNT(*) FROM ops.v_stage_attempt_details",
    ],
)
def test_ensure_no_forbidden_constructs_accepts_valid_sql(sql):
    ast = parse_single_statement(sql)

    ensure_no_forbidden_constructs(ast)


@pytest.mark.parametrize(
    "sql",
    [
        # 일반 CTE와 재귀 CTE를 모두 차단한다.
        "WITH temp AS (SELECT 1) SELECT * FROM temp",
        "WITH RECURSIVE nums AS (SELECT 1) SELECT * FROM nums",
        # 잠금 구문
        "SELECT * FROM ops.v_user_payment_summary FOR UPDATE",
        "SELECT * FROM ops.v_user_payment_summary FOR SHARE",
        # 영구·임시 테이블을 만드는 SELECT INTO를 모두 차단한다.
        "SELECT * INTO report FROM ops.v_user_payment_summary",
        "SELECT * INTO TEMP TABLE report FROM ops.v_user_payment_summary",
    ],
)
def test_ensure_no_forbidden_constructs_rejects_forbidden_sql(sql):
    ast = parse_single_statement(sql)

    with pytest.raises(SQLValidationError):
        ensure_no_forbidden_constructs(ast)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(*) FROM ops.v_user_payment_summary",
        "SELECT SUM(amount) FROM ops.v_user_payment_summary",
        "SELECT AVG(amount) FROM ops.v_user_payment_summary",
        "SELECT MIN(amount) FROM ops.v_user_payment_summary",
        "SELECT MAX(amount) FROM ops.v_user_payment_summary",
        "SELECT 1",
    ],
)
def test_ensure_allowed_functions_accepts_allowed_functions(sql):
    ast = parse_single_statement(sql)

    ensure_allowed_functions(ast)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT pg_sleep(1) FROM ops.v_user_payment_summary",
        "SELECT RANDOM() FROM ops.v_user_payment_summary",
        "SELECT MD5('test') FROM ops.v_user_payment_summary",
        "SELECT COUNT(pg_sleep(1)) FROM ops.v_user_payment_summary",
    ],
)
def test_ensure_allowed_functions_rejects_disallowed_functions(sql):
    ast = parse_single_statement(sql)

    with pytest.raises(SQLValidationError):
        ensure_allowed_functions(ast)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM ops.v_user_payment_summary",
        "SELECT user_id FROM ops.v_user_payment_summary WHERE user_id = 42",
        "SELECT COUNT(user_id) FROM ops.v_user_payment_summary",
        "SELECT COUNT(*) FROM ops.v_stage_attempt_details",
        "SELECT SUM(total_payment_krw), AVG(total_payment_krw), "
        "MIN(total_payment_krw), MAX(total_payment_krw) FROM ops.v_user_payment_summary",
        "SELECT COUNT(*) FROM ops.v_session_details",
        "SELECT session_id, platform, version_name FROM ops.v_session_details ORDER BY session_id LIMIT 5",
        "SELECT * FROM ops.v_user_cohort_base",
        "SELECT COUNT(*) FROM ops.v_user_cohort_base",
        "SELECT user_id, platform, signup_day_kst, d1_day_kst FROM ops.v_user_cohort_base ORDER BY user_id LIMIT 5",
        "SELECT * FROM ops.v_crash_event_details",
        "SELECT * FROM ops.v_commerce_events",
        "SELECT COUNT(*) FROM ops.v_crash_event_details",
        "SELECT crash_event_id, platform, version_name, stage_code, reconnect_seconds FROM ops.v_crash_event_details ORDER BY crash_event_id LIMIT 5",
        "SELECT user_id FROM (SELECT user_id FROM ops.v_user_payment_summary)",
        "SELECT (SELECT COUNT(*) FROM ops.v_session_details) AS total FROM ops.v_user_payment_summary",
    ],
)
def test_validate_sql_accepts_valid_queries(sql):
    assert sql == validate_sql(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(DISTINCT user_id) AS affected_users "
        "FROM ops.v_crash_event_details WHERE platform = 'ios'",
        "SELECT COUNT(DISTINCT session_id) AS affected_sessions FROM ops.v_crash_event_details",
        "SELECT platform, COUNT(DISTINCT user_id) AS affected_users "
        "FROM ops.v_crash_event_details GROUP BY platform",
        "SELECT COUNT(*) AS total FROM ops.v_crash_event_details",
        "SELECT COUNT(DISTINCT crash_event_id) FROM ops.v_crash_event_details",
        "SELECT COUNT(DISTINCT v_session_details.user_id) FROM ops.v_session_details",
    ],
)
def test_validate_sql_accepts_distinct_counts_and_event_count(sql):
    assert validate_sql(f"{sql};") == sql


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT platform, version_name, COUNT(*) AS total FROM ops.v_crash_event_details "
        "GROUP BY platform, version_name",
        "SELECT stage_code, COUNT(*) AS total FROM ops.v_stage_attempt_details "
        "WHERE result = 'loss' GROUP BY stage_code",
        "SELECT signup_day_kst, COUNT(*) AS total FROM ops.v_user_cohort_base GROUP BY signup_day_kst",
        "SELECT calculated_payment_grade, SUM(total_payment_krw), AVG(total_payment_krw), "
        "MIN(total_payment_krw), MAX(total_payment_krw) FROM ops.v_user_payment_summary "
        "GROUP BY calculated_payment_grade",
        "SELECT stage_code, COUNT(*) AS total FROM ops.v_stage_attempt_details "
        "WHERE result = 'loss' AND attempt_number >= 2 GROUP BY stage_code ORDER BY total DESC",
    ],
)
def test_validate_sql_accepts_plain_group_by(sql):
    assert parse_single_statement(validate_sql(sql)) == parse_single_statement(sql)


@pytest.mark.parametrize(
    "grouping",
    [
        "ALL",
        "ALL platform",
        "DISTINCT platform",
        "ROLLUP(platform)",
        "CUBE(platform)",
        "GROUPING SETS ((platform), ())",
        "platform WITH ROLLUP",
        "1",
        "MIN(platform)",
        "platform = 'ios'",
        "v_crash_event_details.*",
    ],
)
def test_validate_sql_rejects_unsupported_grouping(grouping):
    with pytest.raises(SQLValidationError):
        validate_sql(f"SELECT COUNT(*) FROM ops.v_crash_event_details GROUP BY {grouping}")


def test_validate_sql_rejects_group_by_output_expression_alias():
    sql = (
        "SELECT platform = 'ios' AS is_ios, COUNT(*) "
        'FROM ops.v_crash_event_details GROUP BY "is_ios"'
    )

    with pytest.raises(SQLValidationError, match="SELECT 출력 별칭"):
        validate_sql(sql)


@pytest.mark.parametrize("operator", [">", ">=", "<", "<=", "<>", "!="])
def test_validate_sql_accepts_where_comparisons(operator):
    prefix = "SELECT crash_event_id FROM ops.v_crash_event_details WHERE reconnect_seconds "
    normalized_operator = "<>" if operator == "!=" else operator

    assert validate_sql(f"{prefix}{operator} 60") == f"{prefix}{normalized_operator} 60"


@pytest.mark.parametrize(
    "condition",
    [
        "platform = 'ios' AND version_name = '1.1.0' AND reconnect_seconds > 60",
        "platform = 'ios' OR platform = 'android'",
        "platform = 'ios' OR platform = 'android' AND version_name = '1.1.0'",
        "(platform = 'ios' OR platform = 'android') AND version_name = '1.1.0'",
        "((platform = 'ios')) AND reconnect_seconds <= 600",
        "occurred_day_kst >= '2026-09-27' AND occurred_day_kst < '2026-09-28'",
        "occurred_at >= '2026-09-27 00:00:00+09:00' AND occurred_at < '2026-09-28 00:00:00+09:00'",
        "(EXISTS (SELECT 1 FROM ops.v_user_cohort_base "
        "WHERE signup_day_kst < '2026-09-28' AND user_id > 0))",
    ],
)
def test_validate_sql_preserves_where_conditions(condition):
    sql = f"SELECT crash_event_id FROM ops.v_crash_event_details WHERE {condition}"

    assert parse_single_statement(validate_sql(sql)) == parse_single_statement(sql)


def test_validate_sql_preserves_where_operator_precedence():
    prefix = "SELECT crash_event_id FROM ops.v_crash_event_details WHERE "
    ungrouped = validate_sql(prefix + "platform = 'ios' OR platform = 'android' AND user_id > 0")
    grouped = validate_sql(prefix + "(platform = 'ios' OR platform = 'android') AND user_id > 0")

    ungrouped_condition = parse_single_statement(ungrouped).args["where"].this
    grouped_condition = parse_single_statement(grouped).args["where"].this
    assert isinstance(ungrouped_condition, exp.Or)
    assert isinstance(ungrouped_condition.expression, exp.And)
    assert isinstance(grouped_condition, exp.And)
    assert isinstance(grouped_condition.this, exp.Paren)
    assert isinstance(grouped_condition.this.this, exp.Or)


@pytest.mark.parametrize(
    "clause",
    [
        "NOT user_id > 5",
        "user_id BETWEEN 1 AND 5",
        "user_id IN (1, 2)",
        "platform LIKE 'i%'",
        "reconnected_at IS NULL",
        "reconnected_at IS NOT NULL",
        "(NOT user_id > 5)",
        "(user_id) > 5",
        "(COUNT(*)) > 1",
        "(pg_sleep(1) = 0) AND crash_event_id > 0",
        "(CAST(user_id AS TEXT) = '1') OR crash_event_id > 0",
        "(occurred_day_kst >= DATE '2026-09-27')",
        "(EXISTS (WITH tmp AS (SELECT 1) SELECT 1 FROM tmp))",
    ],
)
def test_validate_sql_rejects_disallowed_where_conditions(clause):
    with pytest.raises(SQLValidationError):
        validate_sql(f"SELECT * FROM ops.v_crash_event_details WHERE {clause}")


@pytest.mark.parametrize("name", ["AND", "OR"])
def test_validate_sql_rejects_logical_operators_written_as_function_calls(name):
    sql = f'SELECT * FROM ops.v_crash_event_details WHERE "{name}"(user_id > 0, user_id < 100)'

    with pytest.raises(SQLValidationError, match=f"^허용되지 않은 SQL 함수입니다: {name}$"):
        validate_sql(sql)


@pytest.mark.parametrize("relation", ["ops.users", "simulation.incident_rules", "evaluation.incident_ground_truth"])
def test_validate_sql_rejects_disallowed_relations_in_grouped_exists(relation):
    sql = (
        "SELECT * FROM ops.v_crash_event_details WHERE user_id > 0 "
        f"AND (EXISTS (SELECT 1 FROM {relation} WHERE 1 <= 2))"
    )

    with pytest.raises(SQLValidationError, match="^허용되지 않은 테이블 또는 뷰입니다"):
        validate_sql(sql)


@pytest.mark.parametrize(
    "expression",
    [
        "user_id > 0",
        "user_id >= 0",
        "user_id < 100",
        "user_id <= 100",
        "user_id <> 0",
        "user_id = 1 AND crash_event_id = 2",
        "user_id = 1 OR crash_event_id = 2",
        "(user_id = 1)",
    ],
)
@pytest.mark.parametrize(
    "template",
    [
        "SELECT {} AS predicate FROM ops.v_crash_event_details",
        "SELECT crash_event_id FROM ops.v_crash_event_details ORDER BY {}",
    ],
    ids=["projection", "order-by"],
)
def test_validate_sql_rejects_where_only_expressions_in_other_clauses(expression, template):
    with pytest.raises(SQLValidationError, match="WHERE 조건식에서만 허용"):
        validate_sql(template.format(expression))


@pytest.mark.parametrize(
    "subquery",
    [
        "SELECT user_id > 0 FROM ops.v_user_cohort_base",
        "SELECT 1 FROM ops.v_user_cohort_base ORDER BY user_id = 1 OR user_id = 2",
    ],
)
def test_validate_sql_rejects_expressions_outside_inner_where(subquery):
    sql = f"SELECT * FROM ops.v_crash_event_details WHERE EXISTS ({subquery})"

    with pytest.raises(SQLValidationError, match="WHERE 조건식에서만 허용"):
        validate_sql(sql)


def test_validate_sql_rejects_join_with_compound_on_condition():
    sql = (
        "SELECT * FROM ops.v_crash_event_details JOIN ops.v_session_details "
        "ON (v_crash_event_details.user_id = v_session_details.user_id "
        "OR v_crash_event_details.session_id >= v_session_details.session_id)"
    )

    with pytest.raises(SQLValidationError, match=r"^허용되지 않은 SQL 구문입니다: Join$"):
        validate_sql(sql)


@pytest.mark.parametrize("join_type", ["INNER", "LEFT", "RIGHT", "FULL"])
def test_validate_sql_rejects_key_based_joins_between_allowed_views(join_type):
    sql = (
        "SELECT * FROM ops.v_user_payment_summary "
        f"{join_type} JOIN ops.v_stage_attempt_details "
        "ON v_user_payment_summary.user_id = v_stage_attempt_details.user_id"
    )

    with pytest.raises(SQLValidationError, match=r"^허용되지 않은 SQL 구문입니다: Join$"):
        validate_sql(sql)


@pytest.mark.parametrize(
    "join_clause",
    [
        pytest.param("CROSS JOIN ops.v_stage_attempt_details", id="cross"),
        pytest.param("NATURAL JOIN ops.v_stage_attempt_details", id="natural"),
        pytest.param(", ops.v_stage_attempt_details", id="comma"),
        pytest.param(", (SELECT * FROM ops.v_stage_attempt_details) AS s", id="comma-derived-table"),
        pytest.param("JOIN ops.v_stage_attempt_details ON TRUE", id="on-true"),
        pytest.param("JOIN ops.v_stage_attempt_details USING (user_id)", id="using"),
        pytest.param("JOIN ops.v_user_payment_summary AS other USING (user_id)", id="self"),
        pytest.param("JOIN ops.users USING (user_id)", id="disallowed-table"),
        pytest.param(
            "JOIN LATERAL (SELECT * FROM ops.v_stage_attempt_details) AS s ON TRUE",
            id="lateral",
        ),
    ],
)
def test_validate_sql_rejects_other_join_forms(join_clause):
    sql = f"SELECT * FROM ops.v_user_payment_summary {join_clause}"

    with pytest.raises(SQLValidationError, match=r"^허용되지 않은 SQL 구문입니다: Join$"):
        validate_sql(sql)


@pytest.mark.parametrize(
    "sql",
    [
        pytest.param(
            "SELECT * FROM ops.v_session_details WHERE EXISTS ("
            "SELECT 1 FROM ops.v_user_payment_summary JOIN ops.v_stage_attempt_details ON TRUE)",
            id="exists",
        ),
        pytest.param(
            "SELECT * FROM ("
            "SELECT * FROM ops.v_user_payment_summary JOIN ops.v_stage_attempt_details ON TRUE) AS s",
            id="from-subquery",
        ),
        pytest.param(
            "SELECT (SELECT COUNT(*) FROM ops.v_user_payment_summary, ops.v_stage_attempt_details) "
            "AS total FROM ops.v_session_details",
            id="scalar-subquery",
        ),
        pytest.param(
            "SELECT * FROM (ops.v_user_payment_summary JOIN ops.v_stage_attempt_details ON TRUE)",
            id="parenthesized-table",
        ),
    ],
)
def test_validate_sql_rejects_nested_joins(sql):
    with pytest.raises(SQLValidationError, match=r"^허용되지 않은 SQL 구문입니다: Join$"):
        validate_sql(sql)


def test_validate_sql_rejects_rows_from_with_multiple_functions():
    sql = "SELECT * FROM ROWS FROM (generate_series(1, 2), generate_series(3, 4))"

    with pytest.raises(SQLValidationError, match=r"^허용되지 않은 테이블 또는 뷰입니다: ROWS FROM"):
        validate_sql(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "DELETE FROM ops.users",
        "CREATE TABLE example (id INT)",
        "SELECT * FROM ops.users",
        "SELECT * FROM ops.v_user_payment_summary FOR UPDATE",
        "SELECT * INTO report FROM ops.v_user_payment_summary",
        "WITH temp AS (SELECT 1) SELECT * FROM temp",
        "SELECT pg_sleep(1) FROM ops.v_user_payment_summary",
        "SELECT 1; SELECT 2",
        "SELECT * FROM ops.sessions",
        "SELECT * FROM ops.v_rag_knowledge_documents",
        "SELECT * FROM ops.crash_events",
        "SELECT * FROM ops.v_session_details WHERE EXISTS (SELECT 1 FROM evaluation.incident_ground_truth)",
        "SELECT pg_sleep(1) FROM ops.v_session_details",
        "SELECT platform, COUNT(*) FROM ops.v_crash_event_details GROUP BY platform HAVING COUNT(*) = 1",
        "SELECT COUNT(*) FROM ops.v_crash_event_details WHERE crash_event_id > 0 HAVING COUNT(*) = 1",
        "SELECT DISTINCT platform FROM ops.v_crash_event_details WHERE crash_event_id > 0",
        "SELECT DISTINCT ON (platform) platform FROM ops.v_crash_event_details",
        "SELECT COUNT(DISTINCT user_id, session_id) FROM ops.v_crash_event_details",
        "SELECT COUNT(DISTINCT user_id = session_id) FROM ops.v_crash_event_details",
        "SELECT COUNT(DISTINCT v_crash_event_details.*) FROM ops.v_crash_event_details",
        "SELECT SUM(DISTINCT user_id) FROM ops.v_crash_event_details",
        "SELECT AVG(DISTINCT user_id) FROM ops.v_crash_event_details",
        "SELECT COUNT(DISTINCT user_id) OVER () FROM ops.v_crash_event_details",
        "SELECT * FROM ops.v_crash_event_details WHERE crash_event_id > 0; SELECT 1",
        "SELECT pg_sleep(1) FROM ops.v_crash_event_details",
    ],
)
def test_validate_sql_rejects_invalid_queries(sql):
    with pytest.raises(SQLValidationError):
        validate_sql(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT CURRENT_USER FROM ops.v_user_payment_summary",
        "SELECT CURRENT_TIMESTAMP FROM ops.v_user_payment_summary",
    ],
)
def test_validate_sql_rejects_special_expressions(sql):
    with pytest.raises(SQLValidationError):
        validate_sql(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT pg_catalog.pg_sleep(1) FROM ops.v_user_payment_summary",
        "SELECT pg_catalog.random() FROM ops.v_user_payment_summary",
        "SELECT COUNT(pg_catalog.pg_sleep(1)) FROM ops.v_user_payment_summary",
    ],
)
def test_validate_sql_rejects_schema_qualified_functions(sql):
    with pytest.raises(SQLValidationError):
        validate_sql(sql)


def test_ensure_allowed_functions_rejects_qualified_function():
    sql = "SELECT pg_catalog.pg_sleep(1) FROM ops.v_user_payment_summary"

    ast = parse_single_statement(sql)

    with pytest.raises(SQLValidationError, match="허용되지 않은 SQL 함수입니다"):
        ensure_allowed_functions(ast)


@pytest.mark.parametrize(
    "sql",
    [
        # 시스템 카탈로그 조회
        "SELECT * FROM ops.v_user_payment_summary WHERE EXISTS (SELECT 1 FROM pg_catalog.pg_class)",
        # 숨겨진 스키마 조회
        "SELECT * FROM ops.v_user_payment_summary WHERE EXISTS (SELECT 1 FROM simulation.ground_truth)",
        # 테이블 함수
        "SELECT * FROM ops.v_user_payment_summary CROSS JOIN LATERAL generate_series(1, 10) AS n",
        # 합집합 구문
        "SELECT 1 FROM ops.v_user_payment_summary UNION ALL SELECT 1 FROM ops.v_stage_attempt_details",
        # 시스템 정보 함수
        "SELECT pg_catalog.current_setting('server_version') FROM ops.v_user_payment_summary",
    ],
)
def test_validate_sql_rejects_security_probes(sql):
    with pytest.raises(SQLValidationError):
        validate_sql(sql)


def test_validate_sql_accepts_allowed_subquery():
    sql = """
            SELECT *
            FROM ops.v_user_payment_summary
            WHERE EXISTS (
                SELECT 1
                FROM ops.v_stage_attempt_details
            );
    """

    result = validate_sql(sql)

    assert parse_single_statement(result) == parse_single_statement(sql)


def test_validate_sql_rejects_forbidden_function_inside_exists():
    sql = """
        SELECT *
        FROM ops.v_user_payment_summary
        WHERE EXISTS (
            SELECT pg_sleep(1)
            FROM ops.v_stage_attempt_details
        );
    """

    with pytest.raises(SQLValidationError):
        validate_sql(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 'ops.users'::regclass FROM ops.v_user_payment_summary",
        "SELECT CAST('ops.users' AS regclass) FROM ops.v_user_payment_summary",
    ],
)
def test_validate_sql_rejects_relation_name_cast(sql):
    with pytest.raises(SQLValidationError) as exc_info:
        validate_sql(sql)



def test_ensure_allowed_ast_nodes_rejects_unknown_node():
    sql = """
        SELECT
            CASE WHEN 1 = 1 THEN 100 ELSE 0 END
        FROM ops.v_user_payment_summary;
    """

    ast = parse_single_statement(sql)

    with pytest.raises(SQLValidationError):
        ensure_allowed_ast_nodes(ast)


@pytest.mark.parametrize(
    "sql",
    [
        # 기본 SELECT
        "SELECT * FROM ops.v_user_payment_summary",
        # 집계 + WHERE + ORDER BY + LIMIT
        """
        SELECT COUNT(*) AS total
        FROM ops.v_user_payment_summary
        WHERE 1 = 1
        ORDER BY total DESC
        LIMIT 10
        """,
        # 존재 여부를 검사하는 서브쿼리
        """
        SELECT *
        FROM ops.v_user_payment_summary
        WHERE EXISTS (
            SELECT 1
            FROM ops.v_stage_attempt_details
        )
        """,
    ],
)
def test_ensure_allowed_ast_nodes_accepts_supported_nodes(sql):
    ast = parse_single_statement(sql)

    ensure_allowed_ast_nodes(ast)


def test_validate_sql_accepts_semicolon_inside_string():
    sql = """
        SELECT 'hello;world' AS message
        FROM ops.v_user_payment_summary
    """

    result = validate_sql(sql)

    assert parse_single_statement(result) == parse_single_statement(sql)


def test_validate_sql_rejects_multiple_statements_with_semicolon_in_string():

    sql = """
        SELECT 'hello;world'
        FROM ops.v_user_payment_summary;

        DELETE FROM ops.users;
    """

    with pytest.raises(SQLValidationError):
        validate_sql(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 'unfinished FROM ops.v_user_payment_summary",
        "SELECT * FROM ops.v_user_payment_summary /* unfinished",
    ],
)
def test_validate_sql_rejects_unterminated_tokens(sql):
    with pytest.raises(SQLValidationError):
        validate_sql(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(*) FROM ops.v_user_payment_summary",
        "SELECT 'hello;world' AS message FROM ops.v_user_payment_summary",
        "SELECT * FROM ops.v_user_payment_summary WHERE EXISTS (SELECT 1 FROM ops.v_stage_attempt_details)",
    ],
)
def test_sql_ast_round_trip(sql):

    ast = parse_single_statement(sql)

    normalized_sql = ast.sql(dialect="postgres")

    normalized_ast = parse_single_statement(normalized_sql)

    assert ast == normalized_ast


def test_sql_ast_strict_generation():
    sql = "SELECT COUNT(*) FROM ops.v_user_payment_summary"

    ast = parse_single_statement(sql)

    normalized_sql = ast.sql(
        dialect="postgres",
        unsupported_level=sqlglot.ErrorLevel.RAISE,
    )

    normalized_ast = parse_single_statement(normalized_sql)

    assert ast == normalized_ast


def test_sqlglot_strict_generation_rejects_unsupported():
    sql = "SELECT APPROX_DISTINCT(a, 0.1) FROM foo"

    ast = sqlglot.parse_one(sql, read="presto")

    with pytest.raises(UnsupportedError):
        ast.sql(
            dialect="hive",
            unsupported_level=sqlglot.ErrorLevel.RAISE,
        )
