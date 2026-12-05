import type { Metadata } from "next";
import { DashboardShell } from "@/components/dashboard-shell";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "GridGuard — Circuit Topology Studio",
  description:
    "Interactive 12 V DC bus circuit topology, branch management, and ESP32/Python code export.",
};

interface TopologyPageProps {
  searchParams?: Promise<{
    mode?: string | string[];
  }>;
}

export default async function TopologyPage({
  searchParams,
}: TopologyPageProps) {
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
      initialSection="topology"
    />
  );
}
