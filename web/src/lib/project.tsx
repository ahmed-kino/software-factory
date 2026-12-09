"use client";

import { createContext, useContext, useMemo, useSyncExternalStore, type ReactNode } from "react";

import { SLOW, useApi, type Project } from "@/lib/api";

const KEY = "factory.projectId";

interface ProjectCtx {
  projects: Project[];
  project: Project | null;
  setProjectId: (id: number) => void;
  /** True until the first successful /projects response. Never flips back. */
  loading: boolean;
  error: Error | undefined;
}

const Ctx = createContext<ProjectCtx | null>(null);

// The selected project lives in localStorage (a per-browser convenience), exposed as an
// external store so server render and hydration agree (server snapshot = null).
const listeners = new Set<() => void>();
let memory: number | null = null; // fallback when storage is unavailable

function readStored(): number | null {
  try {
    const v = window.localStorage.getItem(KEY);
    return v ? Number(v) : memory;
  } catch {
    return memory;
  }
}

function writeStored(id: number) {
  memory = id;
  try {
    window.localStorage.setItem(KEY, String(id));
  } catch {
    /* storage unavailable: selection lasts for this tab only */
  }
  listeners.forEach((l) => l());
}

function subscribe(cb: () => void) {
  listeners.add(cb);
  window.addEventListener("storage", cb);
  return () => {
    listeners.delete(cb);
    window.removeEventListener("storage", cb);
  };
}

export function ProjectProvider({ children }: { children: ReactNode }) {
  const { data, error } = useApi<Project[]>("/projects", SLOW);
  const selected = useSyncExternalStore(subscribe, readStored, () => null);

  const value = useMemo<ProjectCtx>(() => {
    const projects = data ?? [];
    const project = projects.find((p) => p.id === selected) ?? projects[0] ?? null;
    return {
      projects,
      project,
      loading: data === undefined,
      error,
      setProjectId: writeStored,
    };
  }, [data, selected, error]);

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useProject(): ProjectCtx {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useProject must be used inside ProjectProvider");
  return ctx;
}
