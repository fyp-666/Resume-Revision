"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from "react";
import type { Decision } from "./bullet-card";
import { ApiError, call, HOSTED, saveCode, UNREACHABLE, type Analysis, type RewriteReport, type ServerStatus } from "./api";

/** The backend keeps nothing between calls, so the current resume lives here, in this tab's memory only. */
export type Work = { analysis: Analysis; jd: string; instance: string | null; rewrite: RewriteReport | null; decisions: Record<string, Decision> };
type Session = {
  status: ServerStatus | null; offline: boolean; /** false until the access code was accepted; always true locally */ allowed: boolean; refresh: () => Promise<ServerStatus | null>;
  work: Work | null; setWork: (w: Work | null | ((w: Work | null) => Work | null)) => void;
};
const Ctx = createContext<Session | null>(null);

export function useSession() {
  const s = useContext(Ctx);
  if (!s) throw new Error("useSession outside SessionProvider");
  return s;
}

const TABS = [["/", "改简历"], ["/phase-3", "测试 Phase 3"], ["/phase-4", "测试 Phase 4"]] as const;

export function SessionProvider({ children }: { children: ReactNode }) {
  const path = usePathname();
  const [status, setStatus] = useState<ServerStatus | null>(null);
  const [offline, setOffline] = useState(false);
  const [work, setWork] = useState<Work | null>(null);

  const [unlocked, setUnlocked] = useState(false);
  const unlock = useCallback(() => setUnlocked(true), []);
  const allowed = !!status && (!status.public || unlocked);

  const refresh = useCallback(async () => {
    try {
      const s = await call<ServerStatus>("/demo/status");
      setStatus(s); setOffline(false);
      return s;
    } catch {
      setOffline(true);
      return null;
    }
  }, []);
  useEffect(() => {
    void refresh();
    // A forgotten background tab must not keep a free server awake.
    const t = setInterval(() => { if (!document.hidden) void refresh(); }, 5000);
    return () => clearInterval(t);
  }, [refresh]);
  const value = useMemo(() => ({ status, offline, allowed, refresh, work, setWork }), [status, offline, allowed, refresh, work]);

  return (
    <Ctx.Provider value={value}>
      <header className="top">
        <Link href="/" className="brand">Resume<span>Revision</span></Link>
        <nav aria-label="主导航">
          {TABS.map(([href, label]) => <Link key={href} href={href} aria-current={path === href ? "page" : undefined}>{label}</Link>)}
        </nav>
        <span className={`mode ${offline ? "off" : status?.mode ?? ""}`} role="status">
          {HOSTED && (offline || !status) ? "正在连接服务器" : offline ? "后端未连接" : !status ? "正在连接" : status.mode === "mock" ? "模拟模型，不花额度" : "真实模型，会用额度"}
        </span>
      </header>
      {HOSTED && (!status || offline) && <Waking />}
      {status?.public && !unlocked && <AccessCode onOk={unlock} />}
      <main>{children}</main>
    </Ctx.Provider>
  );
}

/** A free server sleeps when idle. Shown after 2 seconds, so a server that is awake never flashes it. */
function Waking() {
  const [s, setS] = useState(0);
  useEffect(() => { const t = setInterval(() => setS((n) => n + 1), 1000); return () => clearInterval(t); }, []);
  if (s < 2) return null;
  return <div className="strip" role="status"><b>服务器正在唤醒</b>
    <span>{s < 120 ? "免费服务器闲置后会休眠，一般要等一分钟左右，好了会自动连上，不用刷新。" : "比平时久，服务器可能出了问题。可以先等等，或稍后再来。"}</span>
    <span className="num" aria-hidden>已等 {s} 秒</span></div>;
}

function AccessCode({ onOk }: { onOk: () => void }) {
  const [code, setCode] = useState("");
  const [error, setError] = useState("");
  const first = useRef(true);
  const check = useCallback(async () => {
    try { await call("/access"); onOk(); return ""; }
    catch (e) { return e instanceof ApiError && e.status === 401 ? "口令不对，请再核对一下。" : UNREACHABLE; }
  }, [onOk]);
  useEffect(() => { if (first.current) { first.current = false; void check(); } }, [check]); // a code from before a refresh
  async function submit(e: FormEvent) {
    e.preventDefault(); saveCode(code.trim()); setError(await check());
  }
  return <form className="strip" onSubmit={(e) => void submit(e)}><label htmlFor="access-code"><b>访问口令</b></label>
    <input id="access-code" type="password" autoComplete="off" required value={code} onChange={(e) => setCode(e.target.value)} />
    <button>确认</button><span role="status">{error || "改简历会用到模型额度，所以需要口令。两个测试页里的模拟案例不用口令。"}</span></form>;
}
