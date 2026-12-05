import type { Metadata } from "next";
import { DashboardShell } from "@/components/dashboard-shell";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "GridGuard — Automation Flow & Control Loop",
  description:
    "Live autonomous load-governance loop, human-in-the-loop approval queue, and incident diagnostics.",
};

interface AutomationPageProps {
  searchParams?: Promise<{
    mode?: string | string[];
  }>;
}

export default async function AutomationPage({
  searchParams,
}: AutomationPageProps) {
  const resolved = searchParams ? await searchParams : {};
  const modeParam = resolved?.mode;
  const isJudgeMode = Array.isArray(modeParam)
    ? modeParam.some(
        (m) => typeof m === "string" && m.trim().toLowerCase() === "judge"
      )
    : typeof modeParam === "string" &&
      modeParam.trim().toLowerCase() === "judge";

  return (
    <DashboardShell
      initialJudgeMode={isJudgeMode}
      lockedJudgeRoute={false}
      initialSection="automation"
    />
  );
}
