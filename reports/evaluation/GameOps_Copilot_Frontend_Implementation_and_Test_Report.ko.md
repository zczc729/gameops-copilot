# GameOps Copilot Phase 8B 프런트엔드 구현·검증 보고서

> 역사적 검증 보고서의 공개판입니다. 보관 원자료와 실행 당시 환경은 기술 문서 인덱스에서 확인할 수 있습니다. [기술 문서와 보관 범위](../../docs/README.md#보관-자료)

**기준일 2026-12-08 (Asia/Seoul)**

## 1. Executive Summary

운영 질문 입력, 세션 기록, 분석 답변과 출처, 네 가지 SQL 시각화를 하나의 React 워크스페이스에서 구현했다. 테스트는 현재 FastAPI 계약과 보관 근거를 사용했다. Vite 개발·Preview 실행과 프록시, TypeScript, ESLint, 프로덕션 빌드, Vitest **29/29**, Chrome의 Playwright **14/14**를 검증했다. 실제 Ollama·PostgreSQL·FastAPI 연결을 통한 서비스 검증은 Phase 8C 범위다.

## 2. 서비스 및 UI 설계

데스크톱은 상단 서비스 상태, 왼쪽 분석 기록, 중앙 질문·결과 영역을 유지한다. 좁은 화면은 기록 영역을 접은 상태로 열고, 대표 질문을 한 열로 배치한다. 초기 화면에는 SQL·RAG·Both 안내와 대표 질문을 제공한다. 결과 화면에는 제출 질문, 실행 정보, SQL 시각화, 원본 Markdown 답변을 표시한다. 기록에서 완료 결과를 다시 열거나 새 분석을 만들고 기록을 초기화할 수 있다.

대표 질문은 Phase 6 최종 평가의 의미 검토를 통과한 문항에서 선택했다. 카드의 짧은 제목은 탐색용 요약이며 클릭하면 아래 문항의 원문을 입력창에 채운다. 사용자가 전송할 때만 분석을 요청한다.

| 문항 | 범주 | 확인한 기대 근거 |
|---|---|---|
| E2E1_023 | 매출 및 결제 | 아데나 픽업 소환 패키지와 결제액 상위 2개 |
| E2E1_005 | 사용자 행동 | KST 24시간 구간의 일별 세션 수와 평균 지속 시간 |
| E2E1_003 | 스테이지 및 전투 | Android 1.1.0 메인 1-1 도전 11건과 스태미나 220 |
| E2E1_008 | 장애 및 운영 이슈 | Android·iOS 강제 종료, 재접속 기록, 최단 재접속 시간 |
| E2E1_016 | 운영 공지 | 자동 전투 화면 개선과 iOS 전투 연출 리소스 처리 변경 |
| E2E1_012 | 운영 정책 | 사용 이력의 제한 가능성과 설명 오류의 개별 심사 조건 |

[질문 및 Ground Truth](../../data/evaluation/end_to_end_questions_v1.json) · [Phase 6 의미 검토](GameOps_Copilot_Final_End_to_End_Regression_Evaluation_Report.ko.md) · Phase 7 질문 선정 기록 (별도 보관)

## 3. 기술 스택 및 선정 이유

검증 환경은 macOS arm64, Node.js **22.23.2**, npm **12.0.2**, Google Chrome **158.0.8127.88**이다. ESLint 10의 엔진 조건을 반영해 Node 22는 22.13.0 이상을 선언했다.

| 용도 | 실제 설치 버전 | 사용 이유 |
|---|---|---|
| UI 및 타입 | React·React DOM 19.3.1, TypeScript 5.9.3 | 컴포넌트 기반 UI와 strict 응답 계약 |
| 개발·빌드 | Vite 8.4.1, @vitejs/plugin-react 6.3.1 | 개발·Preview 서버와 동일 출처 개발 프록시 |
| 스타일·아이콘 | Tailwind CSS·@tailwindcss/vite 4.3.5, Lucide React 0.577.0 | 레이아웃 유틸리티, 색상 토큰과 일관된 상태 아이콘 |
| 데이터 표현 | Recharts 3.11.3, React Markdown 10.1.0, remark-gfm 4.0.1 | 차트, 원본 답변의 Markdown 및 GFM 표 |
| 정적 검사 | ESLint 10.16.0, @eslint/js 10.0.1, typescript-eslint 8.75.0, eslint-plugin-react-hooks 7.1.1 | TypeScript 규칙과 React Hooks 규칙 |
| 단위 및 UI 테스트 | Vitest 4.1.12, jsdom 28.1.0, RTL 16.3.3, jest-dom 6.9.1, user-event 14.6.14 | 네트워크 계약, 상태 전환, DOM 상호작용 |
| 실제 브라우저 | Playwright Test 1.65.2 | Production Preview에서 Chrome DOM·SVG·네트워크 검증 |
| HTTP | 브라우저 Fetch API | 같은 출처에서 요청하고 실제 HTTP 상태와 본문을 판별 |

[package.json](../../frontend/package.json) · [package-lock.json](../../frontend/package-lock.json) · [Vite 엔진 요구사항](https://vite.dev/guide/)

## 4. 프런트엔드 아키텍처

```text
frontend/
├── .env.example, .gitignore, README.md, index.html
├── package.json, package-lock.json
├── tsconfig.json, vite.config.ts, eslint.config.js, playwright.config.ts
├── src/
│   ├── App.tsx, main.tsx, styles.css
│   ├── examples.ts, question.ts, useServiceStatus.ts
│   ├── api/
│   │   ├── client.ts
│   │   └── contract.ts
│   └── components/
│       ├── Answer.tsx, Composer.tsx, Start.tsx
│       └── Visualization.tsx, WorkspaceLayout.tsx
├── tests/
│   ├── client.test.ts, rendering.test.tsx, workspace.test.tsx, setup.ts
│   └── fixtures/
│       ├── analyses.json
│       └── index.ts
└── e2e/
    └── workspace.spec.ts
```

앱 상태는 질문 초안, 대기 중인 요청, 현재 결과, 완료 기록을 다룬다. API 모듈은 Fetch와 JSON 검증을 맡는다. 시각화 모듈은 응답에 시각화가 제공될 때 로드한다. 브라우저 테스트 fixture는 테스트에서만 가져온다. `node_modules/`, `dist/`, `test-results/`는 설치·검증 산출물이다.

## 5. API Client 및 상태 관리

- `GET /health`와 `GET /ready`를 병렬로 점검한다. 첫 결과 전에는 확인 중을 표시하고, 완료 후 30초에 다시 확인한다. 8초 제한은 상태 점검에 적용한다.
- `POST /api/v1/ask`는 `{question}`을 한 번 전송한다. 이전 답변이나 질문을 붙이지 않는다. 분석 요청 자체의 프런트엔드 시간 제한을 두지 않았다.
- `GET /openapi.json`용 Client 함수와 푸터 링크를 제공한다. 개발·Preview 프록시 대상은 `GAMEOPS_API_TARGET`으로 설정한다.
- JSON을 `unknown`으로 읽어 성공·공통 오류 및 시각화 discriminator와 렌더링 필드를 검사한다. `visualization`은 필수이며 `null`을 허용한다. 본문과 헤더에 UUID가 함께 있으면 일치 여부도 검사한다.
- Router 경로는 SQL, RAG, SQL + RAG로 표시한다. 완료 상태는 요청 처리 완료를 뜻한다. Graph 소요 시간은 서버의 `elapsed_ms`에서 읽는다. 대기 화면의 초는 브라우저의 단조 시계로 측정한다.

현재 문서의 네 시각화 유형과 필수 nullable 필드는 Pydantic 모델 및 오프라인 `app.openapi()` 결과와 일치했다. 자동 생성 OpenAPI에서는 기본값이 있는 `status`가 `required` 목록에서 생략된다. 실제 API 라우트는 `completed`를 명시하고 직렬화 본문에 포함한다. 프로젝트 통합 컨텍스트의 옛 구현 목록에는 FastAPI가 미구현으로 기재돼 있어 최신 소스와 상태 문서를 기준으로 삼았다. Phase 7 보관 응답은 시각화 구현 이전 계약이므로, fixture에서는 해당 답변 원문에 Phase 6 근거로 다시 만든 시각화 또는 `null`을 추가했다. [시각화 API 계약](../../docs/VISUALIZATION_API_CONTRACT.md) · [AskResponse](../../src/api/schemas.py) · [Ask 라우트](../../src/api/routes.py)

## 6. Markdown 렌더링

서버 `answer`를 React Markdown 및 remark-gfm으로 렌더링한다. 제목, 본문, 목록, 인용, 강조, 코드, 표, 기존 Answer Provenance가 유지된다. 답변 복사는 서버가 보낸 Markdown 원문을 사용한다. 넓은 표와 코드 블록은 자체 가로 스크롤을 쓰고 긴 인라인 코드는 줄바꿈된다.

## 7. 시각화 구현

| 유형 | 구현 |
|---|---|
| KPI | SELECT 순서에 따라 라벨·값·단위를 표시한다. 여러 측정값을 반응형 그리드에 배치한다. |
| Bar | 서버 순서로 가로 막대를 그린다. 0 기준선을 축에 포함하고 음수·양수를 양쪽에 표시한다. 긴 범주명은 축에서 줄여 표기하고 Tooltip과 데이터 표에 그대로 표시한다. |
| Line | `segment_start`마다 별도 선분을 만든다. 관측점은 점으로 표시한다. 원본 일자 문자열을 표기하고 UTC 자정 수치를 일자 간 거리 계산에만 사용한다. 값의 추가나 보간 없이 관측점 간 간격을 유지한다. |
| Table | 첫 열은 `dimension.label`을 사용한다. `metrics[i]`와 `row.values[i]`를 대응시키고 서버 행 순서를 유지한다. |
| null | 답변을 표시하고 시각화 영역을 생략한다. |

Bar·Line에는 Tooltip과 키보드로 열 수 있는 데이터 표가 있다. 카테고리나 일자는 재정렬하지 않고, 차트 축에서만 큰 수의 표시를 축약한다.

## 8. 수치 및 근거 보존 정책

Decimal 문자열은 KPI와 Table에서 그대로 출력한다. 숫자형 값에는 천 단위 구분 기호를 적용할 수 있고 소수부를 반올림하지 않는다. 단위는 건수, KRW, 초, 스태미나, 전투력, 비율이다. 비율은 원본 단위를 유지한다. 시각화에 전달된 행 수, WHERE 조건 유무, 명시적 LIMIT, SQL View를 표시한다. 조회 범위와 질문 의도 일치 여부는 답변과 근거를 함께 확인한다.

오프라인 실행기에서 보관 Phase 6 입력 30건을 재검사했다. KPI 1·Bar 1·Table 2를 얻었고, 값·행 대응·메트릭·출처·JSON 왕복의 각 검사가 **4/4**를 통과했다. 브라우저의 핵심 fixture는 그중 KPI·Bar·세션 Table을 사용했다.

| Fixture | 보관 근거 | 비교값 |
|---|---|---|
| KPI | Phase 6 E2E1_003 SQL 근거와 Phase 7 SQL 응답 | 11건, 220 스태미나 |
| Bar | Phase 6 E2E1_023 SQL 근거와 Phase 7 Both 응답 | ADENA_GACHA_PACK 66,000 KRW, DIAMOND_MEDIUM 23,800 KRW, LIMIT 2 |
| Table | Phase 6 E2E1_005 SQL 근거와 Phase 7 Recovery 응답 | 60·1892.8833333333333333, 56·2221.3392857142857143 |
| RAG | Phase 7 E2E1_016 답변 | 원본 Markdown과 현재 계약의 `visualization: null` |
| Line | 계약 문서의 기존 합성 fixture | 2026-09-30 60과 2026-10-02 12, 각각 단일점 |

추가 브라우저 경계 테스트는 Phase 8A의 기존 합성 3점 선분과 테스트 전용 부호·긴 범주를 사용한다. Phase 7 질문·답변과 Phase 6 시각화를 결합한 각 fixture를 현재 Pydantic `AskResponse`로 검증했다. [테스트 fixture](../../frontend/tests/fixtures/analyses.json) · [오프라인 실행기](../../scripts/evaluate_visualization.py) · [Phase 8A 보관 근거 평가](GameOps_Copilot_Visualization_Implementation_and_Test_Report.ko.md)

## 9. 오류 및 동시 요청 처리

공통 API 오류인 `BAD_REQUEST`, `VALIDATION_ERROR`, `AGENT_BUSY`, `SERVICE_NOT_READY`, `INTERNAL_ERROR`, 기타 HTTP 오류를 한국어로 표시한다. 네트워크 중단, 잘못된 JSON, 응답 계약 위반을 각각 구분한다. 진단 가능한 경우 HTTP 상태와 Request ID를 보여 주고 ID를 복사할 수 있다.

요청이 시작되면 동기 참조와 버튼 상태로 중복 제출을 차단한다. Busy 알림은 준비 상태와 별도로 표시한다. 연결이 끊기면 앞선 서버 분석이 진행 중일 가능성을 안내한다. 실패한 초안은 유지되며 사용자의 새 제출로 재요청할 수 있다. 서버 취소, 진행 단계 추정, 자동 분석 재시도는 제공 범위 밖이다.

## 10. 보안과 접근성

Raw HTML을 건너뛰고 이미지 문법은 대체 텍스트로 표현한다. 링크는 HTTP·HTTPS 또는 현재 문서 조각만 허용한다. 외부 링크에는 `noopener noreferrer`를 적용한다. Chrome 테스트에서 오류 URL의 링크가 생성되지 않았고 테스트 이미지 도메인 요청은 0건이었다.

키보드에서 본문 건너뛰기, 사이드바, 제목 탐색, 표와 차트 데이터 펼치기, Enter 및 Shift+Enter를 검증했다. 상태에 텍스트와 아이콘을 함께 쓰고, 애니메이션은 Reduced Motion에서 멈춘다. IME 조합 이벤트와 키보드 이벤트를 테스트했다. 문자 제한은 Pydantic의 Unicode White_Space 제거 후 코드 포인트 수를 기준으로 적용한다. 실제 Pydantic에서 NEL과 BOM의 처리 차이를 확인했다.

## 11. 테스트 설계

- API Client는 Fetch 응답을 통제해 성공 유형, 오류 분류, 헤더, 자동 재전송 여부를 검사했다.
- RTL은 질문의 경계와 IME, 요청 상태 전환, 메모리 기록, Markdown·Provenance 및 데이터 대응을 평가했다.
- Playwright는 Production Preview를 Chrome으로 열고 HTTP 응답을 가로챘다. 브라우저 시간대를 `America/Los_Angeles`로 지정해 KST 날짜 문자열이 전날로 바뀌지 않는지 확인했다.
- 별도 루프백 HTTP stub으로 Vite 개발 및 Preview 프록시의 네 경로를 각각 확인했다. 프런트엔드와 네트워크 경로 검증에 사용한 응답은 모두 계약 fixture다.

## 12. 실제 테스트 결과

| 명령 및 범위 | 수집 | 통과 | 실패·오류·스킵 |
|---|---:|---:|---:|
| `npm test` · API Client | 18 | 18 | 0 |
| `npm test` · 입력·상태·기록 | 6 | 6 | 0 |
| `npm test` · 시각화·Markdown | 5 | 5 | 0 |
| **Vitest 합계** | **29** | **29** | **0** |
| `PLAYWRIGHT_CHROME=1 GAMEOPS_CAPTURE=1 npm run test:e2e` | **14** | **14** | **0** |

최종 Playwright 실행은 `env -u NO_COLOR PLAYWRIGHT_CHROME=1 GAMEOPS_CAPTURE=1 npm run test:e2e`로 19.4초에 완료됐다. 브라우저의 예상하지 못한 Console 경고·오류와 미처리 페이지 예외는 0건이다. 실패 시나리오에서 의도한 503과 연결 거부의 브라우저 네트워크 메시지는 테스트에서 예상한 항목이다.

## 13. 실제 빌드 결과

| 명령 | 실제 결과 |
|---|---|
| `npm install --no-audit --no-fund` | 의존성 설치와 lockfile 생성. 지원이 종료된 ESLint 9를 호환되는 ESLint 10으로 갱신했다. |
| `npm ci --offline --no-audit --no-fund --cache [검증 당시 로컬 경로]` | 설치 캐시로 401개 패키지 재설치 성공. npm 12가 선택적 `fsevents` 설치 스크립트를 보류했고 이후 검증이 통과했다. |
| `npm run typecheck` | 오류 0건 |
| `npm run lint` | 오류·경고 0건 |
| `npm run build` | 성공. HTML 0.46 kB, CSS 18.93 kB, 초기 JS 413.08 kB, 시각화 JS 453.28 kB. gzip JS 128.81 kB 및 128.28 kB. |
| `npm run dev -- --host 127.0.0.1 --port 5181 --strictPort` | 시작 성공. HTML·모듈 및 환경변수로 연결한 stub의 4개 프록시 경로를 검증했다. |
| `npm run preview -- --host 127.0.0.1 --port 4181 --strictPort` | 시작 성공. HTML·빌드 자산과 stub 프록시 4개 경로를 검증했다. |

처음 번들은 500 kB 경고가 발생했다. 시각화 모듈을 요청 결과에 따라 로드하여 초기 진입 경로를 줄였고 최종 빌드 경고를 해소했다. 프로젝트의 샌드박스가 루프백 포트 바인딩을 차단해, 승인된 명령에서 루프백으로만 서버를 열어 브라우저 검증을 진행했다. [실행 안내](../../frontend/README.md)

## 14. 화면별 스크린샷

아래 화면은 **Chrome에서 Production Preview와 계약 fixture를 연결한 캡처**다. 데스크톱 뷰포트는 1440×1000, 모바일 뷰포트는 390×844이며 파일은 스크롤 영역을 포함한다.

| 화면 | 실제 파일 |
|---|---|
| 초기 화면 | 01-initial-desktop.png (별도 보관) |
| 분석 중 | 02-loading.png (별도 보관) |
| KPI | 03-kpi.png (별도 보관) |
| Bar | 04-bar.png (별도 보관) |
| Line · 기존 합성 fixture | 05-line-synthetic.png (별도 보관) |
| Table | 06-table.png (별도 보관) |
| RAG 단독 | 07-rag.png (별도 보관) |
| AGENT_BUSY | 08-agent-busy.png (별도 보관) |
| 서버 연결 실패 | 09-offline.png (별도 보관) |
| 모바일 초기 | 10-mobile-initial.png (별도 보관) |
| 모바일 Table | 11-mobile-table.png (별도 보관) |

Chrome 렌더링에서 긴 분석 기록의 말줄임과 결과 영역으로 이동할 때 상단 바가 질문을 가리는 현상을 확인했다. 모바일 헤더 간격, 기록 그리드 열 너비, 초점 이동 여백을 수정한 뒤 다시 캡처했다.

## 15. 기존 백엔드 및 아티팩트 보존

이전에 존재한 `src/`, `db/`, `docs/`, `scripts/`, `tests/`, `reports/`, `data/evaluation/`의 일반 파일 3,822개에 대해 작업 전후 SHA-256을 비교했다. 기존 파일의 해시 불일치는 0건이다. Python 의존성 및 API 구현, 기존 평가 보고서와 보관 실행은 변경하지 않았다. 실제 모델 호출, 신규 SQL·RAG 실행, 운영·평가 DB 접속 및 변경은 각각 **0건**이다. 오프라인 Python 검증에는 프로젝트 `./gameops/bin/python`을 사용했다.

## 16. 현재 한계

검증 범위는 macOS Chrome의 데스크톱·좁은 뷰포트다. Safari·Firefox·실물 모바일, 운영체제 IME 직접 입력, 보조기기 사용자 시험은 미검증이다. JavaScript의 IME 이벤트 처리와 실제 Chrome 입력 동작은 자동화로 확인했다. Line의 실측 보관 응답은 Phase 6에 없어 합성 fixture로만 확인했다. 전체 백엔드 회귀는 이번 단계에서 재실행하지 않았다. 기록 수명은 현재 탭의 페이지 세션이다.

## 17. 수용 기준별 판정

| 기준 | 판정 및 근거 |
|---|---|
| 개발 서버·Production Build·Preview | 통과. 개발·Preview 응답과 자산, 프록시 4개 경로를 확인했다. |
| TypeScript·Lint | 통과. 오류 0건, Lint 경고 0건. |
| 신규 자동화·핵심 브라우저 | 통과. Vitest 29/29, Playwright 14/14. |
| 최신 API 계약 및 null | 통과. Pydantic·오프라인 OpenAPI와 응답 유효성 검사를 확인했다. |
| 시각화 네 유형·출처·범위 | 통과. 실측 보관 근거 KPI·Bar·Table과 합성 Line으로 확인했다. |
| 원본 수치·Decimal·0·누락 날짜 | 통과. 데이터 표, Tooltip 및 화면 좌표를 비교했다. |
| Markdown 및 접근성 | 통과. Chrome·RTL 검증 범위에서 HTML·URL·이미지 차단, 키보드, 반응형 화면, 스크롤을 확인했다. |
| Loading·Busy·오류·중복 차단 | 통과. 경과 시간과 서비스 준비 상태를 구분하고, 오류를 보존하며, 요청 수로 재시도와 중복 전송이 없음을 확인했다. 가짜 진행 단계는 구현 범위에 포함하지 않았다. |
| 백엔드·평가 보존, 추론·DB 변경 | 통과. 기존 파일 해시 불일치 0건, 실제 모델 호출·신규 SQL·RAG·DB 변경 0건. |
| 실제 서비스 E2E | 미검증. Phase 8C 범위. |

## 18. Phase 8C 진행 가능 여부

**진행 가능하다.** Phase 8A의 결정론적 시각화 계약과 Phase 8B의 프런트엔드 구현·오프라인 검증을 완료했다. 실제 FastAPI·Ollama·PostgreSQL을 연결한 브라우저 E2E와 전체 Phase 8의 완료 판정은 Phase 8C에서 수행한다.
