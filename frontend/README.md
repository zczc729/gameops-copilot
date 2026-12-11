# GameOps Copilot Frontend

게임 운영 질문을 보내고 SQL 조회 시각화, Markdown 답변, 운영 문서와 SQL 출처를 확인하는 React 워크스페이스입니다. 브라우저 탭에서 완료된 분석을 다시 열 수 있습니다. 새로고침하면 기록이 초기화됩니다. 요청마다 독립적인 질문 한 개를 전송합니다.

## 설치 및 실행

검증 환경은 Node.js **22.23.2**, npm **12.0.2**입니다. 프런트엔드 디렉터리에서 실행합니다.

```sh
npm ci
npm run dev -- --host 127.0.0.1 --strictPort
```

기본 주소는 `http://127.0.0.1:5173`입니다. 로컬 FastAPI의 기본 연결 주소는 `http://127.0.0.1:8000`입니다. 전체 실행기는 dev와 preview 모두 루프백 4173을 기본 Frontend 포트로 사용합니다. [FastAPI와 전체 실행 안내](../docs/QUICK_START.md)

개발 및 Preview 서버는 같은 출처의 `/health`, `/ready`, `/api/v1`, `/openapi.json`을 FastAPI로 전달합니다. 다른 대상을 사용하려면 프런트엔드 디렉터리에 `.env.local`을 추가하거나 프로세스 환경변수를 지정합니다.

```sh
GAMEOPS_API_TARGET=http://127.0.0.1:8001 npm run dev -- --host 127.0.0.1 --strictPort
```

`GAMEOPS_API_TARGET`은 Vite 서버 설정이며 프런트엔드 번들에 포함되지 않습니다. `.env.example`에 기본값이 있습니다. Vite 서버는 API 요청을 이 주소에 전달합니다. 빌드 파일을 별도로 호스팅할 때도 같은 출처에서 API 경로를 제공해야 합니다.

## 빌드 및 검사

```sh
npm run typecheck
npm run lint
npm test
npm run build
npm run preview -- --host 127.0.0.1 --port 4173 --strictPort
```

Preview 주소는 `http://127.0.0.1:4173`입니다. Preview는 빌드 검증 및 로컬 시연 용도입니다. Clipboard API는 로컬 호스트 또는 HTTPS에서 사용할 수 있습니다.

## 실제 브라우저 계약 테스트

```sh
npx playwright install chromium
npm run build
npm run test:e2e
```

설치된 Google Chrome을 사용할 경우 Chromium 다운로드 없이 `PLAYWRIGHT_CHROME=1 npm run test:e2e`를 실행합니다. 테스트는 루프백 Preview 포트 **4179**를 열고 브라우저 요청을 계약 fixture로 가로챕니다. 스크린샷을 새로 캡처하려면 `GAMEOPS_CAPTURE=1`을 추가합니다. Fixture는 `tests/fixtures/`에 있습니다. Phase 8C Line 공개용 fixture에는 합성 요청 ID를 사용하고, 저장 응답의 다른 필드는 유지했습니다.

## 입력 및 결과

Enter로 전송하고 Shift+Enter로 줄을 바꿉니다. 한글 입력을 조합하는 동안의 Enter는 확정에 사용됩니다. 질문은 앞뒤 공백을 제거한 뒤 Pydantic과 같은 Unicode 코드 포인트 기준 1~1,000자를 허용합니다. 실패한 질문은 입력창에 남아 다시 보낼 수 있습니다.

상단의 준비 상태는 `/ready`를 확인합니다. 결과에는 Router 경로와 Graph 실행 시간이 표시됩니다. 시각화는 API가 제공한 KPI, 막대 차트, 선 차트 또는 표를 표시합니다. 차트의 원본 값은 Tooltip과 키보드로 열 수 있는 데이터 표에서 확인할 수 있습니다. [API 계약](../docs/VISUALIZATION_API_CONTRACT.md) · [Phase 8B 검증 보고서](../reports/evaluation/GameOps_Copilot_Frontend_Implementation_and_Test_Report.ko.md)
