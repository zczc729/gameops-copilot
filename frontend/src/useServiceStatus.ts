import { useEffect, useState } from "react";
import { ApiFailure, getHealth, getReady } from "./api/client";

type Connection = "checking" | "online" | "offline";
type Readiness = "checking" | "ready" | "unready" | "unknown";

export function useServiceStatus() {
  const [status, setStatus] = useState<{ connection: Connection; readiness: Readiness }>({
    connection: "checking",
    readiness: "checking",
  });

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;

    async function poll() {
      const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(8000)]);
      const [health, ready] = await Promise.allSettled([getHealth(signal), getReady(signal)]);
      if (controller.signal.aborted) return;
      const knownReadyError = ready.status === "rejected" && ready.reason instanceof ApiFailure
        && ready.reason.kind === "api";
      const reachable = health.status === "fulfilled" || ready.status === "fulfilled" || knownReadyError;
      setStatus({
        connection: reachable ? "online" : "offline",
        readiness: ready.status === "fulfilled" ? "ready" : knownReadyError || reachable ? "unready" : "unknown",
      });
      timer = setTimeout(poll, 30_000);
    }

    void poll();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, []);

  return status;
}
