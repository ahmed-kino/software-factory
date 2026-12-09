"use client";

import { ActionButton, Badge, Card, Empty, ErrorNote, PageHeader, TextLink } from "@/components/ui";
import { post, useApi, type Approval } from "@/lib/api";
import { ago } from "@/lib/format";
import { useProject } from "@/lib/project";

const KIND: Record<Approval["kind"], { title: string; approve: string; reject: string; help: string }> = {
  plan: {
    title: "Plan review",
    approve: "Approve plan",
    reject: "Reject",
    help: "Approving creates the tasks and GitHub issues.",
  },
  merge: {
    title: "Merge decision",
    approve: "Merge",
    reject: "Reject and cancel",
    help: "The merge policy will not merge this risk tier on its own. Rejecting cancels the task.",
  },
  escalation: {
    title: "Needs a human",
    approve: "Retry",
    reject: "Cancel task",
    help: "An agent got stuck or ran out of attempts.",
  },
};

export default function Approvals() {
  const { projects } = useProject();
  const { data: approvals, error } = useApi<Approval[]>("/approvals");
  const name = (id: number) => projects.find((p) => p.id === id)?.name ?? `project ${id}`;

  return (
    <>
      <PageHeader title="Approvals" subtitle="Everything waiting for a human decision, across all projects." />
      <ErrorNote error={error} />
      {!approvals ? (
        <Card>
          <Empty>Loading…</Empty>
        </Card>
      ) : approvals.length === 0 ? (
        <Card>
          <Empty>Inbox zero. Nothing needs you right now.</Empty>
        </Card>
      ) : (
        <div className="flex flex-col gap-3">
          {approvals.map((a) => {
            const k = KIND[a.kind] ?? KIND.escalation;
            return (
              <Card key={a.id}>
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0 flex-1">
                    <div className="mb-1 flex flex-wrap items-center gap-2 text-sm">
                      <Badge tone={a.kind === "escalation" ? "warn" : "info"}>{k.title}</Badge>
                      <span className="text-muted">{name(a.project_id)}</span>
                      {a.task_id && <TextLink href={`/tasks/${a.task_id}`}>task #{a.task_id}</TextLink>}
                      {a.spec_id && <TextLink href={`/specs/${a.spec_id}`}>spec #{a.spec_id}</TextLink>}
                      <span className="text-xs text-muted">{ago(a.created_at)}</span>
                    </div>
                    <p className="text-sm break-words whitespace-pre-wrap">{a.reason}</p>
                    <p className="mt-1 text-xs text-muted">{k.help}</p>
                  </div>
                  <div className="flex gap-2">
                    <ActionButton
                      variant="primary"
                      action={() => post(`/approvals/${a.id}/decide`, { approve: true })}
                    >
                      {k.approve}
                    </ActionButton>
                    <ActionButton
                      variant="secondary"
                      confirm={`${k.reject}?`}
                      action={() => post(`/approvals/${a.id}/decide`, { approve: false })}
                    >
                      {k.reject}
                    </ActionButton>
                  </div>
                </div>
              </Card>
            );
          })}
        </div>
      )}
    </>
  );
}
