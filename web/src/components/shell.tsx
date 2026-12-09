"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState, type ReactNode } from "react";

import { SLOW, post, useApi, type Approval, type Health } from "@/lib/api";
import { useProject } from "@/lib/project";

const NAV = [
  { href: "/", label: "Overview" },
  { href: "/board", label: "Board" },
  { href: "/specs", label: "Specs" },
  { href: "/approvals", label: "Approvals" },
  { href: "/runs", label: "Runs" },
  { href: "/projects", label: "Projects" },
  { href: "/settings", label: "Settings" },
];

function active(path: string, href: string) {
  return href === "/" ? path === "/" : path === href || path.startsWith(`${href}/`);
}

export function Shell({ children }: { children: ReactNode }) {
  const path = usePathname();
  const [open, setOpen] = useState(false);
  const { data: health, error: healthError } = useApi<Health>("/health", SLOW);
  const { data: approvals } = useApi<Approval[]>("/approvals", { ...SLOW, refreshInterval: 10000 });
  const { projects, project, setProjectId } = useProject();
  const pending = approvals?.length ?? 0;
  const bare = path.endsWith("/live"); // pop-out windows: content only

  const nav = (
    <nav className="flex flex-col gap-0.5">
      {NAV.map((item) => (
        <Link
          key={item.href}
          href={item.href}
          onClick={() => setOpen(false)}
          className={`flex items-center justify-between rounded-md px-2.5 py-1.5 text-sm ${
            active(path, item.href)
              ? "bg-surface-2 font-medium text-text"
              : "text-muted hover:bg-surface-2 hover:text-text"
          }`}
        >
          {item.label}
          {item.href === "/approvals" && pending > 0 && (
            <span className="rounded-full bg-warn-bg px-1.5 text-xs font-semibold text-warn">
              {pending}
            </span>
          )}
        </Link>
      ))}
    </nav>
  );

  if (bare) return <>{children}</>;

  return (
    <div className="flex min-h-screen flex-col md:flex-row">
      <aside
        className={`border-border bg-surface md:sticky md:top-0 md:flex md:h-screen md:w-56 md:flex-col md:border-r ${
          open ? "flex flex-col border-b" : "hidden"
        }`}
      >
        <div className="hidden px-4 py-4 md:block">
          <Link href="/" className="text-sm font-semibold tracking-tight">
            Software Factory
          </Link>
        </div>
        <div className="px-3 py-3 md:py-0">
          {projects.length > 0 && (
            <select
              aria-label="Project"
              className="mb-3 w-full rounded-md border border-border bg-surface px-2 py-1.5 text-sm"
              value={project?.id ?? ""}
              onChange={(e) => setProjectId(Number(e.target.value))}
            >
              {projects.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          )}
          {nav}
        </div>
        <div className="mt-auto hidden border-t border-border px-4 py-3 text-xs text-muted md:block">
          {healthError ? (
            <span className="text-bad">API offline</span>
          ) : health ? (
            <div className="flex flex-col gap-0.5">
              <span>API ok · {health.harnesses.join(", ")}</span>
              <Link href="/settings" className="hover:text-accent">
                {health.github.connected ? (
                  <>GitHub: {health.github.login ?? "connected"}</>
                ) : (
                  <span className="text-warn">GitHub: dry run (not logged in)</span>
                )}
              </Link>
            </div>
          ) : (
            "Connecting…"
          )}
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex items-center justify-between gap-3 border-b border-border bg-surface px-4 py-2.5">
          <div className="flex items-center gap-3">
            <button
              className="rounded-md border border-border px-2 py-1 text-sm md:hidden"
              onClick={() => setOpen((v) => !v)}
              aria-expanded={open}
            >
              Menu
            </button>
            <span className="text-sm font-semibold md:hidden">Software Factory</span>
            {project && (
              <span className="hidden truncate text-sm text-muted md:inline">
                {project.repo}
                {project.paused && " · paused"}
              </span>
            )}
          </div>
          <KillSwitch on={health?.kill_switch ?? false} disabled={!health} />
        </header>
        {health?.kill_switch && (
          <div className="border-b border-bad/30 bg-bad-bg px-4 py-2 text-sm text-bad">
            Kill switch is on. No agent work will start until it is turned off.
          </div>
        )}
        {healthError && (
          <div className="border-b border-bad/30 bg-bad-bg px-4 py-2 text-sm text-bad">
            {healthError.message}
          </div>
        )}
        <main className="mx-auto w-full max-w-6xl flex-1 px-4 py-6">{children}</main>
      </div>
    </div>
  );
}

function KillSwitch({ on, disabled }: { on: boolean; disabled: boolean }) {
  const [busy, setBusy] = useState(false);
  return (
    <button
      disabled={disabled || busy}
      onClick={async () => {
        const msg = on
          ? "Turn the kill switch off and let agents work again?"
          : "Stop all agent work? Running jobs finish their current step; no new jobs start.";
        if (!window.confirm(msg)) return;
        setBusy(true);
        try {
          await post("/control/kill-switch", { enabled: !on });
        } finally {
          setBusy(false);
        }
      }}
      className={`rounded-md px-3 py-1.5 text-sm font-medium disabled:opacity-50 ${
        on ? "bg-bad text-white dark:text-bg" : "border border-border bg-surface hover:bg-surface-2"
      }`}
    >
      {on ? "Kill switch ON" : "Kill switch"}
    </button>
  );
}
