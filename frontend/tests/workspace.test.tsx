import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import App from "../src/App";
import { questionPayload } from "../src/question";
import { busyResponse, fixture } from "./fixtures";

let handleAsk: ReturnType<typeof vi.fn<(input: RequestInit) => Promise<Response>>>;
beforeEach(() => {
  handleAsk = vi.fn(async () => Response.json(fixture("rag").response));
  vi.stubGlobal("fetch", vi.fn(async (path: string, init: RequestInit) => {
    switch (path) {
      case "/health": return Response.json({ status: "ok" });
      case "/ready": return Response.json({ status: "ready" });
      case "/api/v1/ask": return handleAsk(init);
      default: throw new Error(`Unexpected path: ${path}`);
    }
  }));
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const question = () => screen.getByRole("textbox", { name: "분석 질문" });
const send = () => screen.getByRole("button", { name: "분석 실행" });
const enter = (target: HTMLElement) => fireEvent.keyDown(target, { key: "Enter" });

it("fills the original question from a recommendation and submits only when asked", async () => {
  render(<App />);
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: /메인 1-1 도전 건수/ }));
  expect(question()).toHaveValue(fixture("kpi").question);
  expect(question()).toHaveFocus();
  expect(handleAsk).not.toHaveBeenCalled();
  await user.click(send());
  expect(await screen.findByRole("heading", { name: "분석 답변" })).toBeVisible();
  expect(JSON.parse(String(handleAsk.mock.calls[0][0].body))).toEqual({ question: fixture("kpi").question });
});

it("rejects empty, spaced and over-limit input and counts Unicode scalar values", async () => {
  render(<App />);
  expect(send()).toBeDisabled();
  fireEvent.change(question(), { target: { value: " \u0085\n" } });
  expect(send()).toBeDisabled();
  enter(question());
  fireEvent.change(question(), { target: { value: "😀".repeat(1001) } });
  expect(screen.getByText("1,001 / 1,000")).toBeVisible();
  expect(question()).toHaveAttribute("aria-invalid", "true");
  expect(send()).toBeDisabled();
  enter(question());
  expect(handleAsk).not.toHaveBeenCalled();
  fireEvent.change(question(), { target: { value: " " + "😀".repeat(1000) + " " } });
  expect(send()).toBeEnabled();
  enter(question());
  expect(await screen.findByText("분석 완료")).toBeVisible();
  expect(JSON.parse(String(handleAsk.mock.calls[0][0].body)).question).toBe("😀".repeat(1000));
  expect(questionPayload("\uFEFF")).toEqual({ question: "\uFEFF", length: 1 });
});

it("ignores Hangul IME Enter and repeated Enter, and supports Shift+Enter", async () => {
  render(<App />);
  const user = userEvent.setup();
  await user.click(question());
  fireEvent.compositionStart(question());
  fireEvent.change(question(), { target: { value: "한글 질문" } });
  enter(question());
  fireEvent.compositionEnd(question());
  fireEvent.keyDown(question(), { key: "Enter", isComposing: true });
  fireEvent.keyDown(question(), { key: "Enter", keyCode: 229 });
  fireEvent.keyDown(question(), { key: "Enter", repeat: true });
  expect(handleAsk).not.toHaveBeenCalled();
  const textarea = question() as HTMLTextAreaElement;
  textarea.setSelectionRange(textarea.value.length, textarea.value.length);
  await user.keyboard("{Shift>}{Enter}{/Shift}");
  expect(question()).toHaveValue("한글 질문\n");
  await user.keyboard("{Enter}");
  expect(await screen.findByText("분석 완료")).toBeVisible();
  expect(handleAsk).toHaveBeenCalledTimes(1);
});

it("shows elapsed time and keeps API Ready during an in-flight request", async () => {
  const { response } = fixture("kpi");
  let complete!: (response: Response) => void;
  handleAsk.mockImplementationOnce(() => new Promise((resolve) => { complete = resolve; }));
  render(<App />);
  await screen.findByText("서비스 준비 완료");
  vi.useFakeTimers({ toFake: ["performance", "setInterval", "clearInterval"] });
  fireEvent.change(question(), { target: { value: "세션 질문" } });
  enter(question());
  const pending = screen.getByRole("button", { name: "분석 중" });
  expect(pending).toBeDisabled();
  expect(screen.getByRole("timer")).toHaveTextContent("0초 경과");
  act(() => vi.advanceTimersByTime(2200));
  expect(screen.getByRole("timer")).toHaveTextContent("2초 경과");
  expect(screen.getByText("서비스 준비 완료")).toBeVisible();
  enter(question());
  fireEvent.click(pending);
  expect(handleAsk).toHaveBeenCalledTimes(1);
  await act(async () => complete(Response.json(response)));
  expect(screen.getByRole("heading", { name: "분석 답변" })).toBeVisible();
  expect(screen.queryByRole("timer")).not.toBeInTheDocument();
});

it("reopens and clears in-memory records and posts independent questions", async () => {
  handleAsk.mockResolvedValueOnce(Response.json(fixture("rag").response));
  handleAsk.mockResolvedValueOnce(Response.json(fixture("kpi").response));
  render(<App />);
  fireEvent.change(question(), { target: { value: "첫 질문" } });
  enter(question());
  await screen.findByRole("heading", { name: "첫 질문" });
  fireEvent.click(screen.getByRole("button", { name: "새 분석" }));
  expect(question()).toHaveValue("");
  fireEvent.change(question(), { target: { value: "별도 질문" } });
  enter(question());
  await screen.findByRole("heading", { name: "주요 집계" });
  expect(handleAsk.mock.calls.map(([init]) => JSON.parse(String(init.body)))).toEqual([
    { question: "첫 질문" }, { question: "별도 질문" },
  ]);
  const history = screen.getByRole("navigation", { name: "이전 분석 결과" });
  fireEvent.click(within(history).getByRole("button", { name: "첫 질문" }));
  expect(screen.getByRole("heading", { name: "첫 질문" })).toBeVisible();
  expect(screen.queryByRole("heading", { name: "주요 집계" })).not.toBeInTheDocument();
  expect(handleAsk).toHaveBeenCalledTimes(2);
  fireEvent.click(screen.getByRole("button", { name: "분석 기록 초기화" }));
  expect(screen.queryByRole("navigation", { name: "이전 분석 결과" })).not.toBeInTheDocument();
  expect(screen.getByText("새로고침하면 분석 기록이 사라집니다.")).toBeVisible();
});

it("preserves the failed draft and retries only through manual submission", async () => {
  handleAsk
    .mockResolvedValueOnce(Response.json(busyResponse, { status: 503 }))
    .mockRejectedValueOnce(new TypeError("Failed to fetch"));
  render(<App />);
  fireEvent.change(question(), { target: { value: "질문 초안 \n" } });
  enter(question());
  expect(await screen.findByRole("alert")).toHaveTextContent("다른 분석이 아직 실행 중입니다");
  expect(question()).toHaveValue("질문 초안 \n");
  expect(screen.getByText(busyResponse.request_id)).toBeVisible();
  expect(handleAsk).toHaveBeenCalledTimes(1);
  enter(question());
  await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("이전 분석이 계속 실행 중일 수"));
  expect(question()).toHaveValue("질문 초안 \n");
  expect(handleAsk).toHaveBeenCalledTimes(2);
});
