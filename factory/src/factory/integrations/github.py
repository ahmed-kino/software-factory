"""GitHub port: the few REST calls the engine needs, plus an in-memory fake for tests."""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx


def verify_signature(secret: str, body: bytes, signature_header: str | None) -> bool:
    """Check ``X-Hub-Signature-256``."""
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header.removeprefix("sha256="))


@dataclass
class PrStatus:
    state: str  # "open" | "closed"
    merged: bool
    head_sha: str


# Check-run conclusions / commit-status states that mean CI failed.
CI_FAILED = {"failure", "timed_out", "cancelled", "action_required", "startup_failure", "error"}


def combine_ci(check_runs: list[dict[str, Any]], statuses: list[dict[str, Any]]) -> str:
    """success | failure | pending | none (no CI reported anything for this commit)."""
    if not check_runs and not statuses:
        return "none"
    states: list[str] = []
    for run in check_runs:
        if run.get("status") != "completed":
            states.append("pending")
        elif run.get("conclusion") in CI_FAILED:
            states.append("failure")
        else:  # success, neutral, skipped
            states.append("success")
    for st in statuses:
        s = st.get("state")
        states.append("failure" if s in CI_FAILED else "pending" if s == "pending" else "success")
    if "failure" in states:
        return "failure"
    return "pending" if "pending" in states else "success"


class GitHub(Protocol):
    async def create_issue(self, repo: str, title: str, body: str, labels: list[str]) -> int: ...
    async def set_labels(self, repo: str, number: int, labels: list[str]) -> None: ...
    async def open_pr(self, repo: str, head: str, base: str, title: str, body: str) -> int: ...
    async def pr_files(self, repo: str, number: int) -> list[str]: ...
    async def pr_head_sha(self, repo: str, number: int) -> str: ...
    async def post_review(
        self, repo: str, number: int, event: str, body: str, comments: list[dict[str, Any]]
    ) -> None: ...
    async def comment(self, repo: str, number: int, body: str) -> None: ...
    async def merge_pr(self, repo: str, number: int, sha: str | None) -> bool: ...
    async def pr_status(self, repo: str, number: int) -> PrStatus: ...
    async def ci_status(self, repo: str, sha: str) -> str: ...


class HttpGitHub:
    def __init__(self, token: str, api_url: str = "https://api.github.com") -> None:
        self.client = httpx.AsyncClient(
            base_url=api_url,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            timeout=30,
        )

    async def pr_status(self, repo: str, number: int) -> PrStatus:
        r = await self.client.get(f"/repos/{repo}/pulls/{number}")
        r.raise_for_status()
        d = r.json()
        return PrStatus(state=d["state"], merged=bool(d.get("merged")), head_sha=d["head"]["sha"])

    async def ci_status(self, repo: str, sha: str) -> str:
        runs = await self.client.get(
            f"/repos/{repo}/commits/{sha}/check-runs", params={"per_page": 100}
        )
        runs.raise_for_status()
        status = await self.client.get(f"/repos/{repo}/commits/{sha}/status")
        status.raise_for_status()
        return combine_ci(runs.json().get("check_runs", []), status.json().get("statuses", []))

    async def aclose(self) -> None:
        await self.client.aclose()

    async def _req(self, method: str, url: str, **kw: Any) -> Any:
        r = await self.client.request(method, url, **kw)
        r.raise_for_status()
        return r.json() if r.content else None

    async def create_issue(self, repo: str, title: str, body: str, labels: list[str]) -> int:
        data = await self._req(
            "POST", f"/repos/{repo}/issues", json={"title": title, "body": body, "labels": labels}
        )
        return int(data["number"])

    async def set_labels(self, repo: str, number: int, labels: list[str]) -> None:
        await self._req("PUT", f"/repos/{repo}/issues/{number}/labels", json={"labels": labels})

    async def open_pr(self, repo: str, head: str, base: str, title: str, body: str) -> int:
        data = await self._req(
            "POST",
            f"/repos/{repo}/pulls",
            json={"head": head, "base": base, "title": title, "body": body},
        )
        return int(data["number"])

    async def pr_files(self, repo: str, number: int) -> list[str]:
        files: list[str] = []
        page = 1
        while True:
            data = await self._req(
                "GET", f"/repos/{repo}/pulls/{number}/files", params={"per_page": 100, "page": page}
            )
            files += [f["filename"] for f in data]
            if len(data) < 100:
                return files
            page += 1

    async def pr_head_sha(self, repo: str, number: int) -> str:
        data = await self._req("GET", f"/repos/{repo}/pulls/{number}")
        return str(data["head"]["sha"])

    async def post_review(
        self, repo: str, number: int, event: str, body: str, comments: list[dict[str, Any]]
    ) -> None:
        # Reviews from the same account as the PR author cannot APPROVE/REQUEST_CHANGES on
        # GitHub, so the verdict lives in our DB and the review is posted as COMMENT.
        payload: dict[str, Any] = {"event": "COMMENT", "body": f"**{event}**\n\n{body}"}
        inline = [c for c in comments if c.get("line")]
        if inline:
            payload["comments"] = [
                {"path": c["path"], "line": c["line"], "body": c["body"]} for c in inline
            ]
        try:
            await self._req("POST", f"/repos/{repo}/pulls/{number}/reviews", json=payload)
        except httpx.HTTPStatusError:
            # Inline comments on lines outside the diff are rejected; fall back to body only.
            payload.pop("comments", None)
            await self._req("POST", f"/repos/{repo}/pulls/{number}/reviews", json=payload)

    async def comment(self, repo: str, number: int, body: str) -> None:
        await self._req("POST", f"/repos/{repo}/issues/{number}/comments", json={"body": body})

    async def merge_pr(self, repo: str, number: int, sha: str | None) -> bool:
        r = await self.client.put(
            f"/repos/{repo}/pulls/{number}/merge",
            json={"merge_method": "squash", **({"sha": sha} if sha else {})},
        )
        return r.status_code == 200


@dataclass
class FakePr:
    number: int
    head: str
    base: str
    title: str
    body: str
    files: list[str] = field(default_factory=list)
    sha: str = "sha0"
    merged: bool = False
    closed: bool = False
    ci: str = "pending"
    reviews: list[tuple[str, str]] = field(default_factory=list)
    comments: list[str] = field(default_factory=list)


class FakeGitHub:
    def __init__(self) -> None:
        self.issues: dict[int, dict[str, Any]] = {}
        self.prs: dict[int, FakePr] = {}
        self._n = 0
        self.merge_ok = True

    def _next(self) -> int:
        self._n += 1
        return self._n

    async def create_issue(self, repo: str, title: str, body: str, labels: list[str]) -> int:
        n = self._next()
        self.issues[n] = {"title": title, "body": body, "labels": list(labels)}
        return n

    async def set_labels(self, repo: str, number: int, labels: list[str]) -> None:
        if number in self.issues:
            self.issues[number]["labels"] = list(labels)

    async def open_pr(self, repo: str, head: str, base: str, title: str, body: str) -> int:
        n = self._next()
        self.prs[n] = FakePr(n, head, base, title, body)
        return n

    async def pr_files(self, repo: str, number: int) -> list[str]:
        return self.prs[number].files

    async def pr_head_sha(self, repo: str, number: int) -> str:
        return self.prs[number].sha

    async def post_review(
        self, repo: str, number: int, event: str, body: str, comments: list[dict[str, Any]]
    ) -> None:
        self.prs[number].reviews.append((event, body))

    async def comment(self, repo: str, number: int, body: str) -> None:
        if number in self.prs:
            self.prs[number].comments.append(body)

    async def merge_pr(self, repo: str, number: int, sha: str | None) -> bool:
        if self.merge_ok:
            self.prs[number].merged = True
        return self.merge_ok

    async def pr_status(self, repo: str, number: int) -> PrStatus:
        pr = self.prs[number]
        return PrStatus(
            state="closed" if pr.merged or pr.closed else "open", merged=pr.merged, head_sha=pr.sha
        )

    async def ci_status(self, repo: str, sha: str) -> str:
        return next((p.ci for p in self.prs.values() if p.sha == sha), "none")
