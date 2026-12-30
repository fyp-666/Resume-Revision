"use client";

import { useState } from "react";
import { post, STATUS_TEXT, type GateResult, type Phase3Result } from "@/components/api";
import { TestIntro, TestSection } from "@/components/test-page";
import { Attempts, Problem, Verdict } from "@/components/ui";

const SCENARIOS = [
  ["fake_metric", "编造数字和工具", "两次改写都硬塞“30%”和 NetSuite", "A 拦两次，退回原句"],
  ["scope", "夸大职责", "两次改写都把动词换成“Led”", "A 看不出，B 拦两次，退回原句"],
  ["fix_on_retry", "重试后改好", "第一次编造数字，第二次改正", "A 拦一次，重试后通过"],
  ["format", "只换写法", "1,000 写成 1k，2-3 写成 two to three", "不误拦，一次通过"],
  ["judge_down", "检查模型宕机", "B 用的模型报 503", "停下并保留原句，不放行没查过的改写"],
] as const;

const PRESETS = [
  ["编造数字", "Processed client invoices in QuickBooks", "Processed client invoices in QuickBooks, 30% faster"],
  ["换工具", "Processed client invoices in QuickBooks", "Processed client invoices in NetSuite"],
  ["只换写法", "Migrated 1,000 records in Postgres", "Migrated 1k records in PostgreSQL"],
  ["夸大（A 看不出）", "Helped test the backend", "Led testing of the backend"],
] as const;

export default function Phase3() {
  const [results, setResults] = useState<Record<string, Phase3Result>>({});
  const [open, setOpen] = useState<string>("fake_metric");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [original, setOriginal] = useState<string>(PRESETS[0][1]);
  const [rewritten, setRewritten] = useState<string>(PRESETS[0][2]);
  const [gate, setGate] = useState<GateResult | null>(null);
  const [gateError, setGateError] = useState("");

  async function run(ids: readonly string[]) {
    setBusy(true); setError("");
    try {
      for (const id of ids) {
        const r = await post<Phase3Result>(`/demo/phase3/scenario/${id}`);
        setResults((all) => ({ ...all, [id]: r }));
      }
      if (ids.length === 1) setOpen(ids[0]);
    } catch (e) { setError((e as Error).message); }
    setBusy(false);
  }
  async function check(o = original, w = rewritten) {
    setGateError(""); setGate(null);
    try { setGate(await post<GateResult>("/demo/phase3/gate", { original: o, rewritten: w })); }
    catch (e) { setGateError((e as Error).message); }
  }
  const shown = results[open];
  const bullet = shown?.report.bullets.find((b) => b.bullet_id === shown.target);

  return (
    <>
      <TestIntro title="Phase 3：改写有没有编造" count="离线，不花额度"
        command="uv run pytest tests/test_fact_gate.py tests/test_rewrite_pipeline.py">
        <p>这里测的是<b>内容对不对</b>：故意给出坏改写，看两层检查能不能拦下，好改写会不会被误拦。</p>
      </TestIntro>

      <TestSection title="五个必现案例" how={<><p>改写和 B 层的回答是写好的模拟数据，A 层检查、重试和退回用的是正式代码，所以每次结果都一样。</p>
        <button className="primary" disabled={busy} onClick={() => void run(SCENARIOS.map((s) => s[0]))}>{busy ? "正在运行…" : "全部运行"}</button></>}>
        {error && <Problem>{error}</Problem>}
        <ul className="cases">
          {SCENARIOS.map(([id, name, plant, expect]) => (
            <li key={id} className={open === id && results[id] ? "open" : ""}>
              <div><b>{name}</b><span>{plant}</span></div>
              <div className="expect">预期：{expect}</div>
              <Verdict ok={results[id]?.ok} />
              <button disabled={busy} onClick={() => results[id] ? setOpen(id) : void run([id])}>{results[id] ? "看过程" : "运行"}</button>
            </li>
          ))}
        </ul>
        {bullet && <div className="replay" aria-live="polite">
          <h3>{SCENARIOS.find((s) => s[0] === open)?.[1]}<span className="sim">模拟数据</span></h3>
          <p className="cap">原句</p><p lang="en">{bullet.original}</p>
          <Attempts bullet={bullet} />
          <p className="outcome"><span className={`state ${bullet.status}`}>{STATUS_TEXT[bullet.status]}</span><span lang="en">{bullet.final}</span></p>
          {shown.report.failure && <p className="quiet">停在 {shown.report.failure.failed_step}：<span lang="en">{shown.report.failure.error}</span></p>}
        </div>}
      </TestSection>

      <TestSection title="自己写一句试试" how={<p>只跑 A 层：在本机用规则核对数字、日期和工具名，不调用模型。夸大职责要靠 B 层的模型判断，所以这里会放行。</p>}>
        <div className="row presets">{PRESETS.map(([name, o, w]) => <button key={name} onClick={() => { setOriginal(o); setRewritten(w); void check(o, w); }}>{name}</button>)}</div>
        <form className="gate" onSubmit={(e) => { e.preventDefault(); void check(); }}>
          <label className="field">原句<textarea lang="en" rows={3} maxLength={2000} value={original} onChange={(e) => { setOriginal(e.target.value); setGate(null); }} /></label>
          <label className="field">改写<textarea lang="en" rows={3} maxLength={2000} value={rewritten} onChange={(e) => { setRewritten(e.target.value); setGate(null); }} /></label>
          <button className="primary" disabled={!original.trim()}>检查</button>
        </form>
        {gateError && <Problem>{gateError}</Problem>}
        {gate && <div className="replay" aria-live="polite"><Attempts onlyA bullet={{ attempts: [
          { n: 1, rewritten, layer_a_passed: gate.passed, layer_b_passed: null, violations: gate.violations, adopted: false, rewriter_used: null, judge_used: null }] }} />
          <p className="quiet">用时 {gate.duration_ms} 毫秒</p></div>}
      </TestSection>
    </>
  );
}
