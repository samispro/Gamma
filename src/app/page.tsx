import { DashboardShell } from "@/components/dashboard-shell";

export const dynamic = "force-dynamic";

interface HomePageProps {
  searchParams?: Promise<{
    mode?: string | string[];
  }>;
}

export default async function HomePage({ searchParams }: HomePageProps) {
  const resolved = searchParams ? await searchParams : {};
  const rawMode = Array.isArray(resolved?.mode)
    ? resolved.mode[0]
    : resolved?.mode;
  const isJudgeMode = rawMode?.trim().toLowerCase() === "judge";

  return (
    <DashboardShell
      initialJudgeMode={isJudgeMode}
      lockedJudgeRoute={false}
    />
  );
}
