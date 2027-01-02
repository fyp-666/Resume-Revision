// Types mirror src/resume_revision/schemas.py, api.py and demo.py. The browser talks to the backend directly
// (CORS allows only this page), so long model calls are not cut short by a proxy in between.

export const API = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8000";

/** Set at build time on the hosting platform; the page then talks about a server instead of "this computer". */
export const HOSTED = !!process.env.NEXT_PUBLIC_API_URL;
export const UNREACHABLE = HOSTED ? "连不上服务器。它闲置后会休眠，请等一分钟左右再试。" : "连不上后端。请确认启动窗口还开着，然后重试。";

export type Mode = "mock" | "real";
export type Facts = { tools: string[]; metrics: string[]; projects: string[] };
export type RubricKey = "action_verb" | "quantified" | "specific_detail" | "clear_impact" | "concise";
export type Vote = { model: string; score: number; answers: Record<RubricKey, boolean> };
export type GradedBullet = {
  bullet_id: string; text: string; scores: number[]; avg_score: number | null; score_gap: number | null;
  needs_rewrite: boolean; reasons: string[]; votes: Vote[]; jd_relevant: boolean | null;
};
export type ModelCall = {
  model: string; ok: boolean; error: string | null; duration_s: number;
  model_used: string | null; key_slot: string | null; fallback_triggered: boolean;
};
export type Grading = {
  resume_id: string; panel: string[]; panel_complete: boolean; bullets: GradedBullet[]; verified_facts: Facts;
  dropped_facts: { category: string; value: string; reason: string }[];
  timing: { wall_clock_s: number; calls: ModelCall[] }; jd_provided: boolean;
};
export type Redactions = Record<"emails" | "phones" | "urls" | "names" | "addresses" | "handles" | "birth_dates", number>;
export type Reader = {
  resume_id: string; page_count: number; scrubbed_text: string; redactions: Redactions;
  links: { kind: string; well_formed: boolean }[];
  ats: { status: "ok" | "partial" | "image_only" | "garbled"; multi_column_suspected: boolean; unlinked_urls_in_text: number };
  layout: { status: "ok" | "skipped" | "failed"; reason: string | null; model: string | null; summary: string | null; issues: string[] };
};
export type Analysis = { reader: Reader; grading: Grading; masked_pages: string[] };
export type Violation = { layer: "A" | "B"; kind: string; span: string | null; detail: string; scope_type: string | null };
export type Attempt = {
  n: number; rewritten: string | null; layer_a_passed: boolean; layer_b_passed: boolean | null;
  violations: Violation[]; adopted: boolean; rewriter_used: string | null; judge_used: string | null;
};
export type Status = "accepted" | "accepted_after_retry" | "fallback_original" | "not_finished";
export type BulletRewrite = {
  bullet_id: string; original: string; final: string; status: Status;
  placeholders: { token: string; hint: string }[]; attempts: Attempt[];
};
export type RewriteReport = {
  resume_id: string; rewriter_model: string; judge_model: string; prompt_version: string; completed: boolean;
  failure: { failed_step: string; model: string | null; error: string; bullet_ids: string[]; hint: string } | null;
  bullets: BulletRewrite[]; skipped: string[];
  stats: Record<"to_rewrite" | "accepted" | "accepted_after_retry" | "fallback_original" | "not_finished"
    | "layer_a_blocks" | "layer_b_blocks" | "placeholders", number>;
  calls: (ModelCall & { purpose: string })[];
};
export type Action = "accept" | "edit" | "reject";
export type FeedbackRow = {
  received_at: string; mode: Mode; resume_id: string; bullet_id: string; user_action: Action;
  original_bullet: string; rewritten_bullet: string; edited_bullet: string | null; grader_scores: number[];
  rewriter_model_used: string | null; prompt_version: string | null; rewrite_status: Status | null; // null in rows from before 2026-12-30
};
export type ServerStatus = {
  mode: Mode; instance: string; has_api_key: boolean; has_backup_key: boolean; has_openai_key: boolean; allow_fallback: boolean; public: boolean;
  chains: { role: string; models: string[] }[];
};
export type Phase3Result = {
  scenario: string; target: string; expected_status: Status; actual_status: Status;
  expected_block: "A" | "B" | null; actual_block: "A" | "B" | null; ok: boolean; report: RewriteReport;
};
export type GateResult = { passed: boolean; violations: Violation[]; placeholders: { token: string; hint: string }[]; duration_ms: number };
export type FailoverResult = {
  scenario: string; allow_fallback: boolean; error: string | null; ok: boolean; duration_s: number;
  attempts: { model: string; key_slot: string; ok: boolean; code: number | null }[];
  answered_by: { model_used: string; key_slot: string; fallback_triggered: boolean } | null;
};
export type LiveResult = {
  scenario: string; ok: boolean; original: string; rewritten: string | null;
  attempts: { model: string; key_slot: string; ok: boolean; code: number | null; error: string | null; duration_s: number }[];
  answered_by: { model_used: string; key_slot: string; fallback_triggered: boolean } | null;
};
export type MaskingResult = {
  sample: string; before: string; after: string | null; note: string | null; redactions: Redactions; scrubbed_text: string;
};

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

const CODE_KEY = "access-code";
export const saveCode = (code: string) => sessionStorage.setItem(CODE_KEY, code);

/** fetch() against the backend, with the access code when one was entered. */
export function request(path: string, init?: RequestInit): Promise<Response> {
  const headers = new Headers(init?.headers);
  const code = sessionStorage.getItem(CODE_KEY);
  if (code) headers.set("X-Access-Code", encodeURIComponent(code));
  return fetch(API + path, { ...init, headers });
}

export async function call<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await request(path, init);
  } catch {
    throw new ApiError(0, UNREACHABLE);
  }
  const body = await res.json().catch(() => null);
  if (!res.ok) throw new ApiError(res.status, explain(res.status, body?.detail));
  return body as T;
}

export const post = <T,>(path: string, body?: unknown) =>
  call<T>(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body) });

function explain(status: number, detail: unknown): string {
  const raw = typeof detail === "string" ? detail : "";
  if (status === 401) return "需要先在页面顶部输入访问口令。";
  if (status === 413) return "PDF 超过 10 MB，请压缩后再传。";
  if (status === 415) return "这个文件不是 PDF。";
  if (raw.includes("no usable text layer")) return "这份 PDF 里没有可选中的文字，像是扫描件或图片。招聘系统也读不到它，请换成可以复制文字的 PDF。";
  if (raw.includes("no bullet points")) return "没有找到经历条目。目前只认带项目符号的经历、项目和活动部分。";
  if (raw.includes("could not be read")) return "这份 PDF 打不开，可能已损坏或有密码。";
  if (raw.includes("live test needs")) return `${HOSTED ? "服务器上" : ".env 里"}还缺：${raw.match(/[A-Z_]{6,}/g)?.join("、") ?? "API key"}。`;
  if (raw.includes("GEMINI_API_KEY")) return HOSTED ? "服务器上还没有设置 GEMINI_API_KEY。" : "还没有设置 GEMINI_API_KEY。请在 .env 里填好，或改用模拟模式启动。";
  if (raw.includes("make_samples.py")) return "样例 PDF 还没生成。请在项目文件夹运行：uv run python samples/make_samples.py";
  if (status === 503) return `模型都没有回应，可以稍后重试。${raw ? `（${raw}）` : ""}`;
  return raw || `请求没有成功（${status}）。`;
}

export const STATUS_TEXT: Record<Status, string> = {
  accepted: "一次通过", accepted_after_retry: "重试后通过", fallback_original: "退回原句", not_finished: "没跑完",
};
export const VIOLATION_TEXT: Record<string, string> = {
  unknown_number: "编造的数字", unknown_tool: "没提过的工具或名称", unknown_date: "没提过的日期",
  bad_placeholder: "填空格式不对", pii_placeholder_added: "多出个人信息占位", missing_output: "模型漏了这条",
  empty_rewrite: "没有改动", scope_inflation: "夸大",
  verb_upgrade: "动词拔高", ownership_inflation: "夸大个人贡献", scale_inflation: "夸大范围",
  invented_outcome: "编造成果", misattributed_fact: "事实放错位置", new_tool: "新增工具",
  meaning_change: "意思变了", placeholder_misuse: "填空用得不对",
};
export const RUBRIC_TEXT: Record<RubricKey, string> = {
  action_verb: "动词有力", quantified: "有数字", specific_detail: "有具体细节", clear_impact: "写明结果", concise: "简洁",
};
export const REDACTION_TEXT: Record<keyof Redactions, string> = {
  names: "姓名", emails: "邮箱", phones: "电话", urls: "链接", addresses: "地址", handles: "社交账号", birth_dates: "生日",
};
