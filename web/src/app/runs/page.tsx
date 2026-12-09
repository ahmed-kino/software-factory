"use client";

import { RunsTable } from "@/components/runs-table";
import { Card, ErrorNote, PageHeader } from "@/components/ui";
import { useApi, type Run } from "@/lib/api";

export default function Runs() {
  const { data: runs, error } = useApi<Run[]>("/runs?limit=200");
  return (
    <>
      <PageHeader title="Agent runs" subtitle="Every harness invocation, newest first. Click one for its live log." />
      <ErrorNote error={error} />
      <Card>
        <RunsTable runs={runs} />
      </Card>
    </>
  );
}
