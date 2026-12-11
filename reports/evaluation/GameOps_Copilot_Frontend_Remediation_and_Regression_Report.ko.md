# GameOps Copilot Phase 8D 프런트엔드 수정 및 최종 회귀 검증

> 역사적 검증 보고서의 공개판입니다. 보관 원자료와 실행 당시 환경은 기술 문서 인덱스에서 확인할 수 있습니다. [기술 문서와 보관 범위](../../docs/README.md#보관-자료)

검증일 2026-12-08 · Chrome 158.0.8127.88 · Node.js 22.23.2 · Recharts 3.11.3

## 1. 작업 목적과 범위

Phase 8C에서 발견한 선 차트 첫 관측점 Tooltip, 정상 결과의 Request ID 복사, 초기 접속의 favicon 404를 수정했다. Chrome에서 Vite Production Preview를 열고 보관된 HTTP 응답과 기존 테스트 fixture로 회귀를 검증했다. favicon은 Vite 개발 서버에서도 확인했다. Chrome의 API 요청은 브라우저에서 가로챘으며 Vite의 API 프록시는 서비스가 없는 루프백 주소에 연결했다. [Phase 8C 보고서](GameOps_Copilot_Frontend_Integration_Test_Report.ko.md) · [프런트엔드 실행 안내](../../frontend/README.md)

## 2. 수정 전 기준

| 항목 | 수정 전 결과 |
|---|---|
| Phase 8A Backend | 전체 pytest 7,757/7,767, API 182/182, 시각화 142/142, 신규 회귀 0건 |
| Phase 8B Frontend | Vitest 29/29, Playwright 14/14, TypeScript 오류 0건, ESLint 오류·경고 0건, Production Build 성공 |
| Phase 8D 수정 전 재실행 | Vitest 29/29, Playwright 14/14, TypeScript 오류 0건, ESLint 오류·경고 0건, Production Build 성공 |
| Phase 8C 실제 통합 | Graph 5/5 정상 완료, 의미·출처 5/5 일치, KPI·Bar·Line·Table 실제 생성, 동시 요청 제어와 Request ID 추적 통과 |
| Phase 8C 통합 비용 | 생성 모델 호출 14회(라우터 5회, SQL 생성 4회, 답변 생성 5회). 시각화 추가 LLM·SQL·RAG 실행 각각 0회 |

Phase 8C 실행 ID는 `20261208_124428_9b1a71770b3c`이다. `PH8C_LINE_001`의 HTTP 200과 Request ID `[비공개 요청 ID]`를 서버 로그 및 Ask·Graph 관측 이벤트와 대조했다. 응답의 `2026-09-30` 60건과 `2026-10-01` 56건은 Phase 8C 화면 및 데이터 표에 표시됐고 첫 점 Tooltip은 미표시됐다. [Phase 8B 보고서](GameOps_Copilot_Frontend_Implementation_and_Test_Report.ko.md) · HTTP 응답 및 브라우저 기록 (별도 보관) · 서버 로그 (별도 보관) · 관측 이벤트 (별도 보관) · [기존 Line 화면](../../docs/screenshots/line.png)

## 3. 결함 원인과 수정 전후 비교

| 결함 | 수정 전 원인과 동작 | 수정 후 코드와 동작 |
|---|---|---|
| 첫 점 Tooltip | X축 도메인 끝점이며 Y축 최댓값인 첫 점이 플롯 좌상단 `(64, 14)`에 놓였다. Recharts의 `getRelativeCoordinate`가 브라우저 포인터를 차트 내부 정수 좌표로 반올림하고 `isInCartesianRange`가 플롯 경계를 검사한다. 소수 픽셀 원점에서 Chrome이 전달한 좌표가 반올림을 거쳐 경계 바깥으로 판정되면 SVG 점이 보여도 Tooltip이 활성화되지 않았다. | `TimeChart`의 `XAxis` 좌우와 `YAxis` 상하에 각각 8px `padding`을 적용했다. 차트 margin과 별개로 축의 좌표 범위를 플롯 안쪽으로 옮겨 점의 중심과 주변에서 Tooltip이 활성화된다. |
| 정상 결과 Request ID 복사 | `Answer`의 `request-meta`는 UUID 텍스트만 렌더링했다. 전용 버튼은 `AnalysisError`에만 있었다. | 정상 결과의 `dd`에서 기존 `CopyButton`에 선택된 응답의 `request_id`를 연결했다. 기존 `navigator.clipboard.writeText`와 `role="status"` 피드백을 사용한다. 빈 상태 영역은 레이아웃 흐름에서 빼고 상태 전달에 사용할 수 있게 유지했다. 좁은 화면에서는 UUID와 버튼이 줄바꿈된다. |
| favicon 404 | 초기 HTML에 `rel="icon"` 선언이 없었고 Chrome의 기본 `/favicon.ico` 요청에 대응하는 자산도 없었다. Phase 8C에서 브라우저 컨텍스트 두 곳에서 404가 한 건씩 기록됐다. | `index.html`이 동일 출처의 `/favicon.svg`를 지정한다. 기존 헤더 아이콘의 배경·테두리·파형과 색을 사용했고 Vite가 개발 서버에서 제공하고 빌드 결과에 복사한다. |

Line의 날짜·값·단위, 시간축 도메인, `segment_start`, `connectNulls={false}`, 답변과 SQL Evidence는 유지했다. 누락 날짜 추가·채움·보간은 0건이다. [Line 구현](../../frontend/src/components/Visualization.tsx) · [복사 구현](../../frontend/src/components/Answer.tsx) · [스타일](../../frontend/src/styles.css) · [HTML](../../frontend/index.html) · [favicon](../../frontend/public/favicon.svg) · [시각화 API 계약](../../docs/VISUALIZATION_API_CONTRACT.md) · 기존 경계 진단 (별도 보관)

## 4. 회귀 테스트

- Phase 8C `results.json`의 `PH8C_LINE_001.response.raw`를 별도 JSON fixture로 복사했다. 원문과 바이트가 일치하며 서비스 파일이나 보관 결과를 수정하지 않았다. 응답 본문과 `X-Request-ID` 헤더의 기존 UUID를 사용했다. [Phase 8C Line fixture](../../frontend/tests/fixtures/phase-8c-line.json)
- 수정 전 Production Build에 새 테스트 4개를 적용했다. 데스크톱과 좁은 창에서 차트 원점을 가로·세로 각각 0.75px 소수 위치로 맞춘 뒤 점 중앙을 hover하자 두 경우 모두 첫 Tooltip이 미표시됐다. 정상 결과 테스트는 복사 버튼이 없어 실패했고 favicon 테스트는 `rel="icon"`이 없어 실패했다.
- 수정 후 동일 위치에서 Chrome 포인터로 첫 점 중앙과 중심에서 왼쪽·위쪽으로 2px 이동한 지점, 마지막 점을 확인했다. 화면에 들어온 Tooltip에서 `2026-09-30 (KST)` 60건 및 `2026-10-01 (KST)` 56건을 검증했다. 데스크톱에서는 화살표 키로 두 점을 이동했다. 브라우저 시간대는 `America/Los_Angeles`로 설정해 KST 응답 일자가 유지되는지 확인했다.
- 기존 합성 Line 테스트에 중간 점과 단일 관측점 선분을 포함한 세 점의 마우스 Tooltip 검사를 추가했다. 가로 간격 비율과 연결된 선분 수의 기존 검증을 유지했다. 기존 Table 테스트는 Decimal 문자열 `1892.8833333333333333` 및 `2221.3392857142857143`의 표시와 열 매핑을 계속 검증한다.
- 정상 결과에서 Tab으로 복사 버튼에 도달해 Enter로 Chrome 클립보드에 복사했다. 다른 분석의 UUID와 다시 연 기록의 UUID를 각각 대조했다. 클립보드 거부를 주입해 `복사 실패`를 확인하고 재시도 시 실제 클립보드 쓰기를 검증했다. 답변 복사는 Markdown 원문과 같았으며 기록을 다시 열 때 추가 Ask는 없었다.
- Production Preview에서 HTML의 동일 출처 아이콘 URL, HTTP 200, 이미지 MIME, Chrome 디코딩 성공을 검증했다. 전체 E2E에서 페이지 예외 및 예상 외 Console 경고·오류를 검사했다. 개발 서버에서 `/favicon.svg`는 HTTP 200, `image/svg+xml`, 32×32로 디코딩됐고 브라우저 Console 경고·오류는 0건이었다. [Playwright 테스트](../../frontend/e2e/workspace.spec.ts)

## 5. 실제 테스트 실행 결과

| 명령 | 수정 전 | 수정 후 |
|---|---:|---:|
| `npm run typecheck` | 오류 0건 | 오류 0건 |
| `npm run lint` | 오류·경고 0건 | 오류·경고 0건 |
| `npm test` | 29/29 | 29/29 |
| `npm run build` | 성공 | 성공 |
| `PLAYWRIGHT_CHROME=1 npm run test:e2e` | 기존 14/14 | 기존 14건과 신규 5건, 총 19/19 |
| 신규 결함 재현 테스트 선별 실행 | 4/4에서 결함 재현 | 전체 Chrome 회귀에 포함해 통과 |

기존 보안, 접근성, Loading, Busy, 중복 제출, 분석 기록, 오류 화면 Request ID 및 시각화 정밀도 테스트의 기대값을 유지했다. 전체 Python pytest는 Phase 8A 결과를 인용했다.

## 6. 수정된 화면

`GAMEOPS_CAPTURE_PHASE_8D=1`로 Chrome Production Preview에서 캡처했다. 이미지는 `reports/evaluation/frontend-phase-8d/`에 저장했다.

| 화면 | 저장 파일 |
|---|---|
| 1440×1000 창에서 Line 첫 점 Tooltip | 데스크톱 (별도 보관) |
| 390×844 창에서 Line 첫 점 Tooltip | 좁은 화면 (별도 보관) |
| 정상 결과의 Request ID 복사 성공 | 복사됨 (별도 보관) |
| Clipboard API 거부 시 오류 피드백 | 복사 실패 (별도 보관) |

## 7. Backend 및 기존 평가 파일 무결성

프로젝트에 Git 메타데이터가 없어 작업 전후의 SHA-256과 파일 목록을 비교했다. 의존성, 가상환경, 캐시, 빌드·테스트 생성 디렉터리와 OS 메타데이터를 제외한 기존 파일 3,967개를 대상으로 했다. `src/`, `db/`, `scripts/`, `tests/`의 기존 파일 442개, 기존 평가 및 보고서 파일 340개(Phase 8C 실행 디렉터리 41개 포함), `.env`, `CURRENT_STATUS.md`, 패키지 설정과 lockfile의 변경은 0건이다. 삭제된 파일은 0개다.

기존 파일 변경은 `frontend/index.html`, `frontend/src/components/Answer.tsx`, `frontend/src/components/Visualization.tsx`, `frontend/src/styles.css`, `frontend/e2e/workspace.spec.ts`로 한정된다. 새 파일은 로컬 favicon, 테스트 fixture, 이 보고서, Phase 8D 스크린샷 4개다.

Phase 8D에서 Ollama·FastAPI를 시작하지 않았고 실제 LLM 호출, Agent Graph 실행, SQL·RAG 추가 실행은 각각 0회였다. 운영·공식 평가 DB에 접속하거나 변경한 횟수는 0회다. Phase 8C의 공식 DB 전후 대조는 기존 보고서에 기록돼 있다. Phase 8C 무결성 결과 (별도 보관)

## 8. 남은 검증 한계

실제 서비스 데이터의 누락 일자, Safari, Firefox, 실물 모바일 기기 및 운영체제 IME 직접 입력은 미검증이다. 누락 일자와 단일 관측점 선분은 합성 fixture, 좁은 화면은 데스크톱 Chrome의 뷰포트, IME는 브라우저 조합 이벤트로 검증했다. 수정 후 증적은 저장 응답을 재생한 Chrome에서 얻었다. 실제 서비스 통합 확인은 기존 Phase 8C 실행에 근거한다.

## 9. 수용 기준 판정

| 기준 | 판정 |
|---|---|
| 세 결함 수정 및 실제 응답 기반 첫 점 Tooltip 회귀 | 통과 · 첫·마지막 실응답 점과 합성 중간·단일 선분 검증 |
| 정상 결과 Request ID 복사 | 통과 · 현재 결과, 기록, 성공·실패, 키보드, 기존 답변 복사 검증 |
| favicon 404 해소 및 브라우저 Console | 통과 · 개발 서버와 Production Preview HTTP 200 및 디코딩, 예상 외 앱 Console 경고·오류 0건 |
| Vitest·Playwright·TypeScript·ESLint·Production Build | 통과 · 29/29, 19/19, 오류·경고 0건, 빌드 성공 |
| 프런트엔드 신규 회귀 및 시각화 계약 | 통과 · 실행한 회귀에서 신규 결함 0건, 누락 선분 분리 및 Decimal 문자열 유지 |
| Backend 및 평가 아티팩트 무결성 | 통과 · SHA-256 변경 0건 |
| 모델·Graph·SQL·RAG 추가 실행 및 DB 변경 | 통과 · 전 항목 0회 |

## 10. Phase 8 완료 판정

**Phase 8 최종 완료 처리 가능.** Phase 8C 실제 서비스 통합에서 정상 완료한 Graph 5건과 Phase 8D에서 세 결함을 수정한 뒤 확보한 Chrome 회귀 결과가 완료 근거다. `CURRENT_STATUS.md`의 표기는 결과 검토 이후에 반영할 수 있도록 보존했다.
