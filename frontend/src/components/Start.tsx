import { ArrowUpRight, BookOpen, Database, Layers3, Swords, Users, Wallet, ShieldAlert, ScrollText } from "lucide-react";
import { examples } from "../examples";

const exampleIcons = [Wallet, Users, Swords, ShieldAlert, BookOpen, ScrollText];
export const routeNames = { sql: "SQL", rag: "RAG", both: "SQL + RAG" };

export function Introduction() {
  return (
    <div className="intro">
      <h1>운영 데이터를 질문하세요</h1>
      <p>게임 운영 데이터와 운영 문서를 바탕으로 수치와 출처를 함께 확인할 수 있습니다.</p>
      <ul className="methods" aria-label="지원하는 분석 경로">
        <li><Database size={15} aria-hidden /><strong>SQL</strong> 운영 지표</li>
        <li><BookOpen size={15} aria-hidden /><strong>RAG</strong> 운영 문서</li>
        <li><Layers3 size={15} aria-hidden /><strong>SQL + RAG</strong> 지표와 문서</li>
      </ul>
    </div>
  );
}

export function Examples({ choose }: { choose: (question: string) => void }) {
  return (
    <section className="examples" aria-labelledby="examples-title">
      <div className="section-heading">
        <h2 id="examples-title">대표 운영 질문</h2>
        <p>선택하면 입력창에 채워집니다.</p>
      </div>
      <ul className="example-grid">
        {examples.map((example, index) => {
          const Icon = exampleIcons[index];
          return (
            <li key={example.id}>
              <button type="button" onClick={() => choose(example.question)}>
                <span className="example-icon"><Icon size={18} aria-hidden /></span>
                <span className="example-text">
                  <span className="example-category">{example.category}</span>
                  <span className="example-title">{example.title}</span>
                </span>
                <ArrowUpRight className="example-arrow" size={16} aria-hidden />
              </button>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
