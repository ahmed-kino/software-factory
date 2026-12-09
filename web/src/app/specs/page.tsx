"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import {
  Button,
  Card,
  Empty,
  ErrorNote,
  Field,
  NeedProject,
  PageHeader,
  StateBadge,
  inputClass,
} from "@/components/ui";
import { post, useApi, type Spec } from "@/lib/api";
import { ago } from "@/lib/format";
import { useProject } from "@/lib/project";

export default function Specs() {
  const { project, loading } = useProject();
  const { data: specs, error } = useApi<Spec[]>(project ? `/projects/${project.id}/specs` : null);
  const [showNew, setShowNew] = useState(false);

  if (!loading && !project) {
    return (
      <>
        <PageHeader title="Specs" />
        <NeedProject />
      </>
    );
  }

  return (
    <>
      <PageHeader
        title="Specs"
        subtitle="Write what you want built. The Planner turns it into tasks for you to approve."
        actions={
          <Button variant="primary" onClick={() => setShowNew((v) => !v)}>
            {showNew ? "Close" : "New spec"}
          </Button>
        }
      />
      {showNew && project && <NewSpec projectId={project.id} />}
      <ErrorNote error={error} />
      <Card>
        {!specs ? (
          <Empty>Loading…</Empty>
        ) : specs.length === 0 ? (
          <Empty>No specs yet.</Empty>
        ) : (
          <ul className="-my-2 divide-y divide-border">
            {specs.map((s) => (
              <li key={s.id}>
                <Link
                  href={`/specs/${s.id}`}
                  className="flex items-center justify-between gap-3 py-2.5 text-sm hover:text-accent"
                >
                  <span className="min-w-0 truncate">
                    <span className="text-muted">#{s.id}</span> <span className="font-medium">{s.title}</span>
                  </span>
                  <span className="flex shrink-0 items-center gap-2">
                    {s.plan && <span className="text-xs text-muted">{s.plan.tasks.length} tasks</span>}
                    <StateBadge state={s.state} />
                    <span className="w-16 text-right text-xs text-muted">{ago(s.created_at)}</span>
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </>
  );
}

function NewSpec({ projectId }: { projectId: number }) {
  const router = useRouter();
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function submit(plan: boolean) {
    setBusy(true);
    setError(null);
    try {
      const spec = await post<Spec>(`/projects/${projectId}/specs`, { title, body });
      if (plan) await post(`/specs/${spec.id}/plan`);
      router.push(`/specs/${spec.id}`);
    } catch (e) {
      setError(e);
      setBusy(false);
    }
  }

  return (
    <Card title="New spec" className="mb-4">
      <form
        className="flex flex-col gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          void submit(true);
        }}
      >
        <Field label="Title">
          <input required className={inputClass} value={title} onChange={(e) => setTitle(e.target.value)} />
        </Field>
        <Field
          label="Spec"
          hint="Goal, users, behaviour, constraints, and what is out of scope. Spec quality decides output quality."
        >
          <textarea
            required
            rows={12}
            className={`${inputClass} font-mono`}
            value={body}
            onChange={(e) => setBody(e.target.value)}
          />
        </Field>
        <div className="flex flex-wrap gap-2">
          <Button variant="primary" type="submit" disabled={busy}>
            Save and plan
          </Button>
          <Button type="button" disabled={busy || !title || !body} onClick={() => void submit(false)}>
            Save as draft
          </Button>
        </div>
        <ErrorNote error={error} />
      </form>
    </Card>
  );
}
