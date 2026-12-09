"use client";

import Link from "next/link";
import { useState } from "react";

import {
  Badge,
  Button,
  Card,
  ErrorNote,
  Field,
  NeedProject,
  PageHeader,
  RiskBadge,
  inputClass,
} from "@/components/ui";
import { post, useApi, type Task, type TaskState } from "@/lib/api";
import { ago } from "@/lib/format";
import { useProject } from "@/lib/project";

const COLUMNS: { title: string; states: TaskState[] }[] = [
  { title: "Ready", states: ["draft", "ready"] },
  { title: "Building", states: ["building"] },
  { title: "In review", states: ["in_review", "changes_requested", "merging"] },
  { title: "Needs human", states: ["needs_human", "failed"] },
  { title: "Done", states: ["merged", "verified"] },
];

export default function Board() {
  const { project, loading } = useProject();
  const { data: tasks, error } = useApi<Task[]>(project ? `/tasks?project_id=${project.id}` : null);
  const [showNew, setShowNew] = useState(false);

  if (!loading && !project) {
    return (
      <>
        <PageHeader title="Board" />
        <NeedProject />
      </>
    );
  }

  return (
    <>
      <PageHeader
        title="Board"
        subtitle="Every task the factory knows about, by state. Updates live."
        actions={
          <Button variant="primary" onClick={() => setShowNew((v) => !v)}>
            {showNew ? "Close" : "New task"}
          </Button>
        }
      />
      {showNew && project && <NewTask projectId={project.id} onDone={() => setShowNew(false)} />}
      <ErrorNote error={error} />
      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-5">
        {COLUMNS.map((col) => {
          const items = (tasks ?? []).filter((t) => col.states.includes(t.state));
          return (
            <div key={col.title} className="flex min-w-0 flex-col rounded-lg bg-surface-2 p-2">
              <div className="mb-2 flex items-center justify-between px-1 text-xs font-semibold uppercase tracking-wide text-muted">
                {col.title}
                <span className="tabular-nums">{items.length}</span>
              </div>
              <div className="flex flex-col gap-2">
                {items.map((t) => (
                  <TaskCard key={t.id} task={t} />
                ))}
                {items.length === 0 && <p className="px-1 py-3 text-xs text-muted">Empty</p>}
              </div>
            </div>
          );
        })}
      </div>
      {tasks?.some((t) => t.state === "cancelled") && (
        <p className="mt-3 text-xs text-muted">
          {tasks.filter((t) => t.state === "cancelled").length} cancelled task(s) hidden.
        </p>
      )}
    </>
  );
}

function TaskCard({ task: t }: { task: Task }) {
  return (
    <Link
      href={`/tasks/${t.id}`}
      className="block rounded-md border border-border bg-surface p-2.5 text-sm shadow-xs hover:border-accent"
    >
      <div className="mb-1 flex items-center justify-between gap-2 text-xs text-muted">
        <span>#{t.id}</span>
        <span>{ago(t.updated_at)}</span>
      </div>
      <div className="mb-2 font-medium leading-snug">{t.title}</div>
      <div className="flex flex-wrap gap-1">
        <Badge tone={t.type === "bug" ? "bad" : "neutral"}>{t.type}</Badge>
        <Badge>P{t.priority}</Badge>
        <RiskBadge risk={t.risk} />
        {t.state === "changes_requested" && <Badge tone="warn">fixing</Badge>}
        {t.state === "needs_human" && <Badge tone="warn">needs human</Badge>}
        {t.state === "failed" && <Badge tone="bad">failed</Badge>}
        {t.state === "draft" && <Badge>draft</Badge>}
      </div>
    </Link>
  );
}

function NewTask({ projectId, onDone }: { projectId: number; onDone: () => void }) {
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [acceptance, setAcceptance] = useState("");
  const [type, setType] = useState("feature");
  const [priority, setPriority] = useState(2);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  return (
    <Card title="New task" className="mb-4">
      <form
        className="grid gap-3 md:grid-cols-2"
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          setError(null);
          try {
            await post(`/projects/${projectId}/tasks`, {
              title,
              body,
              type,
              priority,
              acceptance: acceptance
                .split("\n")
                .map((s) => s.trim())
                .filter(Boolean),
            });
            onDone();
          } catch (err) {
            setError(err);
          } finally {
            setBusy(false);
          }
        }}
      >
        <div className="md:col-span-2">
          <Field label="Title">
            <input required className={inputClass} value={title} onChange={(e) => setTitle(e.target.value)} />
          </Field>
        </div>
        <Field label="Description">
          <textarea rows={5} className={inputClass} value={body} onChange={(e) => setBody(e.target.value)} />
        </Field>
        <Field label="Acceptance criteria" hint="One per line">
          <textarea
            rows={5}
            className={inputClass}
            value={acceptance}
            onChange={(e) => setAcceptance(e.target.value)}
          />
        </Field>
        <Field label="Type">
          <select className={inputClass} value={type} onChange={(e) => setType(e.target.value)}>
            <option value="feature">feature</option>
            <option value="bug">bug</option>
            <option value="chore">chore</option>
          </select>
        </Field>
        <Field label="Priority" hint="1 = highest. P1/P2 bugs jump the queue.">
          <select className={inputClass} value={priority} onChange={(e) => setPriority(Number(e.target.value))}>
            <option value={1}>1</option>
            <option value={2}>2</option>
            <option value={3}>3</option>
          </select>
        </Field>
        <div className="flex items-center gap-2 md:col-span-2">
          <Button variant="primary" type="submit" disabled={busy}>
            {busy ? "Creating…" : "Create task"}
          </Button>
          <span className="text-xs text-muted">It goes straight to Ready; the scheduler picks it up.</span>
        </div>
        <div className="md:col-span-2">
          <ErrorNote error={error} />
        </div>
      </form>
    </Card>
  );
}
