"use client";

import useSWR, { mutate, type SWRConfiguration } from "swr";

// Shapes returned by the Python API (factory/src/factory/api/app.py).

export type TaskState =
  | "draft"
  | "ready"
  | "building"
  | "in_review"
  | "changes_requested"
  | "merging"
  | "merged"
  | "verified"
  | "failed"
  | "needs_human"
  | "cancelled";

export interface Project {
  id: number;
  name: string;
  repo: string;
  default_branch: string;
  local_path: string | null;
  settings: Record<string, unknown>;
  paused: boolean;
}

export interface PlannedTask {
  key: string;
  title: string;
  body: string;
  acceptance: string[];
  type: string;
  priority: number;
  risk_hint: string;
  depends_on: string[];
}

export interface Spec {
  id: number;
  project_id: number;
  title: string;
  body: string;
  state: "draft" | "planning" | "planned" | "approved" | "done";
  plan: { summary: string; tasks: PlannedTask[] } | null;
  created_at: string;
}

export interface Task {
  id: number;
  project_id: number;
  spec_id: number | null;
  title: string;
  body: string;
  acceptance: string[];
  type: string;
  priority: number;
  risk: "low" | "medium" | "high";
  state: TaskState;
  issue_number: number | null;
  branch: string | null;
  fix_attempts: number;
  build_attempts: number;
  created_at: string;
  updated_at: string;
}

export interface Transition {
  from_state: string;
  to_state: string;
  reason: string;
  actor: string;
  at: string;
}

export interface PullRequest {
  id: number;
  task_id: number | null;
  number: number;
  head_sha: string | null;
  ci_state: string;
  review_verdict: string | null;
  preview_verified: boolean | null;
  merged: boolean;
  changed_files: string[];
}

export interface Run {
  id: number;
  project_id: number;
  task_id: number | null;
  agent: string;
  harness: string;
  model: string | null;
  prompt_version: string;
  status: "running" | "succeeded" | "failed";
  error: string | null;
  output: Record<string, unknown> | null;
  cost_usd: number;
  input_tokens: number;
  output_tokens: number;
  started_at: string;
  finished_at: string | null;
}

export interface RunEvent {
  id: number;
  kind: string;
  data: Record<string, unknown>;
  at: string;
}

export interface Approval {
  id: number;
  project_id: number;
  task_id: number | null;
  spec_id: number | null;
  kind: "plan" | "merge" | "escalation";
  reason: string;
  state: string;
  decided_by: string | null;
  created_at: string;
}

export interface Metrics {
  tasks_by_state: Record<string, number>;
  prs_merged: number;
  autonomous_rate: number | null;
  runs_by_status: Record<string, number>;
  cost_total_usd: number;
  cost_today_usd: number;
  kill_switch: boolean;
}

export interface Health {
  ok: boolean;
  kill_switch: boolean;
  harnesses: string[];
  github: { connected: boolean; login: string | null };
}

export interface GhAccount {
  login: string;
  active: boolean;
  state: string;
  scopes: string[];
  git_protocol: string | null;
  token_source: string | null;
}

export interface GitHubAuth {
  connected: boolean;
  login: string | null;
  gh_installed: boolean;
  accounts: GhAccount[];
  error: string | null;
  missing_scopes: string[];
  login_flow: {
    status: "idle" | "starting" | "waiting" | "done" | "failed" | "cancelled";
    code: string | null;
    url: string | null;
    error: string | null;
  };
}

export const API_BASE = "/api/factory";

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

async function parse<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      if (typeof body.detail === "string") {
        detail = body.detail;
      } else if (Array.isArray(body.detail)) {
        // FastAPI validation errors: [{loc: ["body", "title"], msg: "Field required"}, ...]
        detail = body.detail
          .map((d: { loc?: unknown[]; msg?: string }) =>
            `${(d.loc ?? []).filter((x) => x !== "body").join(".")}: ${d.msg ?? "invalid"}`,
          )
          .join("; ");
      } else {
        detail = JSON.stringify(body.detail ?? body);
      }
    } catch {
      /* keep statusText */
    }
    throw new ApiError(res.status, detail);
  }
  return res.json() as Promise<T>;
}

export async function fetcher<T>(path: string): Promise<T> {
  return parse<T>(await fetch(`${API_BASE}${path}`, { cache: "no-store" }));
}

export async function post<T = unknown>(path: string, body?: unknown): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const out = await parse<T>(res);
  // Everything on screen is live data: refresh all cached queries after a mutation.
  await mutate(() => true);
  return out;
}

// Polling budget: page data every 5s, only while the tab is visible (SWR default), and keep
// showing the last good data during refreshes and errors so nothing on screen flickers.
export const LIVE: SWRConfiguration = {
  refreshInterval: 5000,
  dedupingInterval: 2000,
  keepPreviousData: true,
  errorRetryCount: 3,
};
export const SLOW: SWRConfiguration = { ...LIVE, refreshInterval: 30000 };

export function useApi<T>(path: string | null, config: SWRConfiguration = LIVE) {
  return useSWR<T, ApiError>(path, fetcher, config);
}
