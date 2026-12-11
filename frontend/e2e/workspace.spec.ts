import { expect, test } from "@playwright/test";
import type { Locator, Page, Route } from "@playwright/test";
import { resolve } from "node:path";
import { busyResponse, fixture } from "../tests/fixtures";
import phase8cLine from "../tests/fixtures/phase-8c-line.json" with { type: "json" };

type Handler = (route: Route) => Promise<void>;
const questionBox = (page: Page) => page.getByRole("textbox", { name: "분석 질문" });

async function mockApi(page: Page, ask?: Handler, ready?: Handler) {
  await page.route("**/health", (route) => route.fulfill({ json: { status: "ok" } }));
  await page.route("**/ready", ready ?? ((route) => route.fulfill({ json: { status: "ready" } })));
  await page.context().route("**/openapi.json", (route) => route.fulfill({
    json: { openapi: "3.1.0", info: { title: "GameOps Copilot", version: "0.1.0" }, paths: {} },
  }));
  await page.route("**/api/v1/ask", ask ?? ((route) => route.abort("failed")));
}

function respondWith(key: "kpi" | "bar" | "line" | "table" | "rag"): Handler {
  const { response } = fixture(key);
  return (route) => route.fulfill({ json: response, headers: { "X-Request-ID": response.request_id } });
}

async function submit(page: Page, question: string) {
  await questionBox(page).fill(question);
  await page.getByRole("button", { name: "분석 실행", exact: true }).click();
}

async function screenshot(page: Page, name: string) {
  if (process.env.GAMEOPS_CAPTURE === "1") {
    const path = resolve("../reports/evaluation/frontend-phase-8b", name + ".png");
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({ fullPage: true, path, animations: "disabled" });
  }
}

const unexpectedConsole = new WeakMap<Page, string[]>();
test.beforeEach(async ({ page }) => {
  const errors: string[] = [];
  unexpectedConsole.set(page, errors);
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => {
    if (!["warning", "error"].includes(message.type())) return;
    const url = message.location().url;
    const expectedTransport = /\/(?:api\/v1\/ask|health|ready)$/u.test(url)
      && /^Failed to load resource:/u.test(message.text());
    if (!expectedTransport) errors.push(message.text());
  });
});

test.afterEach(async ({ page }) => {
  expect(unexpectedConsole.get(page)).toEqual([]);
});

test("initial workspace, keyboard navigation, sidebar, and API specification", async ({ page }) => {
  await mockApi(page);
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "운영 데이터를 질문하세요" })).toBeVisible();
  await expect(page.getByText("API 연결됨")).toBeVisible();
  await expect(page.getByText("서비스 준비 완료")).toBeVisible();
  await expect(page.getByRole("button", { name: "분석 실행" })).toBeDisabled();
  await screenshot(page, "01-initial-desktop");
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "분석 화면으로 이동" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("main")).toBeFocused();
  const sidebarToggle = page.getByRole("button", { name: "사이드바 접기" });
  await sidebarToggle.click();
  await expect(page.getByRole("complementary", { name: "분석 탐색" })).toBeHidden();
  await page.getByRole("button", { name: "사이드바 펼치기" }).click();
  await expect(page.getByRole("complementary", { name: "분석 탐색" })).toBeVisible();
  await page.getByRole("button", { name: /아데나 출시 상품과 결제액 상위 2개/ }).click();
  await expect(questionBox(page)).toHaveValue(fixture("bar").question);
  await expect(questionBox(page)).toBeFocused();
  await expect(page.getByRole("heading", { name: "분석 답변" })).toHaveCount(0);
  const [popup] = await Promise.all([
    page.waitForEvent("popup"), page.getByRole("link", { name: "API 명세" }).click(),
  ]);
  await expect(popup).toHaveURL(/\/openapi\.json$/u);
  await expect(popup.locator("body")).toContainText("GameOps Copilot");
  await popup.close();
});

test("pending shows real elapsed time and prevents duplicate requests, then displays KPI", async ({ page }) => {
  const { question, response } = fixture("kpi");
  let release!: () => void;
  const gate = new Promise<void>((resolve) => { release = resolve; });
  let requests = 0;
  await mockApi(page, async (route) => {
    requests += 1;
    expect(route.request().postDataJSON()).toEqual({ question });
    await gate;
    await respondWith("kpi")(route);
  });
  await page.goto("/");
  await expect(page.getByText("서비스 준비 완료")).toBeVisible();
  await submit(page, question);
  await expect(page.getByRole("heading", { name: "분석 실행 중" })).toBeVisible();
  await expect(page.getByRole("timer")).toHaveText(/[1-9]\d*초 경과/u);
  await expect(page.getByRole("button", { name: "분석 중" })).toBeDisabled();
  await expect(questionBox(page)).toBeDisabled();
  await expect(page.getByText("서비스 준비 완료")).toBeVisible();
  await screenshot(page, "02-loading");
  await page.keyboard.press("Enter");
  release();
  await expect(page.getByRole("heading", { name: "주요 집계" })).toBeVisible();
  await expect(page.getByText("11 건수")).toBeVisible();
  await expect(page.getByText("220 스태미나")).toBeVisible();
  await expect(page.getByText(response.request_id)).toBeVisible();
  await expect(page.getByText(response.elapsed_ms.toLocaleString("ko-KR") + " ms")).toBeVisible();
  expect(requests).toBe(1);
  await screenshot(page, "03-kpi");
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.getByRole("button", { name: "답변 복사" }).click();
  await expect(page.getByText("복사됨")).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(response.answer);
});

test("Bar retains source order, gives exact tooltip, and reports the SQL limit", async ({ page }) => {
  await mockApi(page, respondWith("bar"));
  await page.goto("/");
  await submit(page, fixture("bar").question);
  const chart = page.getByRole("region", { name: "범주별 막대 차트" });
  await expect(chart).toBeVisible();
  await expect(chart.locator(".recharts-yAxis-tick-labels .recharts-cartesian-axis-tick-value"))
    .toHaveText(["ADENA_GACHA_PACK", "DIAMOND_MEDIUM"]);
  const bars = chart.locator(".recharts-bar-rectangle");
  await expect(bars).toHaveCount(2);
  await bars.first().locator("path").hover();
  await expect(chart.getByText("66,000 KRW", { exact: true })).toBeVisible();
  await expect(page.getByText("SQL 조회 제한 · LIMIT 2")).toBeVisible();
  await expect(page.getByRole("heading", { name: "시스템 확인 정보" })).toBeVisible();
  await page.getByText("차트 데이터 보기").click();
  const table = page.getByRole("region", { name: "SQL 반환 데이터 표" });
  await expect(table.getByRole("rowheader")).toHaveText(["ADENA_GACHA_PACK", "DIAMOND_MEDIUM"]);
  await expect(table.getByRole("cell")).toHaveText(["66,000", "23,800"]);
  await screenshot(page, "04-bar");
});

test("existing synthetic Line renders singleton dots and no connection across a missing day", async ({ page }) => {
  await mockApi(page, respondWith("line"));
  await page.goto("/");
  await submit(page, fixture("line").question);
  const chart = page.getByRole("region", { name: "KST 일별 선 차트" });
  await expect(chart).toBeVisible();
  await expect(chart.locator(".recharts-xAxis-tick-labels .recharts-cartesian-axis-tick-value"))
    .toHaveText(["2026-09-30", "2026-10-02"]);
  await expect(chart.locator(".recharts-line-dot")).toHaveCount(2);
  const dots = await chart.locator(".recharts-line-dot").evaluateAll((elements) => (
    elements.map((element) => Number(element.getAttribute("cx")))
  ));
  expect(dots[1]).toBeGreaterThan(dots[0]);
  for (const path of await chart.locator(".recharts-line-curve").evaluateAll((nodes) => nodes.map((node) => node.getAttribute("d")))) {
    expect(path ?? "").not.toMatch(/L/u);
  }
  await chart.locator(".recharts-line-dot").first().hover();
  await expect(chart.getByText("2026-09-30 (KST)", { exact: true })).toBeVisible();
  await expect(chart.getByText("60 건수", { exact: true })).toBeVisible();
  await page.getByText("차트 데이터 보기").click();
  await expect(page.getByRole("rowheader")).toHaveText(["2026-09-30", "2026-10-02"]);
  await expect(page.getByRole("cell")).toHaveText(["60", "12"]);
  await screenshot(page, "05-line-synthetic");
});

test("Table preserves KST dates, column mapping and archived Decimal values", async ({ page }) => {
  await mockApi(page, respondWith("table"));
  await page.goto("/");
  await submit(page, fixture("table").question);
  const table = page.getByRole("region", { name: "SQL 반환 데이터 표" });
  await expect(table.getByRole("columnheader")).toHaveText([
    "세션 시작일 (KST)", "세션 수 (건수)", "종료된 세션의 지속 시간 평균 (초)",
  ]);
  await expect(table.getByRole("rowheader")).toHaveText(["2026-09-30", "2026-10-01"]);
  await expect(table.getByRole("cell")).toHaveText(["60", "1892.8833333333333333", "56", "2221.3392857142857143"]);
  await expect(page.getByText("ops.v_session_details").first()).toBeVisible();
  await screenshot(page, "06-table");
});

test("RAG-only result with null visualization, RAM history and a reload", async ({ page }) => {
  let calls = 0;
  await mockApi(page, async (route) => { calls += 1; await respondWith("rag")(route); });
  await page.goto("/");
  const { question } = fixture("rag");
  await submit(page, question);
  await expect(page.getByRole("heading", { name: "분석 답변" })).toBeVisible();
  await expect(page.locator(".route-tag")).toHaveText("RAG");
  await expect(page.getByText(/같은 기능이라고 단정하기 어렵습니다/u)).toBeVisible();
  await expect(page.locator(".visualization")).toHaveCount(0);
  await screenshot(page, "07-rag");
  await page.getByRole("button", { name: "새 분석" }).click();
  await expect(questionBox(page)).toHaveValue("");
  await page.getByRole("navigation", { name: "이전 분석 결과" }).getByRole("button").click();
  await expect(page.getByRole("heading", { name: question })).toBeVisible();
  expect(calls).toBe(1);
  await page.reload();
  await expect(page.getByText("완료된 분석이 여기에 표시됩니다.")).toBeVisible();
});

test("AGENT_BUSY is actionable without altering Ready, the draft, or resending", async ({ page }) => {
  let calls = 0;
  await mockApi(page, (route) => {
    calls += 1;
    return route.fulfill({ status: 503, json: busyResponse, headers: { "X-Request-ID": busyResponse.request_id } });
  });
  await page.goto("/");
  const { question } = fixture("bar");
  await submit(page, question);
  await expect(page.getByRole("alert")).toContainText("다른 분석이 아직 실행 중입니다");
  await expect(page.getByText("서비스 준비 완료")).toBeVisible();
  await expect(questionBox(page)).toHaveValue(question);
  await expect(page.getByText(busyResponse.request_id)).toBeVisible();
  await screenshot(page, "08-agent-busy");
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.getByRole("button", { name: "요청 ID 복사" }).click();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(busyResponse.request_id);
  expect(calls).toBe(1);
});

test("network failure preserves question and explains possible continued server execution", async ({ page }) => {
  let calls = 0;
  for (const endpoint of ["health", "ready"]) {
    await page.route("**/" + endpoint, (route) => route.abort("connectionrefused"));
  }
  await page.route("**/api/v1/ask", (route) => {
    calls += 1;
    return route.abort("connectionrefused");
  });
  await page.goto("/");
  await expect(page.getByText("서버 연결 실패")).toBeVisible();
  await expect(page.getByText("준비 확인 불가")).toBeVisible();
  await submit(page, fixture("kpi").question);
  await expect(page.getByRole("alert")).toContainText("이전 분석이 계속 실행 중일 수");
  await expect(questionBox(page)).toHaveValue(fixture("kpi").question);
  expect(calls).toBe(1);
  await screenshot(page, "09-offline");
});

test("Ready failure is separate from API connectivity", async ({ page }) => {
  await mockApi(page, undefined, (route) => route.fulfill({
    status: 503, json: { ...busyResponse, error_code: "SERVICE_NOT_READY", message: "Service is not ready." },
  }));
  await page.goto("/");
  await expect(page.getByText("API 연결됨")).toBeVisible();
  await expect(page.getByText("서비스 준비 실패")).toBeVisible();
});

test("narrow layout contains wide table and supports analysis navigation", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await mockApi(page, respondWith("table"));
  await page.goto("/");
  await expect(page.getByRole("button", { name: "사이드바 펼치기" })).toBeVisible();
  await expect(page.getByText("서비스 준비 완료")).toBeVisible();
  await screenshot(page, "10-mobile-initial");
  await page.getByRole("button", { name: /일별 세션 수와 평균 지속 시간/ }).click();
  await expect(questionBox(page)).toHaveValue(fixture("table").question);
  await page.getByRole("button", { name: "분석 실행" }).click();
  const table = page.getByRole("region", { name: "SQL 반환 데이터 표" });
  await expect(table).toBeVisible();
  expect(await table.evaluate((element) => element.scrollWidth > element.clientWidth)).toBe(true);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
  await screenshot(page, "11-mobile-table");
  await page.getByRole("button", { name: "사이드바 펼치기" }).click();
  await page.getByRole("navigation", { name: "이전 분석 결과" }).getByRole("button").click();
  await expect(page.getByRole("complementary")).toBeHidden();
  await expect(page.getByRole("heading", { name: "분석 답변" })).toBeVisible();
});

test("browser IME events do not submit until committed with Enter", async ({ page }) => {
  let calls = 0;
  await mockApi(page, (route) => {
    calls += 1;
    expect(route.request().postDataJSON()).toEqual({ question: "한글 질문\n두 번째 줄" });
    return respondWith("rag")(route);
  });
  await page.goto("/");
  const input = questionBox(page);
  await input.fill("한글 질문");
  await input.dispatchEvent("compositionstart");
  await input.dispatchEvent("keydown", { key: "Enter", isComposing: true });
  await input.dispatchEvent("compositionend");
  await input.dispatchEvent("keydown", { key: "Enter", isComposing: true });
  await expect(page.getByRole("heading", { name: "운영 데이터를 질문하세요" })).toBeVisible();
  expect(calls).toBe(0);
  await input.press("Shift+Enter");
  await page.keyboard.insertText("두 번째 줄");
  await input.press("Enter");
  await expect(page.getByRole("heading", { name: "분석 답변" })).toBeVisible();
  expect(calls).toBe(1);
});

test("Line connects adjacent dates and preserves the wider calendar gap before a singleton", async ({ page }) => {
  const { question, response } = fixture("line");
  const chart = response.visualization;
  if (chart?.type !== "line") throw new Error("Line fixture missing");
  // Same synthetic rows as test_daily_line_preserves_kst_dates_sorts_and_marks_missing_days.
  const visualization = { ...chart, scope: { ...chart.scope, row_count: 3 }, data: [
    { day: "2026-09-30", value: 2, segment_start: true },
    { day: "2026-10-01", value: 5, segment_start: false },
    { day: "2026-10-03", value: 7, segment_start: true },
  ] };
  await mockApi(page, (route) => route.fulfill({ json: { ...response, visualization } }));
  await page.goto("/");
  await submit(page, question);
  const region = page.getByRole("region", { name: "KST 일별 선 차트" });
  const dots = region.locator(".recharts-line-dot");
  await expect(dots).toHaveCount(3);
  const [first, next, last] = await dots.evaluateAll((nodes) => nodes.map((node) => Number(node.getAttribute("cx"))));
  expect((last - next) / (next - first)).toBeCloseTo(2);
  const curves = await region.locator(".recharts-line-curve").evaluateAll((nodes) => nodes.map((node) => node.getAttribute("d")));
  expect(curves.filter((path) => path?.includes("L"))).toHaveLength(1);
  for (const [index, point] of visualization.data.entries()) {
    await dots.nth(index).hover();
    await expectLineTooltip(region, point.day, point.value);
  }
});

test("Bar displays signed values around zero and keeps full category text available", async ({ page }) => {
  const { question, response } = fixture("bar");
  const chart = response.visualization;
  if (chart?.type !== "bar") throw new Error("Bar fixture missing");
  const longCode = "SYNTHETIC_" + "LONG_CATEGORY_".repeat(3);
  const visualization = { ...chart, scope: { ...chart.scope, row_count: 3, sql_limit: null }, data: [
    { category: chart.data[1].category, value: 0 },
    { category: longCode, value: -chart.data[1].value },
    chart.data[0],
  ] };
  await mockApi(page, (route) => route.fulfill({ json: { ...response, visualization } }));
  await page.goto("/");
  await submit(page, question);
  const region = page.getByRole("region", { name: "범주별 막대 차트" });
  const bars = region.locator(".recharts-bar-rectangle path");
  await expect(bars).toHaveCount(2);
  const reference = region.locator(".recharts-reference-line-line");
  const left = await bars.first().boundingBox();
  const right = await bars.last().boundingBox();
  const zero = await reference.boundingBox();
  if (!left || !right || !zero) throw new Error("Signed bars or baseline missing");
  const baseline = zero.x + zero.width / 2;
  expect(Math.abs(left.x + left.width - baseline)).toBeLessThan(1);
  expect(Math.abs(right.x - baseline)).toBeLessThan(1);
  await bars.first().hover();
  await expect(region.getByText(longCode, { exact: true })).toBeVisible();
  await expect(region.getByText("-23,800 KRW", { exact: true })).toBeVisible();
  await page.getByText("차트 데이터 보기").click();
  const dataTable = page.getByRole("region", { name: "SQL 반환 데이터 표" });
  await expect(dataTable.getByRole("rowheader")).toHaveText([chart.data[1].category, longCode, chart.data[0].category]);
  await expect(dataTable.getByRole("cell")).toHaveText(["0", "-23,800", "66,000"]);
});

test("long Markdown stays within a narrow viewport and never fetches external images", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const { question, response } = fixture("rag");
  const longCode = "LONG_VIEW_" + "X".repeat(230);
  const answer = [
    "## 운영 답변",
    "[실행](javascript:alert%281%29)",
    "<img src='https://example.org/raw.png'>",
    "![도움말](https://example.org/image.png)",
    "`" + longCode + "`",
    "```text\n" + longCode + "\n```",
    "| 항목 | 설명 | 위치 | 값 | 단위 | 기준 |\n|---|---|---|---|---|---|\n| A | B | C | D | E | F |",
  ].join("\n\n");
  let externalRequests = 0;
  await page.route("https://example.org/**", (route) => {
    externalRequests += 1;
    return route.abort();
  });
  await mockApi(page, (route) => route.fulfill({ json: { ...response, answer } }));
  await page.goto("/");
  await submit(page, question);
  await expect(page.getByRole("heading", { name: "운영 답변" })).toBeVisible();
  await expect(page.getByText("[이미지 · 도움말]")).toBeVisible();
  await expect(page.getByRole("link", { name: "실행" })).toHaveCount(0);
  await expect(page.getByRole("img")).toHaveCount(0);
  const table = page.getByRole("region", { name: "답변 표" });
  expect(await table.evaluate((element) => element.scrollWidth > element.clientWidth)).toBe(true);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
  expect(externalRequests).toBe(0);
});


const phase8cLineQuestion = "2026년 9월 30일 오후 6시부터 10월 1일 오후 6시 직전까지(KST) 시작한 세션의 시작일별 세션 수를 날짜 오름차순으로 알려줘.";
const respondWithPhase8cLine: Handler = (route) => route.fulfill({
  json: phase8cLine,
  headers: { "X-Request-ID": phase8cLine.request_id },
});

async function expectLineTooltip(chart: Locator, day: string, value: number) {
  const tooltip = chart.locator(".chart-tooltip");
  await expect(tooltip).toBeVisible();
  await expect(tooltip.locator("strong")).toHaveText(`${day} (KST)`);
  await expect(tooltip.locator("b")).toHaveText(`${value} 건수`);
}

async function captureRemediation(page: Page, name: string) {
  if (process.env.GAMEOPS_CAPTURE_PHASE_8D === "1") {
    const path = resolve("../reports/evaluation/frontend-phase-8d", name + ".png");
    await page.screenshot({ fullPage: true, path, animations: "disabled" });
  }
}

for (const [size, viewport] of [
  ["desktop", { width: 1440, height: 1000 }],
  ["narrow", { width: 390, height: 844 }],
] as const) {
  test(`Phase 8D captured Line shows the date and exact value at both points (${size})`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await mockApi(page, respondWithPhase8cLine);
    await page.goto("/");
    await submit(page, phase8cLineQuestion);
    const chart = page.getByRole("region", { name: "KST 일별 선 차트" });
    const dots = chart.locator(".recharts-line-dot");
    await expect(dots).toHaveCount(2);

    // Recreate the fractional chart origin recorded for the failed Phase 8C center hover.
    await chart.locator(".chart-canvas").evaluate((canvas) => {
      const rect = canvas.getBoundingClientRect();
      const dx = 0.75 - (rect.x - Math.floor(rect.x));
      const dy = 0.75 - (rect.y - Math.floor(rect.y));
      canvas.style.transform = `translate(${dx}px, ${dy}px)`;
    });
    await dots.first().hover();
    await expectLineTooltip(chart, "2026-09-30", 60);
    await expect(chart.locator(".chart-tooltip")).toBeInViewport({ ratio: 0.9 });
    await captureRemediation(page, `line-first-tooltip-${size}`);
    // Use the mouse because Recharts draws the active dot over the underlying SVG node.
    const firstDot = await dots.first().boundingBox();
    if (!firstDot) throw new Error("First observation is missing");
    await page.mouse.move(20, 20);
    await expect(chart.locator(".chart-tooltip")).toBeHidden();
    await page.mouse.move(firstDot.x + firstDot.width / 2 - 2, firstDot.y + firstDot.height / 2 - 2);
    await expectLineTooltip(chart, "2026-09-30", 60);
    await dots.last().hover();
    await expectLineTooltip(chart, "2026-10-01", 56);
    await expect(chart.locator(".chart-tooltip")).toBeInViewport({ ratio: 0.9 });

    if (size === "desktop") {
      await page.mouse.move(20, 20);
      await chart.getByRole("application").focus();
      await page.keyboard.press("ArrowRight");
      await expectLineTooltip(chart, "2026-10-01", 56);
      await page.keyboard.press("ArrowLeft");
      await expectLineTooltip(chart, "2026-09-30", 60);
    }
  });
}

test("Phase 8D copies the selected successful request ID with the keyboard and from history", async ({ page }) => {
  const rag = fixture("rag");
  let asks = 0;
  await mockApi(page, (route) => {
    asks += 1;
    return route.request().postDataJSON().question === phase8cLineQuestion
      ? respondWithPhase8cLine(route)
      : respondWith("rag")(route);
  });
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.goto("/");
  const copyId = page.getByRole("button", { name: "요청 ID 복사", exact: true });
  const feedback = page.locator(".request-meta").getByRole("status");
  const clipboard = () => page.evaluate(() => navigator.clipboard.readText());

  await submit(page, phase8cLineQuestion);
  await expect(page.getByRole("region", { name: "분석 결과" })).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(copyId).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(feedback).toHaveText("복사됨");
  expect(await clipboard()).toBe(phase8cLine.request_id);
  await expect(page.getByRole("region", { name: "KST 일별 선 차트" })).toBeVisible();
  await captureRemediation(page, "request-id-copied");

  await page.getByRole("button", { name: "새 분석" }).click();
  await submit(page, rag.question);
  await copyId.click();
  await expect(feedback).toHaveText("복사됨");
  expect(await clipboard()).toBe(rag.response.request_id);

  await page.getByRole("navigation", { name: "이전 분석 결과" })
    .getByRole("button", { name: phase8cLineQuestion, exact: true }).click();
  await expect(page.getByRole("heading", { name: phase8cLineQuestion })).toBeVisible();
  await expect(feedback).toHaveText("");
  await copyId.click();
  await expect(feedback).toHaveText("복사됨");
  expect(await clipboard()).toBe(phase8cLine.request_id);

  await page.getByRole("button", { name: "답변 복사" }).click();
  await expect.poll(clipboard).toBe(phase8cLine.answer);
  expect(asks).toBe(2);
});

test("Phase 8D reports a clipboard error for a successful result and allows retry", async ({ page }) => {
  await mockApi(page, respondWithPhase8cLine);
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.addInitScript(() => {
    const write = navigator.clipboard.writeText.bind(navigator.clipboard);
    navigator.clipboard.writeText = () => {
      navigator.clipboard.writeText = write;
      return Promise.reject(new DOMException("Clipboard access denied", "NotAllowedError"));
    };
  });
  await page.goto("/");
  await submit(page, phase8cLineQuestion);
  const copyId = page.getByRole("button", { name: "요청 ID 복사", exact: true });
  const feedback = page.locator(".request-meta").getByRole("status");
  await copyId.click();
  await expect(feedback).toHaveText("복사 실패");
  await expect(page.getByRole("region", { name: "KST 일별 선 차트" })).toBeVisible();
  await captureRemediation(page, "request-id-copy-failed");
  await copyId.click();
  await expect(feedback).toHaveText("복사됨");
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(phase8cLine.request_id);
});

test("Phase 8D serves and decodes the local favicon in preview", async ({ page }) => {
  await mockApi(page);
  const faviconFailures: string[] = [];
  page.on("response", (response) => {
    if (/\/favicon\./u.test(response.url()) && !response.ok()) faviconFailures.push(response.url());
  });
  await page.goto("/");
  const icon = page.locator('link[rel="icon"]');
  await expect(icon).toHaveCount(1);
  const href = await icon.evaluate((link: HTMLLinkElement) => link.href);
  expect(new URL(href).origin).toBe(new URL(page.url()).origin);
  const response = await page.request.get(href);
  expect(response.status()).toBe(200);
  expect(response.headers()["content-type"]).toContain("image/");
  await page.evaluate(async (src) => {
    const image = new Image();
    image.src = src;
    await image.decode();
  }, href);
  expect(faviconFailures).toEqual([]);
});
