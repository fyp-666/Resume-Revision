import type { ReactNode } from "react";

export function TestIntro({ title, children, command, count }: { title: string; children: ReactNode; command: string; count: string }) {
  return (
    <header className="test-intro">
      <div><h1>{title}</h1>{children}</div>
      <div className="cmd"><span>自动测试（{count}）</span><code>{command}</code></div>
    </header>
  );
}

export function TestSection({ title, how, children }: { title: string; how: ReactNode; children: ReactNode }) {
  return <section className="test"><div className="how"><h2>{title}</h2><div>{how}</div></div><div className="bench">{children}</div></section>;
}
