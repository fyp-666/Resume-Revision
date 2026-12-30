"use client";

import { useState } from "react";
import { post, STATUS_TEXT, type Action, type BulletRewrite, type Facts, type GradedBullet } from "./api";
import { Attempts, DiffPair, Marked, Problem } from "./ui";

export type Decision = { action: Action; text: string };
const DONE: Record<Action, string> = { accept: "已采用改写", edit: "已采用你改的版本", reject: "已保留原句" };

export function BulletCard({ rewrite, graded, facts, resumeId, promptVersion, decision, onDecide }: {
  rewrite: BulletRewrite; graded: GradedBullet; facts: Facts; resumeId: string; promptVersion: string;
  decision?: Decision; onDecide: (d: Decision) => void;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const kept = rewrite.final === rewrite.original;
  const blocked = rewrite.attempts.filter((a) => !a.adopted).length;

  async function send(action: Action, edited?: string) {
    setBusy(true); setError("");
    const last = rewrite.attempts.at(-1); // the adopted attempt, or the last blocked one
    try {
      await post("/feedback", {
        resume_id: resumeId, bullet_id: rewrite.bullet_id, original_bullet: rewrite.original,
        rewritten_bullet: rewrite.final, user_action: action, grader_scores: graded.scores,
        verified_fact_list: facts, grader_models_used: graded.votes.map((v) => v.model),
        rewriter_model_used: last?.rewriter_used, judge_model_used: last?.judge_used ?? null,
        prompt_version: promptVersion, rewrite_status: rewrite.status, ...(action === "edit" ? { edited_bullet: edited } : {}),
      });
      onDecide({ action, text: action === "accept" ? rewrite.final : action === "edit" ? edited! : rewrite.original });
      setDraft(null);
    } catch (e) { setError((e as Error).message); }
    setBusy(false);
  }

  return (
    <article className={`bullet ${rewrite.status}`}>
      <header>
        <span className="bid">{rewrite.bullet_id}</span>
        <span className={`state ${rewrite.status}`}>{STATUS_TEXT[rewrite.status]}</span>
        <span className="quiet">评分 {graded.scores.join(" / ")}，满分 5</span>
      </header>
      {kept ? <p className="solo" lang="en">{rewrite.original}</p> : <DiffPair before={rewrite.original} after={rewrite.final} />}
      {rewrite.placeholders.length > 0 && <p className="note">黄色部分需要你补上真实信息。点“改一下”填好再用。</p>}
      {rewrite.status === "fallback_original" && <p className="note">两次改写都没通过检查，所以保留你的原句。</p>}
      {blocked > 0 && (
        <details><summary>查看没有采用的 {blocked} 次改写</summary><Attempts bullet={rewrite} /></details>
      )}
      {draft !== null ? (
        <form className="edit" onSubmit={(e) => { e.preventDefault(); void send("edit", draft.trim()); }}>
          <label htmlFor={`edit-${rewrite.bullet_id}`}>你的版本</label>
          <textarea id={`edit-${rewrite.bullet_id}`} lang="en" rows={3} maxLength={2000} value={draft} autoFocus onChange={(e) => setDraft(e.target.value)} />
          <div className="row">
            <button className="primary" disabled={busy || !draft.trim()}>采用我的版本</button>
            <button type="button" onClick={() => setDraft(null)}>取消</button>
          </div>
        </form>
      ) : decision ? (
        <div className="row decided"><b>{DONE[decision.action]}</b>
          {decision.action === "edit" && <span lang="en"><Marked text={decision.text} /></span>}
          <button onClick={() => setDraft(decision.text)}>再改</button></div>
      ) : rewrite.status !== "not_finished" && (
        <div className="row">
          {!kept && <button className="primary" disabled={busy} onClick={() => void send("accept")}>采用</button>}
          <button disabled={busy} onClick={() => setDraft(rewrite.final)}>改一下</button>
          {!kept && <button disabled={busy} onClick={() => void send("reject")}>保留原句</button>}
        </div>
      )}
      {error && <Problem>{error}</Problem>}
    </article>
  );
}
