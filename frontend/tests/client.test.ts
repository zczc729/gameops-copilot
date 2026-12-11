import { afterEach, describe, expect, it, vi } from "vitest";
import { askQuestion, getHealth, getOpenApi, getReady } from "../src/api/client";
import { busyResponse, fixture } from "./fixtures";

function stub(response: Response) {
  const fetch = vi.fn().mockResolvedValue(response);
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

afterEach(() => vi.unstubAllGlobals());

describe("Ask API client", () => {
  it.each(["kpi", "bar", "line", "table", "rag"] as const)("validates and preserves %s", async (type) => {
    const { response, question } = fixture(type);
    const fetch = stub(Response.json(response, { headers: { "X-Request-ID": response.request_id } }));
    await expect(askQuestion(question)).resolves.toEqual(response);
    expect(fetch).toHaveBeenCalledExactlyOnceWith("/api/v1/ask", {
      method: "POST", cache: "no-store", redirect: "error",
      headers: { Accept: "application/json", "Content-Type": "application/json" },
      body: JSON.stringify({ question }),
    });
  });

  it.each([
    [400, "BAD_REQUEST"], [422, "VALIDATION_ERROR"], [503, "AGENT_BUSY"], [503, "SERVICE_NOT_READY"],
    [500, "INTERNAL_ERROR"], [429, "HTTP_ERROR"], [405, "METHOD_NOT_ALLOWED"],
  ])("reads HTTP %s API error %s without retry", async (status, code) => {
    const error = { ...busyResponse, error_code: code };
    const fetch = stub(Response.json(error, { status }));
    await expect(askQuestion("질문")).rejects.toMatchObject({ kind: "api", status, code, requestId: error.request_id });
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("distinguishes malformed JSON from invalid API contracts", async () => {
    const fetch = stub(new Response("{", { headers: { "X-Request-ID": busyResponse.request_id } }));
    await expect(askQuestion("질문")).rejects.toMatchObject({
      kind: "invalid_json", status: 200, requestId: busyResponse.request_id,
    });
    const { response } = fixture("rag");
    const missing = Object.fromEntries(Object.entries(response).filter(([key]) => key !== "visualization"));
    fetch.mockResolvedValueOnce(Response.json(missing));
    await expect(askQuestion("질문")).rejects.toMatchObject({ kind: "contract", status: 200 });
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it("keeps HTTP status for a gateway failure and malformed API errors", async () => {
    const fetch = stub(new Response("Bad Gateway", { status: 502 }));
    await expect(askQuestion("질문")).rejects.toMatchObject({ kind: "http", status: 502 });
    fetch.mockResolvedValueOnce(Response.json({ status: "failed" }, { status: 503 }));
    await expect(askQuestion("질문")).rejects.toMatchObject({ kind: "contract", status: 503 });
  });

  it("rejects mismatched server request IDs", async () => {
    const { response } = fixture("rag");
    stub(Response.json(response, { headers: { "X-Request-ID": busyResponse.request_id } }));
    await expect(askQuestion("질문")).rejects.toMatchObject({ kind: "contract", requestId: busyResponse.request_id });
  });

  it("distinguishes a network failure and does not resend", async () => {
    const fetch = vi.fn().mockRejectedValue(new TypeError("Failed to fetch"));
    vi.stubGlobal("fetch", fetch);
    await expect(askQuestion("질문")).rejects.toMatchObject({ kind: "network" });
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("distinguishes a connection lost while receiving the body", async () => {
    const response = Response.json({});
    vi.spyOn(response, "text").mockRejectedValue(new TypeError("Connection closed"));
    const fetch = stub(response);
    await expect(askQuestion("질문")).rejects.toMatchObject({ kind: "network", status: 200 });
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("returns status probes and OpenAPI using the existing paths", async () => {
    const fetch = stub(Response.json({ status: "ok" }));
    await expect(getHealth()).resolves.toEqual({ status: "ok" });
    fetch.mockResolvedValueOnce(Response.json({ status: "ready" }));
    await expect(getReady()).resolves.toEqual({ status: "ready" });
    const openapi = { openapi: "3.1.0", paths: { "/api/v1/ask": {} } };
    fetch.mockResolvedValueOnce(Response.json(openapi));
    await expect(getOpenApi()).resolves.toEqual(openapi);
    expect(fetch.mock.calls.map(([url]) => url)).toEqual(["/health", "/ready", "/openapi.json"]);
  });
});
