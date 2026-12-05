import type { Metadata } from "next";
import { DashboardShell } from "@/components/dashboard-shell";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "GridGuard — Machine Health & Load Telemetry",
  description:
    "Real-time MPU6050 FFT vibration spectrum, DS18B20 thermal monitoring, and load channel diagnostics.",
};

interface HealthPageProps {
  searchParams?: Promise<{
    mode?: string | string[];
  }>;
}

export default async function HealthPage({ searchParams }: HealthPageProps) {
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
      initialSection="health"
    />
  );
}
