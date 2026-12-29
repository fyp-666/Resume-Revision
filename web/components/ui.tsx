"use client";

import { Fragment, type ReactNode } from "react";
import type { Attempt, BulletRewrite, Redactions } from "./api";
import { REDACTION_TEXT, VIOLATION_TEXT } from "./api";

/** Text with [ADD: …] gaps drawn as highlighter marks. */
export function Marked({ text }: { text: string }) {
  return <>{text.split(/(\[ADD:[^\]]*\])/i).map((part, i) =>
    /^\[ADD:/i.test(part) ? <mark key={i} className="gap" title="需要你自己补上的内容">{part}</mark> : <Fragment key={i}>{part}</Fragment>)}</>;
}

type Piece = { text: string; changed: boolean };

/** Word-level diff (longest common subsequence). Bullets are short, so the quadratic table is fine. */
export function diffWords(a: string, b: string): { before: Piece[]; after: Piece[] } {
  const split = (s: string) => s.match(/\[ADD:[^\]]*\]|\S+/gi) ?? [];
  const x = split(a), y = split(b);
  const key = (w: string) => w.toLowerCase().replace(/[.,;:]+$/, "");
  const t = Array.from({ length: x.length + 1 }, () => new Array<number>(y.length + 1).fill(0));
  for (let i = x.length - 1; i >= 0; i--)
    for (let j = y.length - 1; j >= 0; j--)
      t[i][j] = key(x[i]) === key(y[j]) ? t[i + 1][j + 1] + 1 : Math.max(t[i + 1][j], t[i][j + 1]);
  const before: Piece[] = [], after: Piece[] = [];
  const push = (to: Piece[], w: string, changed: boolean) => {
    const last = to[to.length - 1];
    if (last && last.changed === changed) last.text += ` ${w}`;
    else to.push({ text: w, changed });
  };
  let i = 0, j = 0;
  while (i < x.length || j < y.length) {
    if (i < x.length && j < y.length && key(x[i]) === key(y[j])) { push(before, x[i++], false); push(after, y[j++], false); }
    else if (j >= y.length || (i < x.length && t[i + 1][j] >= t[i][j + 1])) push(before, x[i++], true);
    else push(after, y[j++], true);
  }
  return { before, after };
}

export function DiffPair({ before, after }: { before: string; after: string }) {
  const d = diffWords(before, after);
  const draw = (pieces: Piece[], Tag: "del" | "ins") => pieces.map((p, i) => (
    <Fragment key={i}>{i > 0 && " "}{p.changed ? <Tag><Marked text={p.text} /></Tag> : <Marked text={p.text} />}</Fragment>
  ));
  return (
    <div className="pair" lang="en">
      <div><span className="cap" lang="zh-CN">原句</span><p>{draw(d.before, "del")}</p></div>
      <div><span className="cap" lang="zh-CN">改写</span><p>{draw(d.after, "ins")}</p></div>
    </div>
  );
}

/** One attempt walking through the two checks; the track stops where the rewrite was blocked. */
export function AttemptTrack({ attempt, onlyA }: { attempt: Attempt; onlyA?: boolean }) {
  const a = attempt.layer_a_passed ? "pass" : "stop";
  const b = !attempt.layer_a_passed ? "none" : attempt.layer_b_passed === null ? "none" : attempt.layer_b_passed ? "pass" : "stop";
  const word = { pass: "通过", stop: "拦下", none: "没走到" };
  return (
    <li className="attempt">
      <div className="attempt-head">
        <strong>{onlyA ? "你的改写" : attempt.n === 1 ? "第一次改写" : "重试"}</strong>
        <span className={`check ${a}`}>A 查数字和工具：{word[a]}</span>
        <span className={`check ${b}`}>B 查夸大：{onlyA ? "这里不跑" : word[b]}</span>
      </div>
      <p lang="en">{attempt.rewritten === null ? "（模型没有返回这一条）" : <Marked text={attempt.rewritten} />}</p>
      {attempt.violations.length > 0 && (
        <ul className="why">
          {attempt.violations.map((v, i) => (
            <li key={i}><b>{VIOLATION_TEXT[v.scope_type ?? ""] ?? VIOLATION_TEXT[v.kind] ?? v.kind}</b>
              {v.span && <code lang="en">{v.span}</code>}<span lang="en">{v.detail}</span></li>
          ))}
        </ul>
      )}
    </li>
  );
}

export function Attempts({ bullet, onlyA }: { bullet: Pick<BulletRewrite, "attempts">; onlyA?: boolean }) {
  return <ol className="attempts">{bullet.attempts.map((a) => <AttemptTrack key={a.n} attempt={a} onlyA={onlyA} />)}</ol>;
}

export function RedactionList({ counts }: { counts: Redactions }) {
  const shown = (Object.keys(REDACTION_TEXT) as (keyof Redactions)[]).filter((k) => counts[k] > 0);
  if (!shown.length) return <p className="quiet">没有找到个人信息。</p>;
  return <ul className="redactions">{shown.map((k) => <li key={k}><span>{REDACTION_TEXT[k]}</span><b>{counts[k]}</b></li>)}</ul>;
}

export const Problem = ({ children }: { children: ReactNode }) => <p className="problem" role="alert">{children}</p>;

export const Verdict = ({ ok }: { ok: boolean | undefined }) =>
  ok === undefined ? <span className="verdict idle">未运行</span>
    : ok ? <span className="verdict yes">符合预期</span> : <span className="verdict no">不符合预期</span>;
