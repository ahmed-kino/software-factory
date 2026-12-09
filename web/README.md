# web

Next.js control plane for the software factory. It talks to the Python API through a
server-side proxy (`src/app/api/factory/[...path]/route.ts`), so the API token never reaches
the browser.

```sh
cp .env.example .env.local   # FACTORY_API_URL, FACTORY_API_TOKEN
npm install
npm run dev                  # http://localhost:3000
```

Pages: Overview, Board, Specs (write, plan, approve), Approvals inbox, Runs (live log via SSE),
Projects, plus task and run detail pages. Data refreshes every 3 seconds.
