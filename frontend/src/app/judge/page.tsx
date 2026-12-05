import type { Metadata } from "next";
import { DashboardShell } from "@/components/dashboard-shell";

export const metadata: Metadata = {
  title: "GridGuard — Read-Only Judge Mode",
  description:
    "Read-only live telemetry, machine-health diagnostics, audit log, and policy view for GridGuard.",
};

export default function JudgePage() {
  return (
    <DashboardShell
      initialJudgeMode={true}
      lockedJudgeRoute={true}
      initialSection="overview"
    />
  );
}
