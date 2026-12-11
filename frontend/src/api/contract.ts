const routes = ["sql", "rag", "both"] as const;
const units = ["count", "KRW", "seconds", "stamina", "power", "ratio"] as const;
const aggregations = ["count", "sum", "avg", "min", "max"] as const;
const sourceViews = [
  "ops.v_stage_attempt_details",
  "ops.v_session_details",
  "ops.v_crash_event_details",
  "ops.v_commerce_events",
  "ops.v_user_payment_summary",
  "ops.v_user_cohort_base",
] as const;
const categories = ["product_code", "platform", "stage_code", "result", "end_reason"] as const;
const days = [
  "started_day_kst", "ended_day_kst", "occurred_day_kst", "event_day_kst",
  "refund_completed_day_kst", "signup_day_kst", "d1_day_kst",
] as const;

export type Route = (typeof routes)[number];
export type Unit = (typeof units)[number];
export type DisplayValue = number | string;
export type Metric = {
  label: string;
  source_column: string | null;
  aggregation: (typeof aggregations)[number];
  distinct: boolean;
  unit: Unit;
};
type CategoryDimension = {
  type: "category";
  label: string;
  source_column: (typeof categories)[number];
};
type DayDimension = {
  type: "day";
  label: string;
  source_column: (typeof days)[number];
  timezone: "Asia/Seoul";
};
type VisualizationBase = {
  title: string;
  source_views: [(typeof sourceViews)[number]];
  scope: { row_count: number; has_filters: boolean; sql_limit: number | null };
};
type Kpi = { type: "kpi"; data: { metric: Metric; value: DisplayValue }[] };
type Bar = {
  type: "bar"; dimension: CategoryDimension; metric: Metric;
  data: { category: string; value: number }[];
};
type Line = {
  type: "line"; dimension: DayDimension; metric: Metric;
  data: { day: string; value: number; segment_start: boolean }[];
};
type Table = {
  type: "table"; dimension: CategoryDimension | DayDimension; metrics: Metric[];
  data: { key: string; values: DisplayValue[] }[];
};
export type Visualization = VisualizationBase & (Kpi | Bar | Line | Table);
export type AskResponse = {
  request_id: string;
  status: "completed";
  route: Route;
  answer: string;
  elapsed_ms: number;
  visualization: Visualization | null;
};
export type ErrorResponse = {
  request_id: string;
  status: "failed";
  error_code: string;
  message: string;
};

export const DAY_MS = 86_400_000;
export const dayCoordinate = (day: string) => Date.parse(day + "T00:00:00Z");

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isChoice<T extends string>(choices: readonly T[], value: unknown): value is T {
  return choices.some((choice) => choice === value);
}

function isText(value: unknown, maxLength = Infinity): value is string {
  return typeof value === "string" && value.length > 0 && [...value].length <= maxLength;
}

export function isRequestId(value: unknown): value is string {
  return typeof value === "string" && /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(value);
}

function isSafeNumber(value: unknown): value is number {
  return typeof value === "number" && Math.abs(value) <= Number.MAX_SAFE_INTEGER;
}

function isDisplayValue(value: unknown): value is DisplayValue {
  return isSafeNumber(value) || (
    isText(value, 80) && /^-?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]{1,3})?$/u.test(value)
  );
}

function isMetric(value: unknown): value is Metric {
  return isRecord(value) && isText(value.label, 120)
    && (value.source_column === null
      || (typeof value.source_column === "string" && /^[a-z][a-z0-9_]{0,62}$/u.test(value.source_column)))
    && isChoice(aggregations, value.aggregation) && isChoice(units, value.unit)
    && typeof value.distinct === "boolean"
    && (value.aggregation !== "count" || value.unit === "count")
    && (!value.distinct || (value.aggregation === "count" && value.source_column !== null));
}

function isCategoryDimension(value: unknown): value is CategoryDimension {
  return isRecord(value) && value.type === "category" && isText(value.label, 120)
    && isChoice(categories, value.source_column);
}

function isDayDimension(value: unknown): value is DayDimension {
  return isRecord(value) && value.type === "day" && isText(value.label, 120)
    && value.timezone === "Asia/Seoul" && isChoice(days, value.source_column);
}

function isDay(value: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/u.test(value) || value.startsWith("0000")) return false;
  const time = dayCoordinate(value);
  return Number.isFinite(time) && new Date(time).toISOString().slice(0, 10) === value;
}

function isScope(value: unknown): value is VisualizationBase["scope"] {
  return isRecord(value) && typeof value.row_count === "number"
    && Number.isInteger(value.row_count) && value.row_count >= 1 && value.row_count <= 50
    && typeof value.has_filters === "boolean"
    && (value.sql_limit === null || (
      typeof value.sql_limit === "number" && Number.isSafeInteger(value.sql_limit)
      && value.sql_limit >= value.row_count
    ));
}

function isRows(data: unknown, rowCount: number): data is Record<string, unknown>[] {
  return Array.isArray(data) && data.length === rowCount && data.every(isRecord);
}

function hasUniqueKeys(rows: Record<string, unknown>[], key: string): boolean {
  return new Set(rows.map((row) => row[key])).size === rows.length;
}

export function isVisualization(value: unknown): value is Visualization {
  if (!isRecord(value) || !isText(value.title, 120) || !isScope(value.scope)
      || !Array.isArray(value.source_views) || value.source_views.length !== 1
      || !isChoice(sourceViews, value.source_views[0])) return false;

  const { data, dimension, metric, metrics, scope } = value;
  if (value.type === "kpi") {
    return scope.row_count === 1 && Array.isArray(data) && data.length >= 1 && data.length <= 6
      && data.every((row) => isRecord(row) && isMetric(row.metric) && isDisplayValue(row.value));
  }
  if (!isRows(data, scope.row_count)) return false;

  switch (value.type) {
    case "bar":
      return isCategoryDimension(dimension) && isMetric(metric) && hasUniqueKeys(data, "category")
        && data.every((row) => isText(row.category, 64) && isSafeNumber(row.value));
    case "line": {
      if (!isDayDimension(dimension) || !isMetric(metric) || data.length < 2) return false;
      let previous: number | undefined;
      for (const row of data) {
        if (typeof row.day !== "string" || !isDay(row.day) || !isSafeNumber(row.value)) return false;
        const time = dayCoordinate(row.day);
        if (previous !== undefined && time <= previous) return false;
        if (row.segment_start !== (previous === undefined || time - previous > DAY_MS)) return false;
        previous = time;
      }
      return true;
    }
    case "table": {
      const dated = isDayDimension(dimension);
      if (!(dated || isCategoryDimension(dimension)) || !Array.isArray(metrics)
          || metrics.length < 1 || metrics.length > 6 || !metrics.every(isMetric)
          || !hasUniqueKeys(data, "key")) return false;
      let previous = "";
      for (const row of data) {
        if (!isText(row.key, 64) || !Array.isArray(row.values)
            || row.values.length !== metrics.length || !row.values.every(isDisplayValue)) return false;
        if (dated && (!isDay(row.key) || row.key <= previous)) return false;
        previous = row.key;
      }
      return true;
    }
    default:
      return false;
  }
}

export function isAskResponse(value: unknown): value is AskResponse {
  return isRecord(value) && isRequestId(value.request_id) && value.status === "completed"
    && isChoice(routes, value.route) && typeof value.answer === "string" && value.answer.length > 0
    && typeof value.elapsed_ms === "number" && Number.isSafeInteger(value.elapsed_ms) && value.elapsed_ms >= 0
    && (value.visualization === null || isVisualization(value.visualization));
}

export function isErrorResponse(value: unknown): value is ErrorResponse {
  return isRecord(value) && isRequestId(value.request_id) && value.status === "failed"
    && typeof value.error_code === "string" && value.error_code.length > 0
    && typeof value.message === "string" && value.message.length > 0;
}
