import { Activity, ArrowUpRight, Clock3, History, PanelLeft, Plus, Terminal, Trash2 } from "lucide-react";
import { OPENAPI_PATH } from "../api/client";
import type { AskResponse } from "../api/contract";
import type { useServiceStatus } from "../useServiceStatus";

export type AnalysisRecord = { question: string; response: AskResponse };

const connectionText = { checking: "연결 확인 중", online: "API 연결됨", offline: "서버 연결 실패" };
const readyText = { checking: "준비 확인 중", ready: "서비스 준비 완료", unready: "서비스 준비 실패", unknown: "준비 확인 불가" };

export function Header({
  open, toggle, status,
}: {
  open: boolean; toggle: () => void; status: ReturnType<typeof useServiceStatus>;
}) {
  return (
    <header className="topbar">
      <div className="brand-group">
        <button className="icon-button sidebar-toggle" id="sidebar-toggle" type="button" onClick={toggle}
          aria-label={open ? "사이드바 접기" : "사이드바 펼치기"} aria-expanded={open} aria-controls="analysis-sidebar">
          <PanelLeft size={19} aria-hidden />
        </button>
        <div className="brand">
          <span className="brand-icon"><Activity size={20} strokeWidth={2.4} aria-hidden /></span>
          <span>GameOps <span className="brand-accent">Copilot</span></span>
        </div>
      </div>
      <div className="service-status" role="status" aria-atomic="true">
        <span className="status-label" data-state={status.connection}><i aria-hidden />{connectionText[status.connection]}</span>
        <span className="status-label" data-state={status.readiness}><i aria-hidden />{readyText[status.readiness]}</span>
      </div>
    </header>
  );
}

export function Sidebar({
  open, history, selected, pending, onNew, onOpen, onClear,
}: {
  open: boolean;
  history: AnalysisRecord[];
  selected?: string;
  pending: boolean;
  onNew: () => void;
  onOpen: (record: AnalysisRecord) => void;
  onClear: () => void;
}) {
  return (
    <aside id="analysis-sidebar" className="sidebar" hidden={!open} aria-label="분석 탐색">
      <button className="new-button" type="button" onClick={onNew} disabled={pending}>
        <Plus size={18} aria-hidden /> 새 분석
      </button>
      <div className="history-header">
        <h2><History size={16} aria-hidden /> 분석 기록</h2>
        <button className="icon-button" type="button" onClick={onClear} aria-label="분석 기록 초기화"
          title="분석 기록 초기화" disabled={pending || history.length === 0}>
          <Trash2 size={16} aria-hidden />
        </button>
      </div>
      {history.length > 0 ? (
        <nav aria-label="이전 분석 결과">
          <ul className="history-list">
            {history.map((record) => (
              <li key={record.response.request_id}>
                <button type="button" onClick={() => onOpen(record)} disabled={pending}
                  aria-current={selected === record.response.request_id ? "true" : undefined} title={record.question}>
                  <Clock3 size={15} aria-hidden /><span>{record.question}</span>
                </button>
              </li>
            ))}
          </ul>
        </nav>
      ) : (
        <p className="history-empty">완료된 분석이 여기에 표시됩니다.</p>
      )}
      <p className="session-note">새로고침하면 분석 기록이 사라집니다.</p>
    </aside>
  );
}

export function Footer() {
  return (
    <footer className="footer">
      <span><Terminal size={15} aria-hidden /> GameOps Copilot</span>
      <a href={OPENAPI_PATH} target="_blank" rel="noopener noreferrer">
        API 명세 <ArrowUpRight size={14} aria-hidden />
      </a>
    </footer>
  );
}
