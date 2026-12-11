import type { ReactNode } from "react";
import { BarChart3, Database } from "lucide-react";
import {
  Bar, BarChart, CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import { dayCoordinate } from "../api/contract";
import type { DisplayValue, Metric, Unit, Visualization } from "../api/contract";

const unitNames: Record<Unit, string> = {
  count: "건수", KRW: "KRW", seconds: "초", stamina: "스태미나", power: "전투력", ratio: "비율",
};

function exactValue(value: DisplayValue): string {
  if (typeof value === "string") return value;
  const [integer, fraction] = String(value).split(".");
  if (/[eE]/u.test(String(value))) return String(value);
  const grouped = integer.replace(/\B(?=(\d{3})+(?!\d))/gu, ",");
  return fraction === undefined ? grouped : `${grouped}.${fraction}`;
}

const compactNumber = new Intl.NumberFormat("ko-KR", { notation: "compact", maximumFractionDigits: 2 });
const axisNumber = (value: number) => Math.abs(value) >= 1000 ? compactNumber.format(value) : String(value);
const compactCategory = (value: string) => {
  const chars = [...value];
  return chars.length > 23 ? chars.slice(0, 22).join("") + "…" : value;
};
const chartBlue = "#70acff";
const chartGrid = "#2a3547";
const tickStyle = { fill: "#a6b3c7", fontSize: 12 };

function DataTable({
  dimension, metrics, rows,
}: { dimension: string; metrics: Metric[]; rows: { key: string; values: DisplayValue[] }[] }) {
  return (
    <div className="table-scroll" tabIndex={0} role="region" aria-label="SQL 반환 데이터 표">
      <table className="data-table">
        <thead>
          <tr>
            <th scope="col">{dimension}</th>
            {metrics.map((metric, index) => (
              <th scope="col" key={index}>{metric.label} <span>({unitNames[metric.unit]})</span></th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.key}>
              <th scope="row">{row.key}</th>
              {row.values.map((value, index) => <td key={index}>{exactValue(value)}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function ChartFrame({
  dimension, metric, rows, children, caption,
}: {
  dimension: string; metric: Metric; rows: { key: string; values: DisplayValue[] }[];
  children: ReactNode; caption?: string;
}) {
  return (
    <figure className="chart-figure">
      <figcaption>
        <strong>{metric.label} <span>({unitNames[metric.unit]})</span></strong>
        {caption && <span>{caption}</span>}
      </figcaption>
      {children}
      <details className="chart-data">
        <summary>차트 데이터 보기</summary>
        <DataTable dimension={dimension} metrics={[metric]} rows={rows} />
      </details>
    </figure>
  );
}

function ChartTooltip({ label, value, metric }: { label: string; value: number; metric: Metric }) {
  return (
    <div className="chart-tooltip">
      <strong>{label}</strong>
      <span>{metric.label} <b>{exactValue(value)} {unitNames[metric.unit]}</b></span>
    </div>
  );
}

function CategoryChart({ chart }: { chart: Extract<Visualization, { type: "bar" }> }) {
  return (
    <ChartFrame dimension={chart.dimension.label} metric={chart.metric}
      rows={chart.data.map(({ category, value }) => ({ key: category, values: [value] }))}>
      <div className="chart-scroll" tabIndex={0} role="region" aria-label="범주별 막대 차트">
        <div className="chart-canvas" style={{ height: Math.max(192, chart.data.length * 34 + 50) }}>
          <ResponsiveContainer width="100%" height="100%" initialDimension={{ width: 600, height: 192 }}>
            <BarChart data={chart.data} layout="vertical" margin={{ top: 8, right: 24, bottom: 8, left: 8 }}>
              <CartesianGrid stroke={chartGrid} horizontal={false} />
              <XAxis type="number" tick={tickStyle} tickFormatter={axisNumber}
                domain={([min, max]: readonly [number, number]) => [Math.min(min, 0), max === 0 && min === 0 ? 1 : Math.max(max, 0)]} />
              <YAxis type="category" dataKey="category" width={176} tick={tickStyle}
                tickFormatter={compactCategory} interval={0} tickLine={false} />
              <ReferenceLine x={0} stroke="#77859d" />
              <Tooltip cursor={{ fill: "#ffffff0c" }} content={({ active, label }) => {
                const row = chart.data.find(({ category }) => category === label);
                return active && row ? <ChartTooltip label={row.category} value={row.value} metric={chart.metric} /> : null;
              }} />
              <Bar dataKey="value" name={chart.metric.label} fill={chartBlue} maxBarSize={24} isAnimationActive={false} />
            </BarChart>
          </ResponsiveContainer>
        </div>
      </div>
    </ChartFrame>
  );
}

function TimeChart({ chart }: { chart: Extract<Visualization, { type: "line" }> }) {
  let segment = -1;
  const data: (typeof chart.data[number] & { segment: number; time: number })[] = [];
  for (const point of chart.data) {
    if (point.segment_start) segment += 1;
    data.push({ ...point, segment, time: dayCoordinate(point.day) });
  }
  const dateLabels = new Map(data.map((point) => [point.time, point.day]));
  // Keep edge dots inside Recharts' pointer hit area, including at fractional screen coordinates.
  const pointInset = 8;

  return (
    <ChartFrame dimension={`${chart.dimension.label} (KST)`} metric={chart.metric}
      rows={chart.data.map(({ day, value }) => ({ key: day, values: [value] }))}
      caption="서울 기준 일자 · 누락 구간은 선분을 분리합니다.">
      <div className="chart-scroll" tabIndex={0} role="region" aria-label="KST 일별 선 차트">
        <div className="chart-canvas line-canvas">
          <ResponsiveContainer width="100%" height="100%" initialDimension={{ width: 600, height: 260 }}>
            <LineChart data={data} margin={{ top: 14, right: 54, bottom: 12, left: 4 }}>
              <CartesianGrid stroke={chartGrid} vertical={false} />
              <XAxis type="number" dataKey="time" domain={["dataMin", "dataMax"]} ticks={data.map(({ time }) => time)}
                tickFormatter={(time: number) => dateLabels.get(time) ?? ""} tick={tickStyle} minTickGap={24}
                padding={{ left: pointInset, right: pointInset }} />
              <YAxis tick={tickStyle} tickFormatter={axisNumber} padding={{ top: pointInset, bottom: pointInset }} />
              <Tooltip content={({ active, label }) => {
                const row = data.find(({ time }) => time === label);
                return active && row ? <ChartTooltip label={`${row.day} (KST)`} value={row.value} metric={chart.metric} /> : null;
              }} />
              {Array.from({ length: segment + 1 }, (_, index) => (
                <Line key={index} type="linear" dataKey={(point: (typeof data)[number]) => point.segment === index ? point.value : null}
                  name={chart.metric.label} stroke={chartBlue} strokeWidth={2} fill={chartBlue}
                  dot={{ r: 4, fill: chartBlue }} connectNulls={false} isAnimationActive={false} />
              ))}
            </LineChart>
          </ResponsiveContainer>
        </div>
      </div>
    </ChartFrame>
  );
}

function VisualizationBody({ chart }: { chart: Visualization }) {
  switch (chart.type) {
    case "kpi":
      return (
        <dl className="kpi-grid">
          {chart.data.map(({ metric, value }, index) => (
            <div className="kpi" key={index}>
              <dt>{metric.label}</dt>
              <dd>{exactValue(value)} <small>{unitNames[metric.unit]}</small></dd>
            </div>
          ))}
        </dl>
      );
    case "bar":
      return <CategoryChart chart={chart} />;
    case "line":
      return <TimeChart chart={chart} />;
    case "table":
      return <DataTable dimension={chart.dimension.label + (chart.dimension.type === "day" ? " (KST)" : "")}
        metrics={chart.metrics} rows={chart.data} />;
  }
}

const visualizationNames = { kpi: "KPI", bar: "막대 차트", line: "선 차트", table: "표" };

export function VisualizationPanel({ visualization }: { visualization: Visualization }) {
  const { title, scope, source_views, type } = visualization;
  return (
    <section className="visualization" aria-labelledby="visualization-title">
      <div className="panel-heading">
        <h2 id="visualization-title"><BarChart3 size={20} aria-hidden /> {title}</h2>
        <span className="chart-type">{visualizationNames[type]}</span>
      </div>
      <div className="visualization-body"><VisualizationBody chart={visualization} /></div>
      <div className="sql-evidence">
        <div><Database size={15} aria-hidden /><strong>SQL 조회 출처</strong>
          {source_views.map((view) => <code key={view}>{view}</code>)}
        </div>
        <div className="scope-tags">
          <span>답변에 전달된 행 {scope.row_count}개</span>
          <span>{scope.has_filters ? "WHERE 조건 있음" : "WHERE 조건 없음"}</span>
          <span>{scope.sql_limit === null ? "명시적 LIMIT 없음" : `SQL 조회 제한 · LIMIT ${exactValue(scope.sql_limit)}`}</span>
        </div>
        <p>이 결과는 실제 SQL 조회 범위를 표시합니다. 질문과 조회 조건이 맞는지는 답변과 함께 확인할 수 있습니다.</p>
      </div>
    </section>
  );
}
