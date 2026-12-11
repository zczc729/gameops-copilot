from typing import List

from markdown_it import MarkdownIt
from sqlglot import exp

from src.agent.evidence_processor import ProcessedAnswerEvidence
from src.sql_tool.sql_validator import (
    parse_single_statement,
    ensure_select_statement,
    ensure_no_forbidden_constructs,
    ensure_allowed_tables,
)


_MARKDOWN = MarkdownIt("commonmark")


def extract_sql_view_names(query: str) -> List[str]:
    """실제 실행 SQL에서 참조한 허용 View 이름을 추출한다."""

    ast = parse_single_statement(query)

    ensure_select_statement(ast)
    ensure_no_forbidden_constructs(ast)
    ensure_allowed_tables(ast)

    tables = ast.find_all(exp.Table)

    values = []

    for table in tables:
        values.append(f"{table.db}.{table.name}")

    return list(dict.fromkeys(values))


def build_sql_provenance(
    evidence: ProcessedAnswerEvidence,
) -> List[str]:
    """답변 생성에 제공된 SQL 근거의 조회 출처를 구성한다."""

    sql_evidence = evidence.prepared.sql_evidence

    if sql_evidence.status != "success":
        return []

    query = sql_evidence.query

    if query is None:
        raise ValueError("Successful SQL evidence must contain an executed query.")

    return extract_sql_view_names(query)


def build_sql_limitations(
    evidence: ProcessedAnswerEvidence,
) -> List[str]:
    """SQL 근거의 잘림 상태와 제공 범위를 안내 문구로 구성한다."""

    completeness = evidence.sql_completeness

    if completeness is None:
        return []

    limitations = []

    if completeness.executor_truncated:
        limitations.append(
            "SQL Executor의 반환 제한으로 일부 조회 결과가 제외되었습니다."
        )

    if completeness.context_truncated:
        limitations.append(
            f"답변 Context의 크기 제한으로 반환된 "
            f"{completeness.executor_returned_row_count}개 행 중 "
            f"{completeness.included_row_count}개 행만 제공되었습니다."
        )

    if completeness.executor_truncated and not completeness.context_truncated:
        limitations.append(
            f"Executor가 반환한 {completeness.executor_returned_row_count}개 행이 "
            "모두 답변 생성에 제공되었습니다."
        )

    return limitations


def render_answer_with_provenance(
    answer: str,
    evidence: ProcessedAnswerEvidence,
) -> str:
    """자유서술 답변에 시스템 확인 정보를 추가한다."""

    sources = build_sql_provenance(evidence)
    limitations = build_sql_limitations(evidence)

    if not sources and not limitations:
        return answer

    lines = ["## 시스템 확인 정보"]

    if sources:
        lines.extend(["", "**SQL 조회 출처**", ""])
        lines.extend(f"- `{source}`" for source in sources)

    if limitations:
        lines.extend(["", "**근거 제공 범위**", ""])
        lines.extend(f"- {limitation}" for limitation in limitations)

    separator = "\n\n"
    # A top-level fence is the final token only if it absorbs the appended heading.
    # Unindented headings already end fences inside block quotes and list items.
    last_token = _MARKDOWN.parse(answer + separator + lines[0])[-1]
    if last_token.type == "fence" and last_token.level == 0:
        newline = "" if answer.endswith(("\n", "\r")) else "\n"
        separator = newline + last_token.markup + separator

    return answer + separator + "\n".join(lines)
