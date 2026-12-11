import { isAskResponse, isErrorResponse, isRecord, isRequestId } from "./contract";
import type { AskResponse } from "./contract";

type FailureKind = "network" | "http" | "api" | "invalid_json" | "contract";

export class ApiFailure extends Error {
  constructor(
    readonly kind: FailureKind,
    readonly status?: number,
    readonly requestId?: string,
    readonly code?: string,
  ) {
    super(code ?? kind);
    this.name = "ApiFailure";
  }
}

export const OPENAPI_PATH = "/openapi.json";

async function request<T>(
  path: string,
  validate: (value: unknown) => value is T,
  options: RequestInit = {},
): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      ...options,
      cache: "no-store",
      redirect: "error",
      headers: { Accept: "application/json", ...options.headers },
    });
  } catch {
    throw new ApiFailure("network");
  }

  const status = response.status;
  const id = response.headers.get("x-request-id");
  const requestId = isRequestId(id) ? id : undefined;
  let text: string;
  try {
    text = await response.text();
  } catch {
    throw new ApiFailure("network", status, requestId);
  }

  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    const contentType = response.headers.get("content-type") ?? "";
    const kind = response.ok || /\b(?:json|[^\s;]+\+json)\b/i.test(contentType) ? "invalid_json" : "http";
    throw new ApiFailure(kind, status, requestId);
  }

  if (!response.ok) {
    if (isErrorResponse(value)) {
      if (requestId && requestId !== value.request_id) throw new ApiFailure("contract", status, requestId);
      throw new ApiFailure("api", status, value.request_id, value.error_code);
    }
    if (isRecord(value) && ("error_code" in value || value.status === "failed")) {
      throw new ApiFailure("contract", status, requestId);
    }
    throw new ApiFailure("http", status, requestId);
  }

  if (!validate(value)) throw new ApiFailure("contract", status, requestId);
  if (requestId && isRecord(value) && "request_id" in value && requestId !== value.request_id) {
    throw new ApiFailure("contract", status, requestId);
  }
  return value;
}

type Health = { status: "ok" };
type Ready = { status: "ready" };
type OpenApi = { openapi: string; paths: Record<string, unknown> };

export const getHealth = (signal?: AbortSignal) => request(
  "/health", (value): value is Health => isRecord(value) && value.status === "ok", { signal },
);
export const getReady = (signal?: AbortSignal) => request(
  "/ready", (value): value is Ready => isRecord(value) && value.status === "ready", { signal },
);
export const getOpenApi = (signal?: AbortSignal) => request(
  OPENAPI_PATH, (value): value is OpenApi => isRecord(value) && typeof value.openapi === "string"
    && isRecord(value.paths), { signal },
);

export function askQuestion(question: string): Promise<AskResponse> {
  return request("/api/v1/ask", isAskResponse, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question }),
  });
}

const errorMessages: Record<string, string> = {
  BAD_REQUEST: "요청을 처리할 수 없습니다. 질문을 확인한 후 다시 보내 주세요.",
  VALIDATION_ERROR: "질문 형식이 올바르지 않습니다. 1~1,000자로 입력해 주세요.",
  AGENT_BUSY: "다른 분석이 아직 실행 중입니다. 완료될 때까지 기다린 후 다시 요청해 주세요.",
  SERVICE_NOT_READY: "분석 서비스가 아직 준비되지 않았습니다. 상단 준비 상태를 확인해 주세요.",
  INTERNAL_ERROR: "서버에서 분석을 처리하는 중 오류가 발생했습니다.",
  HTTP_ERROR: "서버가 요청을 처리하지 못했습니다.",
};

export function describeFailure(error: ApiFailure): string {
  if (error.kind === "api" && error.code && Object.hasOwn(errorMessages, error.code)) {
    return errorMessages[error.code];
  }
  switch (error.kind) {
    case "network":
      return "서버 응답을 받지 못했습니다. 서버에서 이전 분석이 계속 실행 중일 수 있으니 연결 상태를 확인하고 잠시 기다려 주세요.";
    case "invalid_json":
      return "서버 응답을 JSON으로 읽을 수 없습니다.";
    case "contract":
      return "서버 응답이 분석 API 형식과 일치하지 않습니다.";
    case "http":
      if (error.status !== undefined && error.status >= 500) {
        return "분석 응답을 확인하지 못했습니다. 서버에서 이전 분석이 계속 실행 중일 수 있습니다.";
      }
      return "서버가 요청을 처리하지 못했습니다.";
    default:
      return "서버가 요청을 처리하지 못했습니다.";
  }
}
