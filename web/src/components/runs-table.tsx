"use client";

import Link from "next/link";

import { Empty, StateBadge } from "@/components/ui";
import type { Run } from "@/lib/api";
import { ago, duration, usd } from "@/lib/format";

export function RunsTable({ runs }: { runs: Run[] | undefined }) {
  if (!runs) return <Empty>Loading…</Empty>;
  if (runs.length === 0) return <Empty>No agent runs yet.</Empty>;
  return (
    <div className="-mx-4 overflow-x-auto">
      <table className="w-full min-w-[640px] text-sm">
        <thead>
          <tr className="text-left text-xs uppercase tracking-wide text-muted">
            <th className="px-4 py-1.5 font-medium">Run</th>
            <th className="px-2 py-1.5 font-medium">Agent</th>
            <th className="px-2 py-1.5 font-medium">Task</th>
            <th className="px-2 py-1.5 font-medium">Harness / model</th>
            <th className="px-2 py-1.5 font-medium">Status</th>
            <th className="px-2 py-1.5 text-right font-medium">Cost</th>
            <th className="px-2 py-1.5 text-right font-medium">Time</th>
            <th className="px-4 py-1.5 text-right font-medium">Started</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border">
          {runs.map((r) => (
            <tr key={r.id} className="hover:bg-surface-2">
              <td className="px-4 py-1.5">
                <Link href={`/runs/${r.id}`} className="text-accent hover:underline">
                  #{r.id}
                </Link>
              </td>
              <td className="px-2 py-1.5 font-medium">{r.agent}</td>
              <td className="px-2 py-1.5">
                {r.task_id ? (
                  <Link href={`/tasks/${r.task_id}`} className="text-accent hover:underline">
                    #{r.task_id}
                  </Link>
                ) : (
                  <span className="text-muted">—</span>
                )}
              </td>
              <td className="px-2 py-1.5 text-muted">
                {r.harness}
                {r.model ? ` · ${r.model}` : ""}
              </td>
              <td className="px-2 py-1.5">
                <StateBadge state={r.status} />
              </td>
              <td className="px-2 py-1.5 text-right tabular-nums">{usd(r.cost_usd)}</td>
              <td className="px-2 py-1.5 text-right tabular-nums text-muted">
                {duration(r.started_at, r.finished_at)}
              </td>
              <td className="px-4 py-1.5 text-right text-muted">{ago(r.started_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
