"use client";

import { useCallback, useEffect, useState } from "react";
import { call, HOSTED, post, request, STATUS_TEXT, type FailoverResult, type FeedbackRow, type LiveResult, type MaskingResult } from "@/components/api";
import { useSession } from "@/components/session";
import { TestIntro, TestSection } from "@/components/test-page";
import { Problem, RedactionList, Verdict } from "@/components/ui";

const OUTAGES = [
  ["healthy", "一切正常", "主模型直接回答"],
  ["bad_key", "主 key 失效（401）", "换备用 key，模型不变"],
  ["quota", "主模型额度用完（429）", "不换 key，直接换备用模型"],
  ["overloaded", "主模型过载（503）", "原地重试一次，再换备用模型"],
  ["gemini_down", "Gemini 全部不可用（429）", "两个模型都试过，再换 OpenAI"],
  ["all_down", "连 OpenAI 也不可用", "明确报错，不假装成功"],
  ["no_fallback", "关闭容灾（429）", "第一次失败就停"],
] as const;
const MODELS = [["primary-model", "主模型"], ["backup-model", "备用模型"]] as const;
const KEYS = [["primary", "主 key"], ["backup", "备用 key"]] as const;
const ROLE: Record<string, string> = { grader_a: "评分 A", grader_b: "评分 B", rewriter: "改写", judge: "查夸大", vision: "看版式" };
const ACTION = { accept: "采用", edit: "修改", reject: "保留原句" };

const upload = (bytes: string) => {
  const f = new FormData();
  f.append("file", new Blob([bytes], { type: "application/pdf" }), "x.pdf");
  return { method: "POST", body: f };
};
const json = (body: unknown) => ({ method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const EVENT = { resume_id: "resume_000000000000", bullet_id: "b1", original_bullet: "a", rewritten_bullet: "b", grader_scores: [1], verified_fact_list: {},
  grader_models_used: ["x"], rewriter_model_used: "x", judge_model_used: "x", prompt_version: "00000000", rewrite_status: "accepted" };
// None of these reaches a model or writes a row, so they are safe in real mode too.
const API_CHECKS: [string, string, RequestInit | undefined, number][] = [
  ["服务在线", "/health", undefined, 200],
  ["传的不是 PDF", "/analyze", upload("hello"), 415],
  ["PDF 已损坏", "/analyze", upload("%PDF-1.7 broken"), 422],
  ["改写请求缺评分数据", "/rewrite", json({}), 422],
  ["选了修改却没有内容", "/feedback", json({ ...EVENT, user_action: "edit" }), 422],
  ["反馈里多带了邮箱字段", "/feedback", json({ ...EVENT, user_action: "accept", email: "a@example.com" }), 422],
];
const SAMPLES = [["sidebar_photo", "侧栏、照片、二维码"], ["two_column", "双栏"], ["sample_resume", "单栏"], ["image_only", "纯图片"]] as const;

function Failover() {
  const { status } = useSession();
  const [results, setResults] = useState<Record<string, FailoverResult>>({});
  const [open, setOpen] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  async function run(ids: readonly string[]) {
    setError("");
    try {
      for (const id of ids) {
        setBusy(id); setOpen(id);
        const r = await post<FailoverResult>(`/demo/phase4/failover/${id}`);
        setResults((all) => ({ ...all, [id]: r }));
      }
    } catch (e) { setError((e as Error).message); }
    setBusy("");
  }
  const shown = results[open];
  return (
    <TestSection title="模型出故障时怎么换（模拟）" how={<><p>故障是模拟的，换 key、换模型用的是正式代码。格子里的数字是尝试顺序。</p>
      <p>三层备用：第 1 层换 key，第 2 层换模型，第 3 层换到 OpenAI。只有主 key 失效才换 key；额度用完或过载时直接换模型。</p>
      <button className="primary" disabled={!!busy} onClick={() => void run(OUTAGES.map((o) => o[0]))}>{busy ? "正在运行…" : "全部运行"}</button></>}>
      {error && <Problem>{error}</Problem>}
      <ul className="cases">{OUTAGES.map(([id, name, expect]) => (
        <li key={id} className={open === id ? "open" : ""}><div><b>{name}</b></div><div className="expect">预期：{expect}</div>
          <Verdict ok={results[id]?.ok} />
          <button disabled={!!busy} onClick={() => results[id] ? setOpen(id) : void run([id])}>{busy === id ? "运行中" : results[id] ? "看过程" : "运行"}</button></li>
      ))}</ul>
      {shown && <div className="replay" aria-live="polite">
        <h3>{OUTAGES.find((o) => o[0] === open)?.[1]}<span className="sim">模拟故障</span></h3>
        <table className="switchboard"><thead><tr><td />{KEYS.map(([k, name]) => <th key={k} scope="col">{name}</th>)}</tr></thead>
          <tbody>{MODELS.map(([m, name]) => <tr key={m}><th scope="row">{name}</th>{KEYS.map(([k]) => {
            const tries = shown.attempts.map((a, i) => ({ ...a, i: i + 1 })).filter((a) => a.model === m && a.key_slot === k);
            return <td key={k} className={!tries.length ? "" : tries.at(-1)!.ok ? "live" : "dead"}>
              {tries.length ? tries.map((t) => <span key={t.i}><b>{t.i}</b>{t.ok ? "回答了" : `报错 ${t.code}`}</span>) : <span>没用到</span>}</td>;
          })}</tr>)}<tr><th scope="row">OpenAI</th>{(() => {
            const i = shown.attempts.findIndex((a) => a.key_slot === "openai"), a = shown.attempts[i];
            return <td colSpan={2} className={!a ? "" : a.ok ? "live" : "dead"}><span>{a ? <><b>{i + 1}</b>{a.ok ? "回答了" : `报错 ${a.code}`}</> : "没用到"}</span></td>;
          })()}</tr></tbody></table>
        <p className="outcome">{shown.answered_by
          ? <>最后由{shown.answered_by.key_slot === "openai" ? " OpenAI " : `${shown.answered_by.model_used === "primary-model" ? "主模型" : "备用模型"}用${KEY_NAME[shown.answered_by.key_slot]}`}回答，<code>fallback_triggered={String(shown.answered_by.fallback_triggered)}</code></>
          : <>没有模型回答，错误信息：<code>{shown.error}</code></>}</p>
      </div>}
      {status && <details><summary>这台后端现在的备用顺序</summary>
        <ul className="plain chain">{status.chains.map((c) => <li key={c.role}><b>{ROLE[c.role] ?? c.role}</b><code>{c.models.join(" → ")}</code></li>)}</ul>
        <p className="quiet">{status.has_backup_key ? "已设置备用 key。" : "没有设置备用 key，所以实际运行时会跳过第 1 层。"}</p></details>}
    </TestSection>
  );
}

const KEY_NAME: Record<string, string> = { primary: "主 key", backup: "备用 key", openai: "OpenAI key" };
const LIVE = [
  ["healthy", "1. 一切正常", "预期：主 key 直接回答"],
  ["bad_key", "2. 弄坏主 key", "预期：换到备用 key（第 1 层）"],
  ["gemini_down", "3. 弄坏两个 Gemini key", "预期：换到 OpenAI（第 3 层）"],
] as const;

function Live() {
  const { status, allowed } = useSession();
  const [results, setResults] = useState<Record<string, LiveResult>>({});
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  async function run(id: string) {
    setBusy(id); setError("");
    try {
      const r = await post<LiveResult>("/demo/phase4/live", { scenario: id });
      setResults((all) => ({ ...all, [id]: r }));
    } catch (e) { setError((e as Error).message); }
    setBusy("");
  }
  const gemini = !!status?.has_api_key && status.has_backup_key;
  return (
    <TestSection title="用真实 key 切换" how={<><p>这里会真的请求 Gemini 和 OpenAI，每次用一点额度，模拟模式下也一样。</p>
      <p>“弄坏”只是在这次请求里换成一个无效的 key，{HOSTED ? "服务器的设置" : <><code>.env</code> </>}不会改，key 的内容也不会显示。</p>
      <p>第 2 层（换 Gemini 备用模型）要遇到过载或额度用完才会触发，没法用弄坏 key 演示，看上面的模拟案例。</p></>}>
      <div className="row">{LIVE.map(([id, label]) => <button key={id} disabled={!!busy || !allowed || !gemini || (id === "gemini_down" && !status?.has_openai_key)} onClick={() => void run(id)}>{label}</button>)}
        {busy && <span className="quiet">正在请求模型…</span>}</div>
      {status && !gemini && <p className="info">{HOSTED ? "服务器上没有同时设置 Gemini 的主 key 和备用 key，所以这里用不了。" : "需要在 .env 里同时填好 Gemini 的主 key 和备用 key，再重启后端。"}</p>}
      {status && !status.has_openai_key && <p className="info">没有设置 OPENAI_API_KEY，所以没有第 3 层。</p>}
      {error && <Problem>{error}</Problem>}
      {LIVE.filter(([id]) => results[id]).map(([id, label, expect]) => { const r = results[id]; return <div key={id} className="replay" aria-live="polite">
        <h3>{label.slice(3)}<span className="sim live">真实请求</span></h3><p className="quiet">{expect}</p>
        <table><thead><tr><th>顺序</th><th>用的 key</th><th>模型</th><th>回应</th><th>用时</th></tr></thead>
          <tbody>{r.attempts.map((a, i) => <tr key={i}><td className="num">{i + 1}</td><td>{KEY_NAME[a.key_slot]}</td><td><code>{a.model}</code></td>
            <td className={a.ok ? "good" : "bad"}>{a.ok ? "回答了" : <>报错 {a.code} <span lang="en">{a.error}</span></>}</td><td className="num">{a.duration_s} 秒</td></tr>)}</tbody></table>
        {r.rewritten && <p>改写结果：<span lang="en">{r.original} → <b>{r.rewritten}</b></span></p>}
        <p className="outcome"><Verdict ok={r.ok} /> {r.answered_by
          ? <>最后由 {KEY_NAME[r.answered_by.key_slot]} 回答，<code>fallback_triggered={String(r.answered_by.fallback_triggered)}</code></>
          : "没有模型回答，可以稍后重试。"}</p>
      </div>; })}
    </TestSection>
  );
}

function ApiChecks() {
  const { allowed } = useSession();
  const [got, setGot] = useState<Record<string, number>>({});
  const [busy, setBusy] = useState(false);
  async function run() {
    setBusy(true); setGot({});
    for (const [name, path, init] of API_CHECKS) {
      const code = await request(path, init).then((r) => r.status, () => 0);
      setGot((g) => ({ ...g, [name]: code }));
    }
    setBusy(false);
  }
  return (
    <TestSection title="接口会不会乱收数据" how={<><p>浏览器直接请求正在运行的后端，对比返回的状态码。坏请求应该被拒绝，而且不会用到模型，也不会写入反馈。</p>
      <button className="primary" disabled={busy || !allowed} onClick={() => void run()}>{busy ? "正在检查…" : "检查接口"}</button></>}>
      <table className="checks"><thead><tr><th>情况</th><th>接口</th><th>预期</th><th>实际</th><th>结果</th></tr></thead>
        <tbody>{API_CHECKS.map(([name, path, , want]) => <tr key={name}><td>{name}</td><td><code>{path}</code></td><td className="num">{want}</td>
          <td className="num">{got[name] === undefined ? "" : got[name] || "连不上"}</td><td><Verdict ok={got[name] === undefined ? undefined : got[name] === want} /></td></tr>)}</tbody></table>
    </TestSection>
  );
}

function Masking() {
  const [name, setName] = useState("");
  const [result, setResult] = useState<MaskingResult | null>(null);
  const [error, setError] = useState("");
  async function run(id: string) {
    setName(id); setError(""); setResult(null);
    try { setResult(await call<MaskingResult>(`/demo/phase4/masking/${id}`)); } catch (e) { setError((e as Error).message); }
  }
  return (
    <TestSection title="图片里的个人信息遮住了吗" how={<p>用虚构简历跑正式的打码代码，并排看遮住前后。这一步不会把图片发出去。纯图片的简历找不到文字位置，所以应该拒绝发送。</p>}>
      <div className="row presets">{SAMPLES.map(([id, label]) => <button key={id} aria-pressed={name === id} onClick={() => void run(id)}>{label}</button>)}</div>
      {error && <Problem>{error}</Problem>}
      {result && <div className="replay masking" aria-live="polite">
        <figure><img src={result.before} alt="打码前的虚构简历" /><figcaption>打码前</figcaption></figure>
        {result.after ? <figure><img src={result.after} alt="打码后的简历" /><figcaption>打码后</figcaption></figure>
          : <div className="refused"><b>拒绝发送图片</b><span lang="en">{result.note}</span></div>}
        <div><h3>文字里打码的数量</h3><RedactionList counts={result.redactions} /></div>
      </div>}
    </TestSection>
  );
}

function Feedback() {
  const { status, work, allowed } = useSession();
  const [rows, setRows] = useState<FeedbackRow[] | null>(null);
  const [error, setError] = useState("");
  const load = useCallback(async () => {
    setError("");
    try { setRows(await call<FeedbackRow[]>("/feedback?limit=8")); } catch (e) { setError((e as Error).message); }
  }, []);
  useEffect(() => { if (allowed) void load(); }, [load, allowed]);
  return (
    <TestSection title="反馈有没有存下来" how={<><p>先到“改简历”里点采用、改一下或保留原句，再回来看最新一行。{HOSTED ? "记录只是暂存在服务器上，服务器休眠、重启或更新后会清空。" : <>记录存在本机的 <code>outputs/feedback.jsonl</code>。</>}</p>
      <p>每行也记下实际用的模型、prompt 版本和是否重试过，以后才分得清效果为什么变了。prompt 改一个字，版本号就会变。</p>
      <p>想看打码，可以在“改一下”里写一个假邮箱，存下来应该是 <code>[EMAIL]</code>。</p><button className="primary" disabled={!allowed} onClick={() => void load()}>刷新</button></>}>
      {error && <Problem>{error}</Problem>}
      {rows && (rows.length ? <table className="checks"><thead><tr><th>时间</th><th>选择</th><th>最终文字</th><th>评分</th><th>改写模型</th><th>检查结果</th><th>Prompt 版本</th><th>来源</th></tr></thead>
        <tbody>{rows.map((r, i) => <tr key={i}><td className="num">{new Date(r.received_at).toLocaleString("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" })}</td>
          <td>{ACTION[r.user_action]}</td><td lang="en">{r.edited_bullet ?? (r.user_action === "reject" ? r.original_bullet : r.rewritten_bullet)}</td>
          <td className="num">{r.grader_scores.join(" / ")}</td>
          <td><code>{r.rewriter_model_used ?? "未记录"}</code></td><td>{r.rewrite_status ? STATUS_TEXT[r.rewrite_status] : "未记录"}</td><td><code>{r.prompt_version ?? "未记录"}</code></td><td>{r.mode === "mock" ? "模拟" : "真实"}</td></tr>)}</tbody></table>
        : <p className="quiet">还没有反馈。</p>)}
      <div className="restart"><h3>后端重启后还能继续吗</h3>
        <p>{HOSTED ? "分析完一份简历后，等服务器休眠再唤醒，然后回到“改简历”点“重新改写”。" : "分析完一份简历后，关掉后端窗口再启动，然后回到“改简历”点“重新改写”。"}评分数据存在浏览器里，所以不用重新上传。</p>
        <p className="quiet">{!work ? "还没有分析过简历。" : !status || work.instance === status.instance ? `后端编号 ${work.instance ?? "未知"}，分析之后没有重启过。`
          : `分析时的后端编号是 ${work.instance}，现在是 ${status.instance}，已经重启过，数据还在。`}</p></div>
    </TestSection>
  );
}

export default function Phase4() {
  return (
    <>
      <TestIntro title="Phase 4：服务靠不靠得住" count="离线，不花额度"
        command="uv run pytest tests/test_api.py tests/test_failover.py tests/test_masking.py tests/test_demo.py">
        <p>这里测的是<b>系统稳不稳</b>：模型出故障、收到坏请求、处理个人信息和保存反馈时，后端做得对不对。改写内容对不对，在 Phase 3 测。</p>
      </TestIntro>
      <Failover /><Live /><ApiChecks /><Masking /><Feedback />
    </>
  );
}
