"use client";

import { useState } from "react";

import { ActionButton, Badge, Button, Card, Empty, ErrorNote, PageHeader } from "@/components/ui";
import { post, useApi, type GitHubAuth } from "@/lib/api";

export default function Settings() {
  return (
    <>
      <PageHeader title="Settings" subtitle="Connections used by the factory on this machine." />
      <GitHubCard />
    </>
  );
}

function GitHubCard() {
  const [polling, setPolling] = useState(false);
  // Poll quickly only while a device login is in progress.
  const { data, error } = useApi<GitHubAuth>("/github/auth", {
    refreshInterval: polling ? 2000 : 30000,
    keepPreviousData: true,
    onSuccess: (d) => setPolling(d.login_flow.status === "starting" || d.login_flow.status === "waiting"),
  });
  const [protocol, setProtocol] = useState<"ssh" | "https">("ssh");

  if (!data) {
    return (
      <Card title="GitHub">
        <ErrorNote error={error} />
        <Empty>{error ? "Waiting for the API…" : "Loading…"}</Empty>
      </Card>
    );
  }

  const flow = data.login_flow;
  const loggingIn = flow.status === "starting" || flow.status === "waiting";

  return (
    <Card
      title="GitHub"
      actions={
        <ActionButton action={() => post("/github/auth/refresh", {})} disabled={!data.gh_installed}>
          Re-check
        </ActionButton>
      }
    >
      <div className="flex flex-col gap-4 text-sm">
        <p className="text-muted">
          The factory uses the GitHub CLI (<code>gh</code>) login on the machine running the API for issues, pull
          requests, reviews and merges. No token is stored by the factory. Git clone and push use the machine&apos;s
          SSH key.
        </p>

        <div className="flex flex-wrap items-center gap-2">
          {data.connected ? (
            <>
              <Badge tone="ok">connected</Badge>
              <span>
                Acting as <span className="font-medium">{data.login ?? "unknown"}</span>
              </span>
            </>
          ) : (
            <>
              <Badge tone="warn">dry run</Badge>
              <span className="text-muted">Not logged in. PRs and issues are simulated in memory.</span>
            </>
          )}
        </div>

        {!data.gh_installed && (
          <div className="rounded-md border border-bad/30 bg-bad-bg px-3 py-2 text-bad">
            <code>gh</code> is not installed on the API machine. Install it from{" "}
            <a className="underline" href="https://cli.github.com" target="_blank" rel="noreferrer">
              cli.github.com
            </a>
            , then press Re-check.
          </div>
        )}

        {data.missing_scopes.length > 0 && (
          <div className="rounded-md border border-warn/30 bg-warn-bg px-3 py-2 text-warn">
            The active account is missing the scope{data.missing_scopes.length > 1 ? "s" : ""}{" "}
            <code>{data.missing_scopes.join(", ")}</code>. Log in again to grant it.
          </div>
        )}

        {data.accounts.length > 0 && (
          <ul className="divide-y divide-border rounded-md border border-border">
            {data.accounts.map((a) => (
              <li key={a.login} className="flex flex-wrap items-center justify-between gap-3 px-3 py-2">
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <span className="font-medium">{a.login}</span>
                    {a.active && <Badge tone="info">active</Badge>}
                    {a.state !== "success" && <Badge tone="bad">{a.state}</Badge>}
                  </div>
                  <div className="text-xs text-muted">
                    scopes: {a.scopes.join(", ") || "none"}
                    {a.git_protocol && <> · git over {a.git_protocol}</>}
                    {a.token_source && <> · stored in {a.token_source}</>}
                  </div>
                </div>
                <div className="flex gap-2">
                  {!a.active && (
                    <ActionButton action={() => post("/github/auth/switch", { login: a.login })}>
                      Use this account
                    </ActionButton>
                  )}
                  <ActionButton
                    action={() => post("/github/auth/logout", { login: a.login })}
                    confirm={`Log ${a.login} out of gh on the API machine? This also affects your own gh use there.`}
                  >
                    Log out
                  </ActionButton>
                </div>
              </li>
            ))}
          </ul>
        )}

        {loggingIn ? (
          <LoginInProgress flow={flow} />
        ) : (
          data.gh_installed && (
            <div className="flex flex-wrap items-center gap-3">
              <ActionButton
                variant="primary"
                action={async () => {
                  await post("/github/auth/login", { git_protocol: protocol });
                  setPolling(true);
                }}
              >
                {data.accounts.length ? "Add another account" : "Log in with GitHub"}
              </ActionButton>
              <label className="flex items-center gap-1.5 text-xs text-muted">
                git over
                <select
                  className="rounded border border-border bg-surface px-1 py-0.5"
                  value={protocol}
                  onChange={(e) => setProtocol(e.target.value as "ssh" | "https")}
                >
                  <option value="ssh">ssh</option>
                  <option value="https">https</option>
                </select>
              </label>
            </div>
          )
        )}

        {flow.status === "failed" && <ErrorNote error={new Error(flow.error ?? "Login failed")} />}
        {flow.status === "done" && <p className="text-ok">Logged in. The factory now uses this account.</p>}
        <ErrorNote error={error} />
      </div>
    </Card>
  );
}

function LoginInProgress({ flow }: { flow: GitHubAuth["login_flow"] }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="flex flex-col gap-3 rounded-md border border-info/30 bg-info-bg px-4 py-3">
      {flow.code ? (
        <>
          <p>
            1. Copy this one-time code:{" "}
            <span className="font-mono text-lg font-semibold tracking-widest">{flow.code}</span>{" "}
            <Button
              className="ml-1"
              onClick={async () => {
                await navigator.clipboard.writeText(flow.code ?? "");
                setCopied(true);
              }}
            >
              {copied ? "Copied" : "Copy"}
            </Button>
          </p>
          <p>
            2. Open{" "}
            <a
              className="font-medium text-accent underline"
              href={flow.url ?? "https://github.com/login/device"}
              target="_blank"
              rel="noreferrer"
            >
              {flow.url ?? "https://github.com/login/device"}
            </a>{" "}
            and paste it.
          </p>
          <p className="text-xs text-muted">This page updates by itself when GitHub confirms. The code expires in 15 minutes.</p>
        </>
      ) : (
        <p>Starting gh login…</p>
      )}
      <div>
        <ActionButton action={() => post("/github/auth/login/cancel", {})}>Cancel</ActionButton>
      </div>
    </div>
  );
}
