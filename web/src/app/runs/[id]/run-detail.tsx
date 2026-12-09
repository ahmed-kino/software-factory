"use client";

import { Card, Empty, ErrorNote, PageHeader, StateBadge, TextLink } from "@/components/ui";
import { Terminal } from "@/components/terminal";
import { useApi, type Run } from "@/lib/api";
import { duration, usd } from "@/lib/format";

export function RunDetail({ id }: { id: number }) {
  const { data: run, error } = useApi<Run>(`/runs/${id}`);

  if (error) return <ErrorNote error={error} />;
  if (!run) return <Empty>Loading…</Empty>;

  return (
    <>
      <PageHeader
        title={
          <span>
            Run <span className="text-muted">#{run.id}</span> · {run.agent}
          </span>
        }
        subtitle={
          <span className="flex flex-wrap items-center gap-2">
            <StateBadge state={run.status} />
            {run.task_id && <TextLink href={`/tasks/${run.task_id}`}>task #{run.task_id}</TextLink>}
            {run.status === "running" && <span className="text-xs text-info">● live</span>}
          </span>
        }
      />
      <div className="grid gap-4 lg:grid-cols-3">
        <div className="flex flex-col gap-4 lg:col-span-2">
          {run.error && (
            <Card title="Error">
              <pre className="max-h-80 overflow-auto font-mono text-xs whitespace-pre-wrap text-bad">{run.error}</pre>
            </Card>
          )}
          <Terminal runId={id} title={`${run.agent} · ${run.harness} · ${run.model ?? ""}`} />
          <Card title="Structured output">
            {run.output ? (
              <pre className="max-h-[32rem] overflow-auto font-mono text-xs whitespace-pre-wrap">
                {JSON.stringify(run.output, null, 2)}
              </pre>
            ) : (
              <Empty>{run.status === "running" ? "Not finished yet." : "None."}</Empty>
            )}
          </Card>
        </div>
        <Card title="Details">
          <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1.5 text-sm">
            <dt className="text-muted">Harness</dt>
            <dd>{run.harness}</dd>
            <dt className="text-muted">Model</dt>
            <dd className="break-all">{run.model ?? "—"}</dd>
            <dt className="text-muted">Prompt version</dt>
            <dd className="font-mono text-xs">{run.prompt_version}</dd>
            <dt className="text-muted">Cost</dt>
            <dd className="tabular-nums">{usd(run.cost_usd)}</dd>
            <dt className="text-muted">Tokens in / out</dt>
            <dd className="tabular-nums">
              {run.input_tokens.toLocaleString()} / {run.output_tokens.toLocaleString()}
            </dd>
            <dt className="text-muted">Duration</dt>
            <dd>{duration(run.started_at, run.finished_at)}</dd>
          </dl>
        </Card>
      </div>
    </>
  );
}
