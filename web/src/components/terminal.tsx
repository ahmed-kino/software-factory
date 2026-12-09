"use client";

import { useEffect, useLayoutEffect, useRef, useState } from "react";

import { API_BASE, type RunEvent } from "@/lib/api";
import { usd } from "@/lib/format";

/** Live run events: Server-Sent Events from GET /runs/{id}/events?follow=true, via the Next proxy. */
export function useRunEvents(id: number): { events: RunEvent[]; live: boolean } {
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [live, setLive] = useState(false);

  useEffect(() => {
    const es = new EventSource(`${API_BASE}/runs/${id}/events?follow=true`);
    es.onopen = () => setLive(true);
    es.onmessage = (msg) => {
      const ev = JSON.parse(msg.data) as RunEvent;
      setEvents((prev) => (prev.some((p) => p.id === ev.id) ? prev : [...prev, ev]));
    };
    es.addEventListener("end", () => {
      setLive(false);
      es.close();
    });
    es.onerror = () => {
      setLive(false);
      es.close();
    };
    return () => es.close();
  }, [id]);

  return { events, live };
}

/**
 * Terminal-style view of an agent run, streamed live. Read-only: it shows what the agent does,
 * it is not a shell.
 */
export function Terminal({
  runId,
  title,
  height = "h-[32rem]",
  popOut = true,
}: {
  runId: number;
  title?: string;
  height?: string;
  popOut?: boolean;
}) {
  const { events, live } = useRunEvents(runId);
  const box = useRef<HTMLDivElement>(null);
  const stick = useRef(true); // follow the bottom unless the user scrolled up

  useLayoutEffect(() => {
    const el = box.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  }, [events]);

  return (
    <div className="overflow-hidden rounded-lg border border-neutral-800 bg-[#0d1117] text-[#c9d1d9] shadow-sm">
      <div className="flex items-center justify-between gap-2 border-b border-neutral-800 bg-[#161b22] px-3 py-1.5 text-xs">
        <div className="flex min-w-0 items-center gap-2">
          <span className="flex gap-1">
            <span className="size-2.5 rounded-full bg-[#ff5f56]" />
            <span className="size-2.5 rounded-full bg-[#ffbd2e]" />
            <span className="size-2.5 rounded-full bg-[#27c93f]" />
          </span>
          <span className="truncate text-neutral-400">{title ?? `run #${runId}`}</span>
        </div>
        <div className="flex shrink-0 items-center gap-3">
          {live ? (
            <span className="flex items-center gap-1 text-[#3fb950]">
              <span className="size-1.5 animate-pulse rounded-full bg-[#3fb950]" /> live
            </span>
          ) : (
            <span className="text-neutral-500">ended</span>
          )}
          {popOut && (
            <button
              className="text-neutral-400 hover:text-white"
              title="Open in a separate window"
              onClick={() =>
                window.open(`/runs/${runId}/live`, `run-${runId}`, "popup,width=960,height=700")
              }
            >
              Pop out ↗
            </button>
          )}
        </div>
      </div>
      <div
        ref={box}
        onScroll={(e) => {
          const el = e.currentTarget;
          stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
        }}
        className={`${height} overflow-auto px-3 py-2 font-mono text-[12.5px] leading-relaxed`}
      >
        {events.length === 0 ? (
          <div className="text-neutral-500">{live ? "Waiting for the agent…" : "No output recorded."}</div>
        ) : (
          events.map((e) => <Line key={e.id} e={e} />)
        )}
        {live && <span className="inline-block h-3.5 w-2 animate-pulse bg-neutral-400 align-middle" />}
      </div>
    </div>
  );
}

function str(v: unknown): string {
  return typeof v === "string" ? v : v == null ? "" : JSON.stringify(v);
}

function Line({ e }: { e: RunEvent }) {
  const d = e.data;
  const time = <span className="mr-2 text-neutral-600 select-none">{e.at.slice(11, 19)}</span>;
  switch (e.kind) {
    case "tool":
      return (
        <div className="mt-1.5 break-words whitespace-pre-wrap">
          {time}
          <span className="text-[#3fb950]">❯ </span>
          <span className="text-[#79c0ff]">{str(d.tool)}</span> <span className="text-white">{str(d.msg)}</span>
        </div>
      );
    case "tool_result":
      return <ToolOutput text={str(d.text)} error={Boolean(d.is_error)} />;
    case "text":
      return (
        <div className="mt-1.5 break-words whitespace-pre-wrap text-[#e6edf3]">
          {time}
          {str(d.text)}
        </div>
      );
    case "result":
      return (
        <div className={`mt-2 border-t border-neutral-800 pt-2 ${d.ok ? "text-[#3fb950]" : "text-[#f85149]"}`}>
          {time}
          {d.ok ? "✓ finished" : "✗ failed"}
          {typeof d.cost_usd === "number" && <span className="text-neutral-400"> · {usd(d.cost_usd)}</span>}
        </div>
      );
    case "error":
      return (
        <div className="mt-1.5 break-words whitespace-pre-wrap text-[#f85149]">
          {time}
          {str(d.error)}
        </div>
      );
    default:
      return (
        <div className="break-words whitespace-pre-wrap text-neutral-500">
          {time}
          {str(d.msg ?? d.text ?? d)}
        </div>
      );
  }
}

const PREVIEW_LINES = 8;

function ToolOutput({ text, error }: { text: string; error: boolean }) {
  const [open, setOpen] = useState(false);
  if (!text.trim()) return null;
  const lines = text.split("\n");
  const long = lines.length > PREVIEW_LINES;
  const shown = open || !long ? text : lines.slice(0, PREVIEW_LINES).join("\n");
  return (
    <div
      className={`ml-[4.5rem] border-l border-neutral-800 pl-3 break-words whitespace-pre-wrap ${
        error ? "text-[#f85149]" : "text-neutral-400"
      }`}
    >
      {shown}
      {long && (
        <button className="block text-neutral-500 hover:text-white" onClick={() => setOpen(!open)}>
          {open ? "▴ less" : `▾ ${lines.length - PREVIEW_LINES} more lines`}
        </button>
      )}
    </div>
  );
}
