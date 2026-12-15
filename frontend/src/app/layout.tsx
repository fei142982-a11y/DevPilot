import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "DevPilot — LangGraph + MCP 多智能体研发工作台",
  description:
    "基于 LangGraph 状态机、MCP 标准工具协议、HITL 人工审批与 Langfuse 全链路观测的多智能体研发工作台",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="zh-CN">
      <body className="bg-slate-50 text-slate-900 antialiased selection:bg-sky-100 selection:text-sky-900">
        {children}
      </body>
    </html>
  );
}
