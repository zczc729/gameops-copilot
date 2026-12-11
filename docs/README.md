# 기술 문서

## 도메인과 실행

| 주제 | 자료 |
| --- | --- |
| 게임·DB 설계 | [게임 규칙](game_rules.md) · [논리 스키마](database_schema.md) · [실행 스키마](../db/schema.sql) |
| 합성 데이터와 무결성 | [사용자 행동 규칙](user_behavior_rules.md) · [사건·Ground Truth 시드](../db/seed_scenarios.sql) · [Batch 감사 도구](../scripts/verify_analysis_batch.py) · [신규 DB 검증](../reports/evaluation/GameOps_Copilot_Environment_Integration_and_Reproducibility_Report.ko.md) |
| SQL Tool | [SQLGlot Validator](../src/sql_tool/sql_validator.py) · [Executor](../src/sql_tool/sql_executor.py) · [SQL Reader 역할](READER_PROVISIONING_6-1G-R1.md) · [SQL Reader 인증](READER_AUTH_6-1G-R2.md) |
| RAG Tool | [운영 지식 View](RAG_KNOWLEDGE_VIEW_6-2A-2.md) · [RAG Reader 역할](RAG_READER_PROVISIONING_6-2A-4A.md) · [RAG Reader 인증](RAG_READER_AUTH_6-2A-4E.md) |
| API·Visualization | [API 및 차트 응답 계약](VISUALIZATION_API_CONTRACT.md) · [Visualization 설계와 검증](../reports/evaluation/GameOps_Copilot_Visualization_Implementation_and_Test_Report.ko.md) · [API Remediation](../reports/evaluation/GameOps_Copilot_API_Remediation_and_Regression_Report.ko.md) |
| Frontend | [Frontend 실행·테스트](../frontend/README.md) · [실제 API/브라우저 연결](../reports/evaluation/GameOps_Copilot_Frontend_Integration_Test_Report.ko.md) · [저장 응답 기반 Phase 8D](../reports/evaluation/GameOps_Copilot_Frontend_Remediation_and_Regression_Report.ko.md) |
| 재현성 | [Apple Silicon Quick Start](QUICK_START.md) · [공개본 테스트 계약](TESTING.md) · [외부 의존성과 자산](THIRD_PARTY.md) |

## 아키텍처와 처리 흐름

| 자료 | 형식 |
| --- | --- |
| System Architecture | [PNG](architecture/GameOps_Copilot_System_Architecture.png) · [SVG](architecture/GameOps_Copilot_System_Architecture.svg) |
| Agent Workflow | [PNG](architecture/GameOps_Copilot_Agent_Workflow.png) · [SVG](architecture/GameOps_Copilot_Agent_Workflow.svg) |
| Text-to-SQL Pipeline | [PNG](architecture/GameOps_Copilot_Text_to_SQL_Pipeline.png) · [SVG](architecture/GameOps_Copilot_Text_to_SQL_Pipeline.svg) |
| RAG Pipeline | [PNG](architecture/GameOps_Copilot_RAG_Pipeline.png) · [SVG](architecture/GameOps_Copilot_RAG_Pipeline.svg) |
| Evidence & Answer Pipeline | [PNG](architecture/GameOps_Copilot_Answer_Pipeline.png) · [SVG](architecture/GameOps_Copilot_Answer_Pipeline.svg) |
| Evidence Processing Comparison | [PNG](architecture/GameOps_Copilot_Evidence_Processing_Comparison.png) · [SVG](architecture/GameOps_Copilot_Evidence_Processing_Comparison.svg) |

Answer Pipeline의 추론 설정은 temperature 0 기준이며, 모델 응답의 반복 일치 여부는 이 도표의 검증 범위 밖입니다.

<details>
<summary>LangGraph 분기와 인프라 연결 (Mermaid)</summary>

```mermaid
flowchart TD
    UI["React · Vite · Recharts"] --> API["FastAPI · 단일 Uvicorn Worker"]
    API --> S["AgentService · 동시 실행 1건"]
    S --> R["LangGraph Router"]
    R -->|SQL 또는 Both| G["Text-to-SQL"]
    R -->|RAG| Q["Dense Retrieval → Reranking"]
    G -->|생성 성공| X["SQLGlot 검증 → 읽기 전용 실행"]
    G -->|SQL · 거부 또는 실패| E["Evidence Processing → Token Budget → Validation"]
    G -->|Both · 거부 또는 실패| Q
    X -->|SQL| E
    X -->|Both · SQL 처리 후| Q
    Q --> E
    E --> A["Answer Generation → Answer Provenance"]
    A --> V["AgentService · SQL 근거에서 시각화 구성"]
    V --> API
    X -. "SQL Reader · 분석 View 6개" .-> P[("PostgreSQL 16")]
    Q -. "초기화에서 RAG Reader로 문서 로드" .-> P
    Q -.-> M["BGE-M3 · Qwen3 Reranker · PyTorch MPS"]
    R -.-> O["Ollama MLX · Gemma 4 E4B"]
    G -.-> O
    A -.-> O
```

</details>

## 평가

| 주제 | 자료 |
| --- | --- |
| Text-to-SQL | [7개 모델·Prompt 비교](GameOps_Copilot_Text_to_SQL_Evaluation_Report.ko.md) · [의미 채점과 V2/V3 회귀](../reports/evaluation/GameOps_Copilot_Text_to_SQL_Regression_Evaluation_Report.ko.md) |
| 검색·Router | [검색 12문항 및 Router 통합 90문항](BENCHMARKS.md) · [초기 Router 60문항·9개 설정 비교](../reports/evaluation/GameOps_Copilot_Router_Evaluation_Report.ko.md) |
| Answer Generation | [고정 근거 60문항](../reports/evaluation/GameOps_Copilot_Answer_Generation_Evaluation_Report.ko.md) · [Answer V2/V5 회귀](../reports/evaluation/GameOps_Copilot_Answer_Regression_Evaluation_Report.ko.md) |
| Evidence Processing | [Context 형태 비교](../reports/evaluation/GameOps_Copilot_Answer_Context_Format_Evaluation_Report.ko.md) · [최종 Context·Ablation 비교](../reports/evaluation/GameOps_Copilot_Evidence_Processing_Final_Comparison_Report.ko.md) |
| 최종 End-to-End | [Strict·Final 및 실패 분석](../reports/evaluation/GameOps_Copilot_Final_End_to_End_Regression_Evaluation_Report.ko.md) · [API 실제 응답 Smoke](../reports/evaluation/GameOps_Copilot_API_Smoke_Test_Report.ko.md) |
| 공개 평가 입력 | [SQL 50](../data/evaluation/text_to_sql_questions_v1.json) · [RAG 12](../data/evaluation/rag_retrieval_questions_v1.json) · [Router 60](../data/evaluation/router_questions_v2.json) · [Answer 60](../data/evaluation/answer_generation_questions_v1.json) · [E2E 30](../data/evaluation/end_to_end_questions_v1.json) |

## 보관 자료

평가 보고서는 당시 기록을 바탕으로 만든 공개판입니다. 내부 경로·시스템 식별자·요청 ID와 비공개 자료 링크를 정리했습니다. 원자료의 파일명과 Run ID는 측정 출처를 구분할 때 사용합니다. 보관된 원응답, 공식 DB dump·검증 Manifest, 실행별 로그·체크섬과 해당 시점의 소스가 필요한 시험은 공개본 기본 테스트 계약에서 다룹니다. [역사적 재현 의존성](TESTING.md#역사적-재현과-추가-검증)
