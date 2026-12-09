"use client";

import { useRef, useState } from "react";

import {
  ActionButton,
  Badge,
  Button,
  Card,
  Empty,
  ErrorNote,
  Field,
  PageHeader,
  inputClass,
} from "@/components/ui";
import { ApiError, fetcher, post, type Project } from "@/lib/api";
import { useProject } from "@/lib/project";

interface RepoLookup {
  repo: string;
  name: string;
  default_branch: string;
  private: boolean | null;
  description: string | null;
  found: boolean;
  suggested_local_path: string;
  local_path_exists: boolean;
}

// Loose client-side check so we only call the API for things that look like a repo.
const LOOKS_LIKE_REPO =
  /^(?:(?:https?:\/\/)?(?:www\.)?github\.com\/|(?:ssh:\/\/)?git@github\.com[:/])?[\w.-]+\/[\w.-]+/;

export default function Projects() {
  const { projects, loading, error, project: current, setProjectId } = useProject();
  // null = user has not toggled it: open automatically when there are no projects yet.
  const [showNew, setShowNew] = useState<boolean | null>(null);
  const open = showNew ?? (!loading && projects.length === 0);

  return (
    <>
      <PageHeader
        title="Projects"
        subtitle="Target repositories the factory works on."
        actions={
          <Button variant="primary" onClick={() => setShowNew(!open)}>
            {open ? "Close" : "Add project"}
          </Button>
        }
      />
      <ErrorNote error={error} />
      {open && (
        <NewProject
          onCreated={(p) => {
            setProjectId(p.id);
            setShowNew(false);
          }}
        />
      )}
      <Card>
        {loading ? (
          <Empty>{error ? "Waiting for the API…" : "Loading…"}</Empty>
        ) : projects.length === 0 ? (
          <Empty>No projects yet.</Empty>
        ) : (
          <ul className="-my-2 divide-y divide-border">
            {projects.map((p) => (
              <li key={p.id} className="flex flex-wrap items-center justify-between gap-3 py-3 text-sm">
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <span className="font-medium">{p.name}</span>
                    {p.id === current?.id && <Badge tone="info">selected</Badge>}
                    {p.paused && <Badge tone="warn">paused</Badge>}
                  </div>
                  <a
                    className="text-muted hover:text-accent hover:underline"
                    href={`https://github.com/${p.repo}`}
                    target="_blank"
                    rel="noreferrer"
                  >
                    {p.repo}
                  </a>
                  <span className="text-muted"> · {p.default_branch}</span>
                  <div className="truncate font-mono text-xs text-muted">{p.local_path ?? "no local clone"}</div>
                </div>
                <div className="flex gap-2">
                  {p.id !== current?.id && <Button onClick={() => setProjectId(p.id)}>Select</Button>}
                  <ActionButton
                    action={() => post(`/projects/${p.id}/pause`, { enabled: !p.paused })}
                    confirm={p.paused ? undefined : "Pause this project? The scheduler stops starting new work."}
                  >
                    {p.paused ? "Resume" : "Pause"}
                  </ActionButton>
                </div>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </>
  );
}

type LookupState =
  | { status: "idle" }
  | { status: "looking" }
  | { status: "done"; info: RepoLookup }
  | { status: "error"; message: string };

function NewProject({ onCreated }: { onCreated: (p: Project) => void }) {
  const [repoInput, setRepoInput] = useState("");
  const [lookup, setLookup] = useState<LookupState>({ status: "idle" });
  const [name, setName] = useState("");
  const [branch, setBranch] = useState("main");
  // Fields the user typed into themselves are never overwritten by autofill.
  const touched = useRef({ name: false, branch: false });
  const [mode, setMode] = useState<"clone" | "existing">("clone");
  const [path, setPath] = useState("");
  const [settings, setSettings] = useState("{}");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const seq = useRef(0);

  function onRepoChange(value: string) {
    setRepoInput(value);
    if (timer.current) clearTimeout(timer.current);
    if (!LOOKS_LIKE_REPO.test(value.trim())) {
      setLookup({ status: "idle" });
      return;
    }
    setLookup({ status: "looking" });
    const mine = ++seq.current;
    timer.current = setTimeout(async () => {
      try {
        const info = await fetcher<RepoLookup>(`/github/lookup?url=${encodeURIComponent(value.trim())}`);
        if (mine !== seq.current) return; // a newer keystroke won
        setLookup({ status: "done", info });
        if (!touched.current.name) setName(info.name);
        if (!touched.current.branch) setBranch(info.default_branch);
      } catch (e) {
        if (mine !== seq.current) return;
        setLookup({ status: "error", message: e instanceof ApiError ? e.message : String(e) });
      }
    }, 400);
  }

  const info = lookup.status === "done" ? lookup.info : null;

  return (
    <Card title="Add project" className="mb-4">
      <form
        className="flex flex-col gap-4"
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          setError(null);
          try {
            const parsed = JSON.parse(settings || "{}");
            const p = await post<Project>("/projects", {
              name: name.trim(),
              repo: info?.repo ?? repoInput.trim(),
              default_branch: branch.trim() || "main",
              local_path: mode === "existing" ? path.trim() || null : null,
              clone: mode === "clone",
              settings: parsed,
            });
            onCreated(p);
          } catch (err) {
            setError(err instanceof SyntaxError ? new Error(`Settings is not valid JSON: ${err.message}`) : err);
          } finally {
            setBusy(false);
          }
        }}
      >
        <Field label="GitHub repository" hint="Paste a GitHub link, an SSH remote, or owner/name.">
          <input
            required
            autoFocus
            className={inputClass}
            placeholder="https://github.com/owner/repo"
            value={repoInput}
            onChange={(e) => onRepoChange(e.target.value)}
          />
        </Field>
        <RepoStatus state={lookup} />

        <div className="grid gap-3 md:grid-cols-2">
          <Field label="Project name">
            <input
              required
              className={inputClass}
              value={name}
              onChange={(e) => {
                touched.current.name = true;
                setName(e.target.value);
              }}
            />
          </Field>
          <Field label="Default branch">
            <input
              required
              className={inputClass}
              value={branch}
              onChange={(e) => {
                touched.current.branch = true;
                setBranch(e.target.value);
              }}
            />
          </Field>
        </div>

        <fieldset className="flex flex-col gap-2 text-sm">
          <legend className="mb-1 font-medium">Local clone</legend>
          <label className="flex items-start gap-2">
            <input type="radio" className="mt-1" checked={mode === "clone"} onChange={() => setMode("clone")} />
            <span>
              Clone it for me
              {info && (
                <span className="block font-mono text-xs text-muted">
                  {info.suggested_local_path}
                  {info.local_path_exists && " (already cloned, will reuse)"}
                </span>
              )}
            </span>
          </label>
          <label className="flex items-start gap-2">
            <input
              type="radio"
              className="mt-1"
              checked={mode === "existing"}
              onChange={() => setMode("existing")}
            />
            <span>Use an existing clone on this machine</span>
          </label>
          {mode === "existing" && (
            <input
              required
              className={`${inputClass} font-mono`}
              placeholder="/home/me/code/repo"
              value={path}
              onChange={(e) => setPath(e.target.value)}
            />
          )}
        </fieldset>

        <details className="text-sm">
          <summary className="cursor-pointer text-muted">Advanced settings</summary>
          <div className="mt-2">
            <Field
              label="Settings (JSON)"
              hint='Same keys as factory.toml; a factory.toml in the repo is read automatically. E.g. {"auto_merge": {"low": true}}'
            >
              <textarea
                rows={4}
                className={`${inputClass} font-mono`}
                value={settings}
                onChange={(e) => setSettings(e.target.value)}
              />
            </Field>
          </div>
        </details>

        <div className="flex items-center gap-3">
          <Button variant="primary" type="submit" disabled={busy || lookup.status === "looking"}>
            {busy ? (mode === "clone" ? "Cloning…" : "Adding…") : "Add project"}
          </Button>
          {mode === "clone" && (
            <span className="text-xs text-muted">Cloning uses this machine&apos;s git credentials.</span>
          )}
        </div>
        <ErrorNote error={error} />
      </form>
    </Card>
  );
}

function RepoStatus({ state }: { state: LookupState }) {
  if (state.status === "idle") return null;
  if (state.status === "looking") return <p className="-mt-2 text-xs text-muted">Looking up repository…</p>;
  if (state.status === "error") return <p className="-mt-2 text-xs text-bad">{state.message}</p>;
  const { info } = state;
  if (!info.found) {
    return (
      <p className="-mt-2 text-xs text-warn">
        {info.repo}: not visible on GitHub (private repo with no GitHub login in Settings, or a typo). Using defaults.
      </p>
    );
  }
  return (
    <div className="-mt-2 flex flex-wrap items-center gap-1.5 text-xs text-muted">
      <Badge tone="ok">found</Badge>
      <span className="font-medium text-text">{info.repo}</span>
      {info.private != null && <Badge>{info.private ? "private" : "public"}</Badge>}
      <span>default branch {info.default_branch}</span>
      {info.description && <span className="truncate">· {info.description}</span>}
    </div>
  );
}
