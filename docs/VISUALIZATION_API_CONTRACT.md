# GameOps Copilot 시각화 API 연동 계약

`POST /api/v1/ask`는 기존과 같이 `{"question":"..."}`을 받습니다. HTTP 200 응답에는 `visualization` 키가 항상 있습니다. 값은 아래 네 유형 중 하나 또는 `null`입니다. `null`일 때도 `answer`를 그대로 표시합니다. `elapsed_ms`는 Graph 실행 시간이며, HTTP 지연에는 시각화 후처리와 응답 직렬화 시간도 들 수 있습니다. `request_id`는 `X-Request-ID`와 같습니다. 실행 중인 서비스의 스키마는 `GET /openapi.json`에서 확인합니다.

## TypeScript 응답 타입

```ts
type Route = "sql" | "rag" | "both";
type Unit = "count" | "KRW" | "seconds" | "stamina" | "power" | "ratio";
type Aggregation = "count" | "sum" | "avg" | "min" | "max";
type ExactDecimal = string;
type DisplayValue = number | ExactDecimal;
type SourceView =
  | "ops.v_stage_attempt_details"
  | "ops.v_session_details"
  | "ops.v_crash_event_details"
  | "ops.v_commerce_events"
  | "ops.v_user_payment_summary"
  | "ops.v_user_cohort_base";

type Metric = {
  label: string;
  source_column: string | null;
  aggregation: Aggregation;
  distinct: boolean;
  unit: Unit;
};

type CategoryDimension = {
  type: "category";
  label: string;
  source_column: "product_code" | "platform" | "stage_code" | "result" | "end_reason";
};

type DayDimension = {
  type: "day";
  label: string;
  source_column:
    | "started_day_kst" | "ended_day_kst" | "occurred_day_kst"
    | "event_day_kst" | "refund_completed_day_kst" | "signup_day_kst" | "d1_day_kst";
  timezone: "Asia/Seoul";
};

type VisualizationBase = {
  title: string;
  source_views: [SourceView];
  scope: {
    row_count: number;
    has_filters: boolean;
    sql_limit: number | null;
  };
};

type Visualization = VisualizationBase & (
  | { type: "kpi"; data: { metric: Metric; value: DisplayValue }[] }
  | { type: "bar"; dimension: CategoryDimension; metric: Metric;
      data: { category: string; value: number }[] }
  | { type: "line"; dimension: DayDimension; metric: Metric;
      data: { day: string; value: number; segment_start: boolean }[] }
  | { type: "table"; dimension: CategoryDimension | DayDimension; metrics: Metric[];
      data: { key: string; values: DisplayValue[] }[] }
);

type AskResponse = {
  request_id: string;
  status: "completed";
  route: Route;
  answer: string;
  elapsed_ms: number;
  visualization: Visualization | null;
};

type ErrorResponse = {
  request_id: string;
  status: "failed";
  error_code: string;
  message: string;
};
```

## 렌더링 규칙

| 유형 | 처리 방법 |
|---|---|
| `kpi` | 카드마다 `metric.label`, 값, 해당 단위를 표시합니다. 카드 여러 개가 같은 SQL 결과 1행에서 왔으므로 `row_count`는 1입니다. |
| `bar` | `data` 순서대로 범주를 표시합니다. 범주 수치의 합계, 구성비, 별도 순위는 계산하지 않습니다. |
| `line` | `day`는 KST 달력 날짜인 `YYYY-MM-DD`입니다. 문자열을 그대로 표시하고 서버가 정렬한 순서를 사용합니다. `segment_start: true`인 관측점마다 별도 선분을 시작하며, 한 점짜리 선분은 점으로 표시할 수 있습니다. 날짜를 추가하거나 구간을 연결하거나 0으로 채우지 않습니다. |
| `table` | 각 행에서 `values[i]`의 이름과 단위는 `metrics[i]`에서 읽습니다. 범주 행은 SQL 반환 순서를, 날짜 행은 KST 오름차순을 따릅니다. |

- `count`는 건수 또는 개수를 뜻하며 정확한 대상은 `metric.label`로 확인합니다. `KRW`는 원, `seconds`는 초, `stamina`는 스태미나, `power`는 전투력입니다. `ratio`는 원본 비율이며 퍼센트로 환산하지 않습니다.
- `number`는 유한하고 절대값이 `Number.MAX_SAFE_INTEGER` 이하입니다. Bar와 Line은 그 값을 차트 좌표로 사용합니다. KPI와 Table의 Decimal 문자열은 소수 자릿수와 지수를 보존하는 표시 데이터입니다. 문자열을 `Number`나 `parseFloat`로 바꾸거나 임의로 반올림하면 원래 값이 달라질 수 있습니다.
- SQL 값으로서의 `NULL`이 포함된 결과는 시각화에서 생략됩니다. 실제 숫자 0은 그대로 표시합니다. `metric.source_column: null`은 `COUNT(*)`, `scope.sql_limit: null`은 명시적 LIMIT가 없는 경우입니다.
- `scope.row_count`는 최종 답변에 전달된 SQL 반환 행 수로 최대 50입니다. 한 시각화가 담는 측정값 종류는 최대 6개입니다. `has_filters`는 WHERE 조건이 있음을, `sql_limit`는 SQL의 명시적 LIMIT를 나타냅니다. LIMIT가 없는 경우에도 기간과 필터에 따른 SQL 조회 범위만 표현합니다. Top-N 응답에 전체 비중을 덧붙이지 않습니다.
- `source_views`는 답변에 사용된 SQL View 출처입니다. 이름을 텍스트로 표시합니다. 기간과 제한의 상세 설명은 `answer`와 함께 보여줍니다. SQL의 질문 의도 일치 여부는 별도의 검증 범위입니다.
- Donut/Pie, 시간 단위 버킷, 다중 축 시계열은 현재 미지원입니다. 결과의 데이터만으로 이를 추가 생성하지 않습니다.

## HTTP 응답 예시

기존 FastAPI 라우트를 Fake Graph와 연결해 받은 HTTP 응답입니다. KPI·Bar·Table의 데이터는 Phase 6 보관 근거, Line은 합성 세션 fixture를 사용했습니다.

### KPI

```json
{
  "request_id": "ab0a2e02-939d-4ddc-ab8c-a049029f16db",
  "status": "completed",
  "route": "sql",
  "answer": "도전 11건, 소비 스태미나 합계 220입니다.",
  "elapsed_ms": 0,
  "visualization": {
    "title": "주요 집계",
    "source_views": ["ops.v_stage_attempt_details"],
    "scope": {"row_count": 1, "has_filters": true, "sql_limit": null},
    "type": "kpi",
    "data": [
      {"metric": {"label": "도전 수", "source_column": null, "aggregation": "count", "distinct": false, "unit": "count"}, "value": 11},
      {"metric": {"label": "소비 스태미나 합계", "source_column": "stamina_spent", "aggregation": "sum", "distinct": false, "unit": "stamina"}, "value": 220}
    ]
  }
}
```

### Bar · 명시적 LIMIT 2

```json
{
  "request_id": "311ee0f2-4435-4ae8-8706-be3ad9f64d19",
  "status": "completed",
  "route": "both",
  "answer": "성공 결제액 상위 2개 상품입니다.",
  "elapsed_ms": 0,
  "visualization": {
    "title": "상품별 성공 결제 금액 합계",
    "source_views": ["ops.v_commerce_events"],
    "scope": {"row_count": 2, "has_filters": true, "sql_limit": 2},
    "type": "bar",
    "dimension": {"type": "category", "label": "상품", "source_column": "product_code"},
    "metric": {"label": "성공 결제 금액 합계", "source_column": "amount_krw", "aggregation": "sum", "distinct": false, "unit": "KRW"},
    "data": [
      {"category": "ADENA_GACHA_PACK", "value": 66000},
      {"category": "DIAMOND_MEDIUM", "value": 23800}
    ]
  }
}
```

### Line · 누락 날짜가 있는 KST 일별 집계

```json
{
  "request_id": "660fb647-927d-4096-8e7f-35997fcf5e04",
  "status": "completed",
  "route": "sql",
  "answer": "조회에 반환된 세션 시작일별 건수입니다.",
  "elapsed_ms": 0,
  "visualization": {
    "title": "세션 시작일별 세션 수",
    "source_views": ["ops.v_session_details"],
    "scope": {"row_count": 2, "has_filters": false, "sql_limit": null},
    "type": "line",
    "dimension": {"type": "day", "label": "세션 시작일", "source_column": "started_day_kst", "timezone": "Asia/Seoul"},
    "metric": {"label": "세션 수", "source_column": null, "aggregation": "count", "distinct": false, "unit": "count"},
    "data": [
      {"day": "2026-09-30", "value": 60, "segment_start": true},
      {"day": "2026-10-02", "value": 12, "segment_start": true}
    ]
  }
}
```

### Table · 건수와 소수 초

```json
{
  "request_id": "e5f904bd-c968-4e3c-ba66-ddeaa0eef5ee",
  "status": "completed",
  "route": "sql",
  "answer": "서울 기준 시작일별 세션 수와 평균 지속 시간입니다.",
  "elapsed_ms": 0,
  "visualization": {
    "title": "세션 시작일별 집계",
    "source_views": ["ops.v_session_details"],
    "scope": {"row_count": 2, "has_filters": true, "sql_limit": null},
    "type": "table",
    "dimension": {"type": "day", "label": "세션 시작일", "source_column": "started_day_kst", "timezone": "Asia/Seoul"},
    "metrics": [
      {"label": "세션 수", "source_column": null, "aggregation": "count", "distinct": false, "unit": "count"},
      {"label": "종료된 세션의 지속 시간 평균", "source_column": "duration_seconds", "aggregation": "avg", "distinct": false, "unit": "seconds"}
    ],
    "data": [
      {"key": "2026-09-30", "values": [60, "1892.8833333333333333"]},
      {"key": "2026-10-01", "values": [56, "2221.3392857142857143"]}
    ]
  }
}
```

### 시각화가 없는 정상 응답

```json
{
  "request_id": "7ccae91e-336f-4441-aaec-2ab08545dea3",
  "status": "completed",
  "route": "rag",
  "answer": "운영 문서의 패치 안내입니다.",
  "elapsed_ms": 0,
  "visualization": null
}
```

### 오류 응답

예시는 HTTP 422입니다. 실패 요청에서는 기존 공통 오류 구조를 사용합니다. `X-Request-ID`로 로그와 연결할 수 있고, `visualization`은 성공 응답에만 포함됩니다.

```json
{
  "request_id": "b2953e31-3da4-45a5-9868-0703af6ca23a",
  "status": "failed",
  "error_code": "VALIDATION_ERROR",
  "message": "Request validation failed."
}
```
