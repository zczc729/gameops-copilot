import { render, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { isVisualization } from "../src/api/contract";
import { AnswerMarkdown } from "../src/components/Answer";
import { VisualizationPanel } from "../src/components/Visualization";
import { fixture } from "./fixtures";

it("renders Markdown structure and Answer Provenance unchanged", () => {
  render(<AnswerMarkdown answer={fixture("bar").response.answer} />);
  expect(screen.getByRole("heading", { name: "시스템 확인 정보" })).toBeVisible();
  expect(screen.getByText("ops.v_commerce_events")).toBeVisible();
  expect(screen.getByRole("table")).toBeVisible();
  expect(screen.getAllByRole("list").length).toBeGreaterThan(0);
});

it("renders safe links, code and image labels while blocking raw HTML and dangerous URLs", () => {
  const code = "ops." + "extra_long_view_name_".repeat(10);
  render(<AnswerMarkdown answer={[
    "## 제목", "**강조**와 `" + code + "`",
    "<img src='https://example.org/raw.png' onerror='window.hacked=1'>",
    "[실행](javascript:alert%281%29) [외부 문서](https://example.org/) [외부 프로토콜](//example.org/)",
    "![도움말](https://example.org/image.png)", "```sql\nSELECT 1\n```",
  ].join("\n\n")} />);
  expect(screen.getByRole("heading", { name: "제목" })).toBeVisible();
  expect(screen.getByText(code)).toHaveProperty("tagName", "CODE");
  expect(screen.getByText("SELECT 1")).toBeVisible();
  const safe = screen.getByRole("link", { name: "외부 문서" });
  expect(safe).toHaveAttribute("href", "https://example.org/");
  expect(safe).toHaveAttribute("rel", "noopener noreferrer");
  expect(screen.getByText("실행")).not.toHaveAttribute("href");
  expect(screen.getByText("외부 프로토콜")).not.toHaveAttribute("href");
  expect(screen.queryByRole("img")).not.toBeInTheDocument();
  expect(screen.getByText("[이미지 · 도움말]")).toBeVisible();
});

it("renders KPI measures in provided order with units and zero preserved", () => {
  const chart = fixture("kpi").response.visualization;
  if (chart?.type !== "kpi") throw new Error("KPI fixture missing");
  render(<VisualizationPanel visualization={{
    ...chart,
    data: [chart.data[0], { ...chart.data[1], value: 0 }],
  }} />);
  expect(screen.getAllByRole("term").map((node) => node.textContent)).toEqual(["도전 수", "소비 스태미나 합계"]);
  expect(screen.getAllByRole("definition").map((node) => node.textContent)).toEqual(["11 건수", "0 스태미나"]);
  expect(screen.getByText("ops.v_stage_attempt_details")).toBeVisible();
  expect(screen.getByText("답변에 전달된 행 1개")).toBeVisible();
});

it("aligns table rows and columns and preserves zero, Decimal scale, and ratio", () => {
  const chart = fixture("table").response.visualization;
  if (chart?.type !== "table") throw new Error("Table fixture missing");
  const metrics = [chart.metrics[0], { ...chart.metrics[1], unit: "ratio" as const }];
  render(<VisualizationPanel visualization={{ ...chart, metrics, data: [
    { key: chart.data[0].key, values: [0, "0.1250000000000000001"] },
    chart.data[1],
  ] }} />);
  const rows = screen.getAllByRole("row");
  expect(within(rows[0]).getAllByRole("columnheader").map((node) => node.textContent)).toEqual([
    "세션 시작일 (KST)", "세션 수 (건수)", "종료된 세션의 지속 시간 평균 (비율)",
  ]);
  expect(within(rows[1]).getByRole("rowheader")).toHaveTextContent("2026-09-30");
  expect(within(rows[1]).getAllByRole("cell").map((node) => node.textContent)).toEqual(["0", "0.1250000000000000001"]);
  expect(within(rows[2]).getAllByRole("cell").map((node) => node.textContent))
    .toEqual(["56", "2221.3392857142857143"]);
});

it("rejects malformed chart dimensions, points, gaps, or table rows", () => {
  const bar = fixture("bar").response.visualization;
  const line = fixture("line").response.visualization;
  const table = fixture("table").response.visualization;
  if (bar?.type !== "bar" || line?.type !== "line" || table?.type !== "table") throw new Error("Missing fixture");
  expect(isVisualization({ ...bar, dimension: { ...bar.dimension, source_column: "duration_seconds" } })).toBe(false);
  expect(isVisualization({ ...bar, data: [{ ...bar.data[0], value: "66000" }, bar.data[1]] })).toBe(false);
  expect(isVisualization({ ...bar, data: [{ ...bar.data[0], value: -1 }, { ...bar.data[1], value: 0 }] })).toBe(true);
  expect(isVisualization({ ...line, data: [{ ...line.data[0], day: "2026-09-31" }, line.data[1]] })).toBe(false);
  expect(isVisualization({ ...line, data: [line.data[0], { ...line.data[1], segment_start: false }] })).toBe(false);
  expect(isVisualization({ ...line, data: [...line.data].reverse() })).toBe(false);
  expect(isVisualization({ ...table, data: [{ ...table.data[0], values: [0] }, table.data[1]] })).toBe(false);
  expect(isVisualization({ ...table, scope: { ...table.scope, row_count: 0 } })).toBe(false);
});
