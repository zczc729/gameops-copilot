import { useEffect, useRef, useState } from "react";
import { ApiFailure, askQuestion } from "./api/client";
import { Answer, AnalysisError, PendingAnalysis } from "./components/Answer";
import { Composer } from "./components/Composer";
import { Examples, Introduction } from "./components/Start";
import { Footer, Header, Sidebar } from "./components/WorkspaceLayout";
import type { AnalysisRecord } from "./components/WorkspaceLayout";
import { useServiceStatus } from "./useServiceStatus";

export default function App() {
  const status = useServiceStatus();
  const [sidebarOpen, setSidebarOpen] = useState(() => !window.matchMedia("(max-width: 760px)").matches);
  const [history, setHistory] = useState<AnalysisRecord[]>([]);
  const [selected, setSelected] = useState<AnalysisRecord | null>(null);
  const [draft, setDraft] = useState("");
  const [started, setStarted] = useState<number | null>(null);
  const [elapsed, setElapsed] = useState(0);
  const [error, setError] = useState<ApiFailure | null>(null);
  const requestInProgress = useRef(false);
  const questionInput = useRef<HTMLTextAreaElement>(null);
  const resultRegion = useRef<HTMLDivElement>(null);
  const pending = started !== null;

  useEffect(() => {
    if (started === null) return;
    const timer = setInterval(() => setElapsed(Math.floor((performance.now() - started) / 1000)), 250);
    return () => clearInterval(timer);
  }, [started]);

  useEffect(() => {
    if (!selected) return;
    resultRegion.current?.focus({ preventScroll: true });
    resultRegion.current?.scrollIntoView({ block: "start" });
  }, [selected]);

  function focusQuestion() {
    requestAnimationFrame(() => questionInput.current?.focus());
  }

  function newAnalysis() {
    setSelected(null);
    setDraft("");
    setError(null);
    focusQuestion();
  }

  function openRecord(record: AnalysisRecord) {
    setSelected(record);
    setDraft("");
    setError(null);
    if (window.matchMedia("(max-width: 760px)").matches) setSidebarOpen(false);
  }

  async function runAnalysis(question: string) {
    if (requestInProgress.current) return;
    requestInProgress.current = true;
    setSelected(null);
    setError(null);
    setElapsed(0);
    setStarted(performance.now());

    try {
      const response = await askQuestion(question);
      const record = { question, response };
      setHistory((records) => [record, ...records]);
      setSelected(record);
      setDraft("");
    } catch (cause) {
      setError(cause instanceof ApiFailure ? cause : new ApiFailure("contract"));
      focusQuestion();
    } finally {
      requestInProgress.current = false;
      setStarted(null);
    }
  }

  return (
    <>
      <a className="skip-link" href="#workspace">분석 화면으로 이동</a>
      <Header open={sidebarOpen} toggle={() => setSidebarOpen((open) => !open)} status={status} />
      <div className={sidebarOpen ? "workspace-shell sidebar-open" : "workspace-shell"}>
        <Sidebar open={sidebarOpen} history={history} selected={selected?.response.request_id}
          pending={pending} onNew={() => {
            if (window.matchMedia("(max-width: 760px)").matches) setSidebarOpen(false);
            newAnalysis();
          }} onOpen={openRecord} onClear={() => {
            setHistory([]);
            if (selected) newAnalysis();
            else focusQuestion();
          }} />
        <div className="workspace-content">
          <main id="workspace" className={selected ? "workspace result-workspace" : "workspace"} tabIndex={-1}>
            {selected
              ? <div className="result-focus" ref={resultRegion} tabIndex={-1} role="region" aria-label="분석 결과">
                <Answer key={selected.response.request_id} record={selected} />
              </div>
              : <Introduction />}
            {pending && <PendingAnalysis seconds={elapsed} />}
            {error && <AnalysisError error={error} />}
            <Composer value={draft} onChange={setDraft} onSubmit={(question) => void runAnalysis(question)}
              pending={pending} textareaRef={questionInput} />
            {!selected && !pending && !error && (
              <Examples choose={(question) => { setDraft(question); questionInput.current?.focus(); }} />
            )}
          </main>
          <Footer />
        </div>
      </div>
    </>
  );
}
