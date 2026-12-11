import { useRef } from "react";
import type { RefObject } from "react";
import { ArrowUp, CornerDownLeft, LoaderCircle } from "lucide-react";
import { MAX_QUESTION_LENGTH, questionPayload } from "../question";

type Props = {
  value: string;
  onChange: (value: string) => void;
  onSubmit: (question: string) => void;
  pending: boolean;
  textareaRef: RefObject<HTMLTextAreaElement | null>;
};

export function Composer({ value, onChange, onSubmit, pending, textareaRef }: Props) {
  const composing = useRef(false);
  const { question, length } = questionPayload(value);
  const tooLong = length > MAX_QUESTION_LENGTH;
  const disabled = tooLong || length === 0 || pending;

  function submit() {
    if (!disabled && !composing.current) onSubmit(question);
  }

  return (
    <form className="composer-form" onSubmit={(event) => { event.preventDefault(); submit(); }}>
      <label className="composer-label" htmlFor="question">분석 질문</label>
      <div className="composer">
        <textarea
          id="question"
          ref={textareaRef}
          value={value}
          onChange={(event) => onChange(event.target.value)}
          onCompositionStart={() => { composing.current = true; }}
          onCompositionEnd={() => { composing.current = false; }}
          onKeyDown={(event) => {
            if (event.key !== "Enter" || event.shiftKey || composing.current
              || event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
            event.preventDefault();
            if (!event.repeat) submit();
          }}
          rows={3}
          disabled={pending}
          placeholder="게임 운영 데이터나 운영 문서에 대해 질문해 보세요."
          aria-describedby={tooLong ? "question-count question-limit" : "question-count"}
          aria-invalid={tooLong || undefined}
        />
        <div className="composer-actions">
          <span className="keyboard-hint"><CornerDownLeft size={14} aria-hidden /> Enter 전송 <span>·</span> Shift + Enter 줄바꿈</span>
          <span className={tooLong ? "question-count over-limit" : "question-count"} id="question-count">
            {length.toLocaleString("ko-KR")} / 1,000
          </span>
          <button type="submit" className="primary-button" disabled={disabled}>
            {pending ? <LoaderCircle className="spinner" size={15} aria-hidden /> : <ArrowUp size={16} aria-hidden />}
            {pending ? "분석 중" : "분석 실행"}
          </button>
        </div>
      </div>
      {tooLong && <p className="input-error" id="question-limit" role="status">질문은 1,000자까지 입력할 수 있습니다.</p>}
    </form>
  );
}
