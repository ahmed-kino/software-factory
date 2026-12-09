// Server-side proxy to the Python factory API. Keeps FACTORY_API_TOKEN out of the browser and
// avoids CORS. Streams responses through, so the SSE run log works.
import type { NextRequest } from "next/server";

const API_URL = process.env.FACTORY_API_URL ?? "http://127.0.0.1:8000";
const API_TOKEN = process.env.FACTORY_API_TOKEN;

async function forward(req: NextRequest, path: string[]): Promise<Response> {
  const target = new URL(`${API_URL.replace(/\/$/, "")}/${path.map(encodeURIComponent).join("/")}`);
  target.search = req.nextUrl.search;

  const headers = new Headers();
  const contentType = req.headers.get("content-type");
  if (contentType) headers.set("content-type", contentType);
  const accept = req.headers.get("accept");
  if (accept) headers.set("accept", accept);
  if (API_TOKEN) headers.set("authorization", `Bearer ${API_TOKEN}`);

  let upstream: Response;
  try {
    upstream = await fetch(target, {
      method: req.method,
      headers,
      body: req.method === "GET" || req.method === "HEAD" ? undefined : await req.text(),
      cache: "no-store",
      signal: req.signal,
    });
  } catch {
    return Response.json(
      { detail: `Factory API not reachable at ${API_URL}. Is \`factory serve\` running?` },
      { status: 502 },
    );
  }

  const out = new Headers();
  const ct = upstream.headers.get("content-type");
  if (ct) out.set("content-type", ct);
  out.set("cache-control", "no-store");
  return new Response(upstream.body, { status: upstream.status, headers: out });
}

type Ctx = { params: Promise<{ path: string[] }> };

export async function GET(req: NextRequest, ctx: Ctx) {
  return forward(req, (await ctx.params).path);
}

export async function POST(req: NextRequest, ctx: Ctx) {
  return forward(req, (await ctx.params).path);
}
