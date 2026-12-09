"use client";

import { Terminal } from "@/components/terminal";
import { useApi, type Run } from "@/lib/api";

/** Pop-out window: just the terminal, filling the screen. */
export function LiveTerminal({ id }: { id: number }) {
  const { data: run } = useApi<Run>(`/runs/${id}`);
  const title = run ? `run #${id} · ${run.agent} · task #${run.task_id ?? "-"} · ${run.status}` : `run #${id}`;
  return (
    <div className="flex h-screen flex-col bg-[#0d1117] p-2">
      <title>{title}</title>
      <Terminal runId={id} title={title} height="h-[calc(100vh-3.25rem)]" popOut={false} />
    </div>
  );
}
