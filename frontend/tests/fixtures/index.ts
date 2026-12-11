import { isAskResponse } from "../../src/api/contract";
import data from "./analyses.json" with { type: "json" };

export function fixture(key: keyof typeof data) {
  const { question, questionId, response } = data[key];
  if (!isAskResponse(response)) throw new Error(`Invalid analysis fixture: ${key}`);
  return { question, questionId, response };
}

export const busyResponse = {
  request_id: "b2953e31-3da4-45a5-9868-0703af6ca23a",
  status: "failed",
  error_code: "AGENT_BUSY",
  message: "Agent is already running.",
};
