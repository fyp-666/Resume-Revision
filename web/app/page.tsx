"use client";

import { useRef, useState, type DragEvent } from "react";
import { call, HOSTED, post, request, RUBRIC_TEXT, type Analysis, type RewriteReport, type RubricKey, UNREACHABLE } from "@/components/api";
import { BulletCard } from "@/components/bullet-card";
import { useSession } from "@/components/session";
import { Problem, RedactionList } from "@/components/ui";

const SAMPLES = [["sample_resume", "单栏简历"], ["two_column", "双栏简历"], ["sidebar_photo", "带照片的侧栏简历"]] as const;
const ATS = { ok: "文字可以正常读取", partial: "有些页面读不到文字", image_only: "整份都是图片，读不到文字", garbled: "文字有乱码" };

export default function Home() {
  const { work } = useSession();
  return work ? <Workspace key={work.analysis.reader.resume_id + work.jd} /> : <Intake />;
}

function Intake() {
  const { status, offline, allowed, refresh, setWork } = useSession();
  const input = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [jd, setJd] = useState("");
  const [vision, setVision] = useState(false);
  const [step, setStep] = useState<"" | "analyze" | "rewrite">("");
  const [over, setOver] = useState(false);
  const [error, setError] = useState("");

  async function run(pdf: File) {
    setError(""); setStep("analyze");
    try {
      const form = new FormData();
      form.append("file", pdf, "resume.pdf"); // the real file name may contain a name, so it is not sent
      if (jd.trim()) form.append("jd", jd.trim());
      if (vision) form.append("vision", "true");
      const analysis = await call<Analysis>("/analyze", { method: "POST", body: form });
      const instance = (await refresh())?.instance ?? null;
      setStep("rewrite");
      let rewrite: RewriteReport | null = null;
      try {
        rewrite = await post<RewriteReport>("/rewrite", { grading: analysis.grading, jd: jd.trim() || null });
      } catch { /* the grading is still worth showing; the workspace offers the rewrite again */ }
      setWork({ analysis, jd: jd.trim(), instance, rewrite, decisions: {} });
    } catch (e) { setError((e as Error).message); setStep(""); }
  }
  async function sample(name: string) {
    setError("");
    try {
      const res = await request(`/demo/sample/${name}`);
      if (!res.ok) throw new Error("样例 PDF 还没生成。请在项目文件夹运行：uv run python samples/make_samples.py");
      const f = new File([await res.blob()], `${name}.pdf`, { type: "application/pdf" });
      setFile(f); await run(f);
    } catch (e) { setError(e instanceof TypeError ? UNREACHABLE : (e as Error).message); }
  }
  function drop(e: DragEvent) {
    e.preventDefault(); setOver(false);
    const f = e.dataTransfer.files[0];
    if (f) { setFile(f); setError(""); }
  }
  const busy = step !== "";
  const blocked = HOSTED && (!allowed || offline); // the strip on top says why

  return (
    <div className="intake">
      <section className="pitch">
        <h1>把话说准，<br />不把话说大。</h1>
        <p>上传英文简历，找出写得弱的条目并改写。改写里多出来的数字、工具和职责，会先被拦下。</p>
        <div className="specimen" aria-label="拦截示例" lang="en">
          Reconciliation tasks in QuickBooks, <s>cutting time by 30% with NetSuite</s>
          <span lang="zh-CN">原简历没提过 30% 和 NetSuite</span>
        </div>
      </section>
      <form className="sheet" onSubmit={(e) => { e.preventDefault(); if (file) void run(file); }}>
        <button type="button" className={`drop${over ? " over" : ""}`} disabled={busy} onClick={() => input.current?.click()}
          onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)} onDrop={drop}>
          <b>{file ? file.name : "选择 PDF 简历"}</b>
          <span>{file ? "点这里可以换一份" : "也可以拖到这里，最大 10 MB"}</span>
        </button>
        <input ref={input} type="file" accept="application/pdf,.pdf" hidden aria-label="PDF 简历"
          onChange={(e) => { const f = e.target.files?.[0]; if (f) { setFile(f); setError(""); } e.target.value = ""; }} />
        <label className="field">职位描述（选填）
          <textarea rows={4} maxLength={20000} value={jd} disabled={busy} onChange={(e) => setJd(e.target.value)} placeholder="粘贴职位描述，改写时会参考它" />
        </label>
        <label className="tick"><input type="checkbox" checked={vision} disabled={busy} onChange={(e) => setVision(e.target.checked)} />
          <span>同时检查版式<small>把遮住个人信息的页面图片发给模型看</small></span></label>
        <button className="primary big" disabled={!file || busy || blocked}>{step === "analyze" ? "正在打码和评分…" : step === "rewrite" ? "正在改写和检查…" : "开始"}</button>
        {status?.mode === "real" && <p className="quiet">现在用的是真实模型。{HOSTED ? "简历会先传到服务器，打码姓名和联系方式后，再把文字发给 Gemini。服务器不保存简历文件。" : "姓名、联系方式会先在本机打码，再把文字发给 Gemini。"}{status.has_openai_key && "Gemini 全部不可用时，会改发给 OpenAI。"}</p>}
        {error && <Problem>{error}</Problem>}
        <div className="samples"><span>没有合适的简历？用虚构样例：</span>
          {SAMPLES.map(([id, label]) => <button type="button" key={id} disabled={busy || blocked} onClick={() => void sample(id)}>{label}</button>)}</div>
      </form>
    </div>
  );
}

function Workspace() {
  const { work, setWork, status } = useSession();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [copied, setCopied] = useState(false);
  if (!work) return null;
  const { analysis: { reader, grading, masked_pages }, rewrite, decisions } = work;
  const graded = new Map(grading.bullets.map((b) => [b.bullet_id, b]));
  const strong = grading.bullets.filter((b) => !b.needs_rewrite);
  const restarted = status && work.instance && status.instance !== work.instance;
  const facts = grading.verified_facts;
  const swapped = [...grading.timing.calls, ...(rewrite?.calls ?? [])].filter((c) => c.fallback_triggered);

  const gaps = Object.values(decisions).filter((d) => /\[ADD:/i.test(d.text)).length;

  async function redo() {
    setBusy(true); setError("");
    try {
      const r = await post<RewriteReport>("/rewrite", { grading, jd: work!.jd || null });
      setWork((w) => w && { ...w, rewrite: r, decisions: {} });
    } catch (e) { setError((e as Error).message); }
    setBusy(false);
  }
  async function copy() {
    const finals = new Map(rewrite?.bullets.map((b) => [b.bullet_id, decisions[b.bullet_id]?.text ?? b.original]));
    try {
      await navigator.clipboard.writeText(grading.bullets.map((b) => `• ${finals.get(b.bullet_id) ?? b.text}`).join("\n"));
      setCopied(true); setTimeout(() => setCopied(false), 2000);
    } catch { setError("浏览器没有允许复制。"); }
  }

  return (
    <div className="work">
      <aside>
        <button onClick={() => setWork(null)}>换一份简历</button>
        <section><h2>发送前已打码</h2><RedactionList counts={reader.redactions} />
          <details><summary>查看打码后的文字</summary><pre lang="en">{reader.scrubbed_text}</pre></details></section>
        <section><h2>招聘系统能读到吗</h2><p>{ATS[reader.ats.status]}，共 {reader.page_count} 页。</p>
          {reader.ats.multi_column_suspected && <p>像是双栏排版，有些系统会读错顺序。</p>}
          {reader.ats.unlinked_urls_in_text > 0 && <p>有 {reader.ats.unlinked_urls_in_text} 个网址或邮箱不能点击。</p>}</section>
        {reader.layout.status !== "skipped" || masked_pages.length > 0 ? (
          <section><h2>版式</h2>
            {reader.layout.summary ? <p>{reader.layout.summary}</p> : <p>没有得到版式意见：{reader.layout.reason}</p>}
            {reader.layout.issues.length > 0 && <ul className="plain">{reader.layout.issues.map((x) => <li key={x}>{x}</li>)}</ul>}
            {masked_pages.length > 0 && <details><summary>查看发给模型的图片</summary>
              {masked_pages.map((src, i) => <img key={i} src={src} alt={`打码后的第 ${i + 1} 页`} />)}</details>}
          </section>) : null}
        <section><h2>已核实的事实</h2><p className="quiet">改写只能用这些，或原句里已有的内容。</p>
          <ul className="facts" lang="en">{[...facts.tools, ...facts.projects, ...facts.metrics].map((f) => <li key={f}>{f}</li>)}</ul>
          {grading.dropped_facts.length > 0 && <details><summary>没采信的 {grading.dropped_facts.length} 条</summary>
            <ul className="plain" lang="en">{grading.dropped_facts.map((d, i) => <li key={i}><s>{d.value}</s> {d.reason}</li>)}</ul></details>}</section>
      </aside>

      <div className="results">
        <div className="headline">
          <h1>{rewrite ? `${rewrite.stats.accepted + rewrite.stats.accepted_after_retry} 条改好了` : "评分完成，还没改写"}</h1>
          {rewrite && <p>一次通过 {rewrite.stats.accepted} 条，重试后通过 {rewrite.stats.accepted_after_retry} 条，退回原句 {rewrite.stats.fallback_original} 条。
            另有 {rewrite.skipped.length} 条不用改。</p>}
          <div className="row">
            <button className="primary" onClick={() => void copy()}>{copied ? "已复制" : "复制全部条目"}</button>
            <button disabled={busy} onClick={() => void redo()}>{busy ? "正在改写…" : rewrite ? "重新改写" : "开始改写"}</button>
          </div>
          {rewrite && <p className="quiet">没点“采用”的条目，复制时用原句。{gaps > 0 && `已采用的条目里还有 ${gaps} 条没填完 [ADD: …]。`}</p>}
          {status?.mode === "mock" && <p className="quiet">现在是模拟模型，改写只做简单替换，用来看流程，不代表真实效果。</p>}
        </div>
        {error && <Problem>{error}</Problem>}
        {restarted && <p className="info">后端重启过，但这份结果在浏览器里，可以直接重新改写。</p>}
        {!grading.panel_complete && <p className="info">两个评分模型只有一个回应，分数仅供参考。</p>}
        {swapped.length > 0 && <p className="info">有 {swapped.length} 次调用换成了备用：{[...new Set(swapped.map((c) => `${c.model} → ${c.model_used}`))].join("，")}</p>}
        {rewrite?.failure && <Problem>改写在“{rewrite.failure.failed_step}”这一步停下了，没跑完的条目保留原句。{rewrite.failure.error}</Problem>}
        {rewrite?.bullets.map((b) => (
          <BulletCard key={b.bullet_id} rewrite={b} graded={graded.get(b.bullet_id)!} facts={facts} resumeId={reader.resume_id} promptVersion={rewrite.prompt_version}
            decision={decisions[b.bullet_id]} onDecide={(d) => setWork((w) => w && { ...w, decisions: { ...w.decisions, [b.bullet_id]: d } })} />
        ))}
        {(strong.length > 0 || !rewrite) && <section className="strong"><h2>{rewrite ? "不用改的条目" : "全部条目"}</h2>
          <table><thead><tr><th>条目</th>{(Object.keys(RUBRIC_TEXT) as RubricKey[]).map((k) => <th key={k}>{RUBRIC_TEXT[k]}</th>)}<th>平均</th></tr></thead>
            <tbody>{(rewrite ? strong : grading.bullets).map((b) => <tr key={b.bullet_id}><td lang="en">{b.text}</td>
              {(Object.keys(RUBRIC_TEXT) as RubricKey[]).map((k) => <td key={k} className="num">{b.votes.filter((v) => v.answers[k]).length}/{b.votes.length}</td>)}
              <td className="num">{b.avg_score ?? "无"}</td></tr>)}</tbody></table>
          <p className="quiet">每格是认为“做到了”的模型数量。</p></section>}
      </div>
    </div>
  );
}
