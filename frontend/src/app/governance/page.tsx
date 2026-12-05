import type { Metadata } from "next";
import { DashboardShell } from "@/components/dashboard-shell";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "GridGuard — Governance, Policy & Audit Trail",
  description:
    "Deterministic power-cap safety policies, immutable audit ledger, and operator approval queue.",
};

interface GovernancePageProps {
  searchParams?: Promise<{
    mode?: string | string[];
  }>;
}

export default async function GovernancePage({
  searchParams,
}: GovernancePageProps) {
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
      initialSection="governance"
    />
  );
}
