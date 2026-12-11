"""샘플 질문을 SQL로 생성하고 허용된 `ops` 분석 View를 읽기 전용으로 조회한다."""

from src.agent.llm_client import create_llm_client
from src.agent.text_to_sql import generate_sql
from src.agent.schema_context import get_schema_context
from src.sql_tool.reader_engine import create_sql_reader_engine
from src.sql_tool.sql_executor import execute_read_query

schema_context = get_schema_context()

questions = [
    "iOS 사용자는 총 몇 명이야?",
    "스테이지 1-3에서 패배한 전투는 몇 건이야?",
    "플랫폼별 평균 접속 시간은 몇 초야?",
    "iOS 1.1.0에서 강제 종료가 몇 건 발생했어?",
    "결제 등급별 사용자 수를 알려줘.",
    "상품별 성공 결제 금액을 알려줘.",
    "환불 사유별 완료된 환불 금액을 알려줘.",
]

client = create_llm_client()

sql_engine = create_sql_reader_engine()

try:
    
    for question in questions:
        print("질문 :", question)
        print()

        sql = generate_sql(client, question, schema_context)

        print("생성된 SQL :", sql)
        print()

        result = execute_read_query(sql_engine, sql)

        print("columns :", result.columns)
        print("rows :", result.rows)
        print("truncated :", result.truncated)
        print()

        print("-------------------------------------------")

finally:
    sql_engine.dispose()
