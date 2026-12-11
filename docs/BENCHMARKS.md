# RAG 검색 및 Router 역사적 벤치마크

## RAG Retrieval

저장된 실험 `bge_retriever_v1.json`의 두 조건을 대조했습니다. PostgreSQL 운영 지식 View에서 읽은 합성 문서 6개를 대상으로, 12개 검색 질문의 정답이나 관련 문서 순위를 평가했습니다. Dense는 BGE-M3, 리랭킹은 Qwen3-Reranker-0.6B를 사용했습니다. 응답 생성은 측정 구간 밖입니다. [질문과 검색 Ground Truth](../data/evaluation/rag_retrieval_questions_v1.json) · [RAG View](RAG_KNOWLEDGE_VIEW_6-2A-2.md)

| 조건 | Hit@1 | Hit@3 | MRR |
| --- | ---: | ---: | ---: |
| Dense | 11/12 | 12/12 | 0.9583 |
| Dense + Reranker | 12/12 | 12/12 | 1.0000 |

같은 6문서·12질문의 소규모 결과입니다. 최종 E2E의 필수 문서 평가에서는 실제 검색에 진입한 16개 질문과 전체 필수 문서 문항 17개를 각각 집계했습니다. 그 지표는 E2E 보고서에서 확인할 수 있습니다. [최종 E2E RAG 평가](../reports/evaluation/GameOps_Copilot_Final_End_to_End_Regression_Evaluation_Report.ko.md)

## Router 회귀

저장 실행 `20261207_115118_c906a4ca2e89`에서 E4B, Ollama 0.40.21 MLX, Context 8,192, temperature 0, reasoning `none`, 출력 최대 512로 비교했습니다. 각 군은 Router 60문항과 기존 E2E 30문항의 질문만 대상으로 실행했습니다. 아래 정확도는 유효성 검사 후 확정한 경로를 계획 문항 기준으로 집계합니다. [Router 평가 실행기](../try_router_regression_benchmark.py) · [초기 Router 60문항 보고서](../reports/evaluation/GameOps_Copilot_Router_Evaluation_Report.ko.md)

| 군 | 기존 Router | E2E 질문 부분집합 | 통합 | 응답 형식 계약 |
| --- | ---: | ---: | ---: | ---: |
| V1 + `json_object` | 59/60 (98.3%) | 27/30 (90.0%) | 86/90 (95.6%) | 88/90 |
| V4 + `json_object` | 57/60 | 26/30 | 83/90 | 87/90 |
| V4 + `json_schema` | 57/60 | 25/30 | 82/90 | 90/90 |

V4 JSON Schema는 형식 성공이 90/90이었지만 경로 정확도가 낮아 운영은 V1을 유지했습니다. 최초 60문항 벤치마크의 E4B 59/60에는 프롬프트 버전 기록이 없습니다. Graph 전체를 실행한 최종 E2E의 Router 27/30과 Strict 15/30·Final 17/30은 별도 실행에서 관측됐습니다. 최종 E2E의 복합 질문 10개 중 두 하위 질문에서 원본 조건을 보존한 문항은 6개였습니다. 위 표는 기존 개발 문항의 경로 분류를 집계합니다. [최종 E2E](../reports/evaluation/GameOps_Copilot_Final_End_to_End_Regression_Evaluation_Report.ko.md)
