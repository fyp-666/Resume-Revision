import type { Metadata } from "next";
import type { ReactNode } from "react";
import { SessionProvider } from "@/components/session";
import "./globals.css";

export const metadata: Metadata = { title: "Resume Revision", description: "改写简历，并拦下编造的内容" };

export default function RootLayout({ children }: { children: ReactNode }) {
  return <html lang="zh-CN"><body><SessionProvider>{children}</SessionProvider></body></html>;
}
