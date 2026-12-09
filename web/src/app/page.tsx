"use client";

import { RunsTable } from "@/components/runs-table";
import { Card, Empty, ErrorNote, NeedProject, PageHeader, Stat, StateBadge, TextLink } from "@/components/ui";
import { useApi, type Approval, type Metrics, type Run } from "@/lib/api";
import { ago, label, usd } from "@/lib/format";
import { useProject } from "@/lib/project";

const ORDER = [
  "ready",
  "building",
  "in_review",
  "changes_requested",
  "merging",
  "merged",
  "verified",
  "needs_human",
  "failed",
  "cancelled",
];

export default function Overview() {
  const { project, loading } = useProject();
  const q = project ? `?project_id=${project.id}` : "";
  const { data: m, error } = useApi<Metrics>(project ? `/metrics/summary${q}` : null);
  const { data: runs } = useApi<Run[]>("/runs?limit=8");
  const { data: approvals } = useApi<Approval[]>("/approvals");

  if (!loading && !project) {
    return (
      <>
        <PageHeader title="Overview" />
        <NeedProject />
      </>
    );
  }

  const states = m?.tasks_by_state ?? {};
  const open =
    (states.ready ?? 0) +
    (states.building ?? 0) +
    (states.in_review ?? 0) +
    (states.changes_requested ?? 0) +
    (states.merging ?? 0);
  const projectApprovals = (approvals ?? []).filter((a) => a.project_id === project?.id);

  return (
    <>
      <PageHeader title="Overview" subtitle={project ? `${project.name} · ${project.repo}` : " "} />
      <ErrorNote error={error} />
      <div className="mb-6 grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat label="PRs merged" value={m?.prs_merged ?? "—"} />
        <Stat
          label="Autonomous rate"
          value={m?.autonomous_rate == null ? "—" : `${Math.round(m.autonomous_rate * 100)}%`}
          hint="Merged PRs with no human commits"
        />
        <Stat label="Open work" value={m ? open : "—"} hint={`${states.needs_human ?? 0} need a human`} />
        <Stat label="Spend today" value={m ? usd(m.cost_today_usd) : "—"} hint={m ? `${usd(m.cost_total_usd)} total` : undefined} />
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <Card title="Tasks by state" className="lg:col-span-1">
          {m && Object.keys(states).length > 0 ? (
            <ul className="flex flex-col gap-1.5">
              {ORDER.filter((s) => states[s]).map((s) => (
                <li key={s} className="flex items-center justify-between text-sm">
                  <StateBadge state={s} />
                  <span className="tabular-nums">{states[s]}</span>
                </li>
              ))}
            </ul>
          ) : (
            <Empty>No tasks yet.</Empty>
          )}
        </Card>

        <Card
          title="Waiting for you"
          className="lg:col-span-2"
          actions={<TextLink href="/approvals">All approvals</TextLink>}
        >
          {projectApprovals.length === 0 ? (
            <Empty>Nothing needs a human right now.</Empty>
          ) : (
            <ul className="divide-y divide-border">
              {projectApprovals.slice(0, 5).map((a) => (
                <li key={a.id} className="flex items-start justify-between gap-3 py-2 text-sm">
                  <div className="min-w-0">
                    <div className="font-medium">
                      {label(a.kind)}{" "}
                      {a.task_id && <TextLink href={`/tasks/${a.task_id}`}>task #{a.task_id}</TextLink>}
                      {a.spec_id && <TextLink href={`/specs/${a.spec_id}`}>spec #{a.spec_id}</TextLink>}
                    </div>
                    <p className="truncate text-muted">{a.reason}</p>
                  </div>
                  <span className="shrink-0 text-xs text-muted">{ago(a.created_at)}</span>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>

      <Card title="Recent agent runs" className="mt-4" actions={<TextLink href="/runs">All runs</TextLink>}>
        <RunsTable runs={runs} />
      </Card>
    </>
  );
}
