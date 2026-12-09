"use client";

import { RunsTable } from "@/components/runs-table";
import { Terminal } from "@/components/terminal";
import {
  ActionButton,
  Badge,
  Card,
  Empty,
  ErrorNote,
  PageHeader,
  RiskBadge,
  StateBadge,
  TextLink,
} from "@/components/ui";
import { post, useApi, type PullRequest, type Run, type Task, type Transition } from "@/lib/api";
import { ago, label } from "@/lib/format";
import { useProject } from "@/lib/project";

const RETRYABLE = new Set(["failed", "needs_human"]);
const CANCELLABLE = new Set(["draft", "ready", "failed", "needs_human"]);

export function TaskDetail({ id }: { id: number }) {
  const { data: task, error } = useApi<Task>(`/tasks/${id}`);
  const { data: history } = useApi<Transition[]>(`/tasks/${id}/history`);
  const { data: prs } = useApi<PullRequest[]>(`/tasks/${id}/prs`);
  const { data: runs } = useApi<Run[]>(`/runs?task_id=${id}`);
  const { projects } = useProject();
  const repo = projects.find((p) => p.id === task?.project_id)?.repo;

  if (error) return <ErrorNote error={error} />;
  if (!task) return <Empty>Loading…</Empty>;

  return (
    <>
      <PageHeader
        title={
          <span>
            <span className="text-muted">#{task.id}</span> {task.title}
          </span>
        }
        subtitle={
          <span className="flex flex-wrap items-center gap-1.5">
            <StateBadge state={task.state} />
            <Badge tone={task.type === "bug" ? "bad" : "neutral"}>{task.type}</Badge>
            <Badge>P{task.priority}</Badge>
            <RiskBadge risk={task.risk} />
            {task.spec_id && <TextLink href={`/specs/${task.spec_id}`}>spec #{task.spec_id}</TextLink>}
            {task.issue_number && repo && (
              <a
                className="text-accent hover:underline"
                href={`https://github.com/${repo}/issues/${task.issue_number}`}
                target="_blank"
                rel="noreferrer"
              >
                issue #{task.issue_number}
              </a>
            )}
          </span>
        }
        actions={
          <>
            {RETRYABLE.has(task.state) && (
              <ActionButton variant="primary" action={() => post(`/tasks/${id}/retry`)}>
                Retry
              </ActionButton>
            )}
            {CANCELLABLE.has(task.state) && (
              <ActionButton
                variant="danger"
                confirm="Cancel this task? It will not be built."
                action={() => post(`/tasks/${id}/cancel`)}
              >
                Cancel
              </ActionButton>
            )}
          </>
        }
      />
      {runs
        ?.filter((r) => r.status === "running")
        .map((r) => (
          <div key={r.id} className="mb-4">
            <Terminal runId={r.id} title={`${r.agent} is working · run #${r.id}`} height="h-[26rem]" />
          </div>
        ))}

      <div className="grid gap-4 lg:grid-cols-3">
        <div className="flex flex-col gap-4 lg:col-span-2">
          <Card title="Description">
            {task.body ? (
              <p className="whitespace-pre-wrap text-sm">{task.body}</p>
            ) : (
              <p className="text-sm text-muted">No description.</p>
            )}
            {task.acceptance.length > 0 && (
              <>
                <h3 className="mt-4 mb-1.5 text-sm font-semibold">Acceptance criteria</h3>
                <ul className="list-disc space-y-0.5 pl-5 text-sm">
                  {task.acceptance.map((c, i) => (
                    <li key={i}>{c}</li>
                  ))}
                </ul>
              </>
            )}
          </Card>

          <Card title="Pull requests">
            {!prs || prs.length === 0 ? (
              <Empty>No PR yet.</Empty>
            ) : (
              <ul className="divide-y divide-border">
                {prs.map((pr) => (
                  <li key={pr.id} className="py-2 text-sm">
                    <div className="flex flex-wrap items-center gap-2">
                      {repo ? (
                        <a
                          className="font-medium text-accent hover:underline"
                          href={`https://github.com/${repo}/pull/${pr.number}`}
                          target="_blank"
                          rel="noreferrer"
                        >
                          PR #{pr.number}
                        </a>
                      ) : (
                        <span className="font-medium">PR #{pr.number}</span>
                      )}
                      <span className="text-muted">CI</span> <StateBadge state={pr.ci_state} />
                      <span className="text-muted">review</span>
                      {pr.review_verdict ? (
                        <Badge tone={pr.review_verdict === "approve" ? "ok" : "warn"}>
                          {pr.review_verdict}
                        </Badge>
                      ) : (
                        <Badge>pending</Badge>
                      )}
                      {pr.preview_verified != null && (
                        <Badge tone={pr.preview_verified ? "ok" : "bad"}>
                          preview {pr.preview_verified ? "ok" : "failed"}
                        </Badge>
                      )}
                      {pr.merged && <Badge tone="ok">merged</Badge>}
                    </div>
                    <div className="mt-1 font-mono text-xs text-muted">
                      {pr.head_sha?.slice(0, 10)} · {pr.changed_files.length} file(s)
                    </div>
                    {pr.changed_files.length > 0 && (
                      <details className="mt-1">
                        <summary className="cursor-pointer text-xs text-muted">Changed files</summary>
                        <ul className="mt-1 font-mono text-xs">
                          {pr.changed_files.map((f) => (
                            <li key={f}>{f}</li>
                          ))}
                        </ul>
                      </details>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </Card>

          <Card title="Agent runs">
            <RunsTable runs={runs} />
          </Card>
        </div>

        <div className="flex flex-col gap-4">
          <Card title="Details">
            <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1.5 text-sm">
              <dt className="text-muted">Branch</dt>
              <dd className="truncate font-mono text-xs">{task.branch ?? "—"}</dd>
              <dt className="text-muted">Build attempts</dt>
              <dd>{task.build_attempts}</dd>
              <dt className="text-muted">Fix attempts</dt>
              <dd>{task.fix_attempts}</dd>
              <dt className="text-muted">Created</dt>
              <dd>{ago(task.created_at)}</dd>
              <dt className="text-muted">Updated</dt>
              <dd>{ago(task.updated_at)}</dd>
            </dl>
          </Card>
          <Card title="History">
            {!history || history.length === 0 ? (
              <Empty>No transitions yet.</Empty>
            ) : (
              <ol className="relative space-y-3 border-l border-border pl-4">
                {history.map((h, i) => (
                  <li key={i} className="text-sm">
                    <span className="absolute -left-[5px] mt-1.5 h-2.5 w-2.5 rounded-full border border-border bg-surface" />
                    <div className="flex flex-wrap items-center gap-1">
                      <StateBadge state={h.to_state} />
                      <span className="text-xs text-muted">
                        from {label(h.from_state)} · {h.actor} · {ago(h.at)}
                      </span>
                    </div>
                    {h.reason && <p className="mt-0.5 text-xs break-words text-muted">{h.reason}</p>}
                  </li>
                ))}
              </ol>
            )}
          </Card>
        </div>
      </div>
    </>
  );
}
