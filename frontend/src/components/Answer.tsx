import { lazy, Suspense, useState } from "react";
import { AlertCircle, Check, Clipboard, FileText, LoaderCircle } from "lucide-react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import type { ApiFailure } from "../api/client";
import { describeFailure } from "../api/client";
import type { AnalysisRecord } from "./WorkspaceLayout";
import { routeNames } from "./Start";
const VisualizationPanel = lazy(() => import("./Visualization").then(
  (module) => ({ default: module.VisualizationPanel }),
));

function CopyButton({ value, label }: { value: string; label: string }) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setState("copied");
    } catch {
      setState("failed");
    }
  }
  return (
    <span className="copy-action">
      <button className="secondary-button" type="button" onClick={() => void copy()}>
        {state === "copied" ? <Check size={15} aria-hidden /> : <Clipboard size={15} aria-hidden />}
        {label}
      </button>
      <span className="copy-feedback" role="status">
        {state === "copied" ? "복사됨" : state === "failed" ? "복사 실패" : ""}
      </span>
    </span>
  );
}

export function AnswerMarkdown({ answer }: { answer: string }) {
  return (
    <div className="markdown">
      <ReactMarkdown
        skipHtml
        remarkPlugins={[remarkGfm]}
        urlTransform={(url, attribute) => {
          if (attribute !== "href") return undefined;
          if (url.startsWith("#")) return url;
          return /^https?:\/\/[^\s]/iu.test(url) ? url : undefined;
        }}
        components={{
          a: ({ href, children }) => href
            ? <a href={href} target={href.startsWith("#") ? undefined : "_blank"} rel="noopener noreferrer">{children}</a>
            : <span>{children}</span>,
          img: ({ alt }) => <span className="image-alt">[이미지{alt ? ` · ${alt}` : ""}]</span>,
          table: ({ children }) => (
            <div className="table-scroll" tabIndex={0} role="region" aria-label="답변 표">
              <table>{children}</table>
            </div>
          ),
        }}
      >
        {answer}
      </ReactMarkdown>
    </div>
  );
}

export function Answer({ record }: { record: AnalysisRecord }) {
  const { response, question } = record;
  return (
    <article className="result">
      <div className="result-heading">
        <p className="overline">분석 질문</p>
        <h1>{question}</h1>
      </div>
      <dl className="result-meta">
        <div><dt>상태</dt><dd className="completed"><Check aria-hidden size={15} /> 분석 완료</dd></div>
        <div><dt>Router 경로</dt><dd className="route-tag">{routeNames[response.route]}</dd></div>
        <div><dt>Graph 실행 시간</dt><dd>{response.elapsed_ms.toLocaleString("ko-KR")} ms</dd></div>
        <div className="request-meta">
          <dt>Request ID</dt>
          <dd>
            <code>{response.request_id}</code>
            <CopyButton value={response.request_id} label="요청 ID 복사" />
          </dd>
        </div>
      </dl>
      {response.visualization && (
        <Suspense fallback={<p role="status">시각화 불러오는 중</p>}>
          <VisualizationPanel visualization={response.visualization} />
        </Suspense>
      )}
      <section className="answer-panel" aria-labelledby="answer-title">
        <div className="panel-heading">
          <h2 id="answer-title"><FileText size={19} aria-hidden /> 분석 답변</h2>
          <CopyButton value={response.answer} label="답변 복사" />
        </div>
        <AnswerMarkdown answer={response.answer} />
      </section>
    </article>
  );
}

export function PendingAnalysis({ seconds }: { seconds: number }) {
  return (
    <section className="notice pending-notice" aria-labelledby="pending-title">
      <span className="notice-icon"><LoaderCircle className="spinner" size={21} aria-hidden /></span>
      <div role="status">
        <h2 id="pending-title">분석 실행 중</h2>
        <p>서버에서 분석 응답을 기다리고 있습니다.</p>
      </div>
      <span className="elapsed" role="timer" aria-label="경과 시간">{seconds}초 경과</span>
    </section>
  );
}

export function AnalysisError({ error }: { error: ApiFailure }) {
  return (
    <section className="notice error-notice" aria-labelledby="error-title">
      <span className="notice-icon"><AlertCircle size={21} aria-hidden /></span>
      <div className="error-content">
        <div role="alert">
          <h2 id="error-title">분석 요청 실패</h2>
          <p>{describeFailure(error)}</p>
          {error.status !== undefined && <p className="error-code">HTTP {error.status}{error.code && ` · ${error.code}`}</p>}
        </div>
        {error.requestId && (
          <div className="error-id">
            <span>Request ID <code>{error.requestId}</code></span>
            <CopyButton value={error.requestId} label="요청 ID 복사" />
          </div>
        )}
      </div>
    </section>
  );
}
