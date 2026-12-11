# 외부 의존성과 자산

프로젝트 자체 코드와 자료에 별도의 재사용 라이선스를 부여하지 않았습니다. 외부 라이브러리와 모델에는 각 배포물의 라이선스가 적용됩니다.

| 외부 자산 | 출처와 조건 |
| --- | --- |
| Gemma 4 E4B 및 Ollama 태그 | 모델 카드 Apache-2.0. 로컬 Ollama 런타임에서 모델과 토크나이저를 읽습니다. [Google 모델 카드](https://huggingface.co/google/gemma-4-E4B-it) · [Ollama 태그](https://ollama.com/library/gemma4:e4b) |
| BAAI BGE-M3 | MIT. [모델 카드](https://huggingface.co/BAAI/bge-m3) |
| Qwen3-Reranker-0.6B | Apache-2.0. [모델 카드](https://huggingface.co/Qwen/Qwen3-Reranker-0.6B) |
| 평가 비교 모델 | Gemma 4 12B, Qwen 및 OmniSQL의 평가 시 사용 모델 카드는 Apache-2.0을 표기합니다. 과거 EXAONE 3.5 7.8B 비교 실행에는 별도 연구용 조건과 출력 이용 제한이 적용됩니다. [Gemma 12B](https://huggingface.co/google/gemma-4-12B-it) · [OmniSQL](https://huggingface.co/seeklhy/OmniSQL-7B) · [EXAONE 라이선스](https://huggingface.co/LGAI-EXAONE/EXAONE-3.5-7.8B-Instruct/blob/main/LICENSE) |
| Python | 감사 당시 메타데이터에서 FastAPI·SQLAlchemy·LangGraph·SQLGlot·h11은 MIT, Starlette·Uvicorn·python-dotenv는 BSD-3-Clause, OpenAI SDK·Transformers·sentence-transformers·Kiwi는 Apache-2.0 계열, psycopg는 LGPL-3.0 계열을 표시했습니다. PyTorch는 여러 라이선스 고지를 포함합니다. [의존성](../requirements.txt) · [버전 제약](../constraints-py312-macos-arm64.txt) |
| Frontend | React·Recharts·Vite·Vitest는 MIT, Lucide React 0.577.0은 ISC와 Feather에서 파생된 부분의 MIT 고지를 포함하며, Playwright·TypeScript는 Apache-2.0입니다. [npm Lockfile](../frontend/package-lock.json) · [Lucide React 0.577.0 배포본 고지 원문](third-party/lucide-react-0.577.0-notice.txt) · [동일 버전 공식 원문](https://github.com/lucide-icons/lucide/blob/0.577.0/LICENSE) |
| PostgreSQL | PostgreSQL License. Docker 이미지는 실행 환경에서 별도로 확보합니다. [PostgreSQL 라이선스](https://www.postgresql.org/about/licence/) |
| 앱 자산 | 서비스 캡처 5장은 프로젝트의 Phase 8C 로컬 실행 화면입니다. 화면에는 Lucide UI 아이콘과 시스템 글꼴이 표시됩니다. favicon은 Phase 8D에서 헤더의 Lucide Activity 아이콘을 바탕으로 배경과 파형을 로컬 SVG로 작성한 자산이며, 위 Lucide·Feather 고지를 참조합니다. [favicon](../frontend/public/favicon.svg) · [Phase 8D 기록](../reports/evaluation/GameOps_Copilot_Frontend_Remediation_and_Regression_Report.ko.md) |
| 포트폴리오 구성도와 비교 그래프 | 프로젝트 포트폴리오의 로컬 원본 6종을 PNG와 SVG로 제공합니다. SVG에는 로컬 도형과 텍스트가 있으며 외부 이미지 참조나 내장 글꼴 파일은 발견되지 않았습니다. [자료 목록](README.md#아키텍처와-처리-흐름) |

| 합성 데이터 | 공개 게임 규칙, 시드, 생성기와 평가 질의는 프로젝트용 가상 RPG 자료입니다. 기존 공개 감사와 이번 출처 점검에서 실제 게임 운영 데이터, 외부 데이터셋 또는 외부 게임 원본 자산은 발견되지 않았습니다. [게임 규칙](game_rules.md) · [시나리오 시드](../db/seed_scenarios.sql) · [평가 입력 목록](README.md#평가) |

## EXAONE 비교 평가

과거 Text-to-SQL과 Answer Generation 비교에는 LG AI Research의 EXAONE 3.5 7.8B Instruct를 사용했습니다. 계약 제2.1조는 비상업적 연구 목적의 평가와 연구 결과 공개를 다룹니다. 제3.1조는 출력의 상업적 이용을 제한하고, 제4.2조는 출력의 연구 목적 이용·수정·배포 범위를, 제4.3조는 결과 공개 시 출처 표기를 정합니다. 공개본에는 평가 집계와 관찰 내용을 수록했고, 해당 모델의 생성 답변과 생성 SQL 원본은 별도 보관 자료입니다. [LG AI Research · EXAONE 3.5 7.8B Instruct](https://huggingface.co/LGAI-EXAONE/EXAONE-3.5-7.8B-Instruct) · [EXAONE AI Model License Agreement 1.1 - NC](https://huggingface.co/LGAI-EXAONE/EXAONE-3.5-7.8B-Instruct/blob/main/LICENSE)

공개 후보에는 의존성 설치 정의, 프로젝트 소스, 합성 평가 입력, 보고서 공개판, 앱 화면과 포트폴리오 구성도를 담았습니다. 모델 가중치·토크나이저·패키지·폰트 바이너리와 과거 모델 원응답은 별도 자산으로 관리합니다.
