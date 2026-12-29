"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import type { Decision } from "./bullet-card";
import { call, type Analysis, type RewriteReport, type ServerStatus } from "./api";

/** The backend keeps nothing between calls, so the current resume lives here, in this tab's memory only. */
export type Work = { analysis: Analysis; jd: string; instance: string | null; rewrite: RewriteReport | null; decisions: Record<string, Decision> };
type Session = {
  status: ServerStatus | null; offline: boolean; refresh: () => Promise<ServerStatus | null>;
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
    const t = setInterval(() => void refresh(), 5000);
    return () => clearInterval(t);
  }, [refresh]);
  const value = useMemo(() => ({ status, offline, refresh, work, setWork }), [status, offline, refresh, work]);

  return (
    <Ctx.Provider value={value}>
      <header className="top">
        <Link href="/" className="brand">Resume<span>Revision</span></Link>
        <nav aria-label="主导航">
          {TABS.map(([href, label]) => <Link key={href} href={href} aria-current={path === href ? "page" : undefined}>{label}</Link>)}
        </nav>
        <span className={`mode ${offline ? "off" : status?.mode ?? ""}`} role="status">
          {offline ? "后端未连接" : !status ? "正在连接" : status.mode === "mock" ? "模拟模型，不花额度" : "真实模型，会用额度"}
        </span>
      </header>
      <main>{children}</main>
    </Ctx.Provider>
  );
}
