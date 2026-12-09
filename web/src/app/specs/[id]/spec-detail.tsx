"use client";

import Link from "next/link";

import {
  ActionButton,
  Badge,
  Card,
  Empty,
  ErrorNote,
  PageHeader,
  RiskBadge,
  StateBadge,
} from "@/components/ui";
import { post, useApi, type Approval, type Spec, type Task } from "@/lib/api";

export function SpecDetail({ id }: { id: number }) {
  const { data: spec, error } = useApi<Spec>(`/specs/${id}`);
  const { data: approvals } = useApi<Approval[]>("/approvals");
  const { data: tasks } = useApi<Task[]>(spec ? `/tasks?project_id=${spec.project_id}` : null);

  if (error) return <ErrorNote error={error} />;
  if (!spec) return <Empty>Loading…</Empty>;

  const approval = approvals?.find((a) => a.spec_id === id && a.kind === "plan");
  const specTasks = (tasks ?? []).filter((t) => t.spec_id === id);
  const canPlan = spec.state === "draft" || spec.state === "planned";

  return (
    <>
      <PageHeader
        title={
          <span>
            <span className="text-muted">#{spec.id}</span> {spec.title}
          </span>
        }
        subtitle={<StateBadge state={spec.state} />}
        actions={
          <>
            {canPlan && (
              <ActionButton
                variant={spec.state === "draft" ? "primary" : "secondary"}
                confirm={spec.state === "planned" ? "Discard this plan and ask the Planner again?" : undefined}
                action={() => post(`/specs/${id}/plan`)}
              >
                {spec.state === "draft" ? "Plan it" : "Re-plan"}
              </ActionButton>
            )}
            {approval && (
              <>
                <ActionButton
                  variant="primary"
                  action={() => post(`/approvals/${approval.id}/decide`, { approve: true })}
                >
                  Approve plan
                </ActionButton>
                <ActionButton
                  variant="danger"
                  confirm="Reject the plan? The spec goes back to draft."
                  action={() => post(`/approvals/${approval.id}/decide`, { approve: false })}
                >
                  Reject
                </ActionButton>
              </>
            )}
          </>
        }
      />

      {spec.state === "planning" && (
        <div className="mb-4 rounded-md border border-info/30 bg-info-bg px-3 py-2 text-sm text-info">
          The Planner is working on this spec. This page updates when the plan is ready.
        </div>
      )}

      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="Spec">
          <pre className="font-sans text-sm whitespace-pre-wrap">{spec.body}</pre>
        </Card>

        <Card title={spec.plan ? `Plan · ${spec.plan.tasks.length} tasks` : "Plan"}>
          {!spec.plan ? (
            <Empty>{spec.state === "planning" ? "Planning…" : "No plan yet."}</Empty>
          ) : (
            <>
              <p className="mb-3 text-sm text-muted">{spec.plan.summary}</p>
              <ol className="flex flex-col gap-2">
                {spec.plan.tasks.map((t) => (
                  <li key={t.key} className="rounded-md border border-border p-3 text-sm">
                    <div className="mb-1 flex flex-wrap items-center gap-1.5">
                      <span className="font-mono text-xs text-muted">{t.key}</span>
                      <span className="font-medium">{t.title}</span>
                    </div>
                    <div className="mb-2 flex flex-wrap gap-1">
                      <Badge tone={t.type === "bug" ? "bad" : "neutral"}>{t.type}</Badge>
                      <Badge>P{t.priority}</Badge>
                      <RiskBadge risk={t.risk_hint} />
                      {t.depends_on.length > 0 && <Badge tone="info">after {t.depends_on.join(", ")}</Badge>}
                    </div>
                    <p className="whitespace-pre-wrap text-muted">{t.body}</p>
                    {t.acceptance.length > 0 && (
                      <ul className="mt-2 list-disc pl-5">
                        {t.acceptance.map((c, i) => (
                          <li key={i}>{c}</li>
                        ))}
                      </ul>
                    )}
                  </li>
                ))}
              </ol>
            </>
          )}
        </Card>
      </div>

      {specTasks.length > 0 && (
        <Card title="Tasks from this spec" className="mt-4">
          <ul className="-my-2 divide-y divide-border">
            {specTasks.map((t) => (
              <li key={t.id}>
                <Link
                  href={`/tasks/${t.id}`}
                  className="flex items-center justify-between gap-3 py-2 text-sm hover:text-accent"
                >
                  <span className="truncate">
                    <span className="text-muted">#{t.id}</span> {t.title}
                  </span>
                  <StateBadge state={t.state} />
                </Link>
              </li>
            ))}
          </ul>
        </Card>
      )}
    </>
  );
}
