from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import respx
from conftest import sh

from factory.api.app import create_app
from factory.engine.context import Factory
from factory.integrations.repo import CloneError, RepoInfo, ensure_clone, lookup, parse_repo


@pytest.mark.parametrize(
    ("text", "repo"),
    [
        ("acme/demo", "acme/demo"),
        ("https://github.com/acme/demo", "acme/demo"),
        ("https://github.com/acme/demo.git", "acme/demo"),
        ("github.com/acme/demo/tree/dev/src", "acme/demo"),
        ("https://www.github.com/acme/my.repo?tab=readme#top", "acme/my.repo"),
        ("git@github.com:acme/demo.git", "acme/demo"),
        ("ssh://git@github.com/acme/demo.git", "acme/demo"),
        ("  acme/demo  ", "acme/demo"),
        ("https://gitlab.com/acme/demo", None),
        ("just-a-name", None),
        ("", None),
    ],
)
def test_parse_repo(text: str, repo: str | None) -> None:
    assert parse_repo(text) == repo


@respx.mock
async def test_lookup_reads_default_branch() -> None:
    respx.get("https://api.github.com/repos/acme/demo").respond(
        200,
        json={
            "full_name": "acme/demo",
            "name": "demo",
            "default_branch": "trunk",
            "private": True,
            "description": "d",
            "clone_url": "https://github.com/acme/demo.git",
        },
    )
    info = await lookup("acme/demo", "tok")
    assert info.found and info.default_branch == "trunk" and info.private is True


@respx.mock
async def test_lookup_falls_back_when_not_found() -> None:
    respx.get("https://api.github.com/repos/acme/nope").respond(404)
    info = await lookup("acme/nope", None)
    assert not info.found and info.default_branch == "main" and info.name == "nope"


async def test_ensure_clone(tmp_path: Path, repo: Path) -> None:
    origin = sh(repo, "git", "remote", "get-url", "origin")
    dest = tmp_path / "repos" / "acme__demo"
    assert await ensure_clone(origin, dest) == dest
    assert (dest / "AGENTS.md").exists()
    assert await ensure_clone(origin, dest) == dest  # idempotent
    junk = tmp_path / "junk"
    junk.mkdir()
    (junk / "f").write_text("x")
    with pytest.raises(CloneError):
        await ensure_clone(origin, junk)


async def test_lookup_and_create_with_url(
    factory: Factory, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_lookup(r: str, token: str | None, api_url: str = "") -> RepoInfo:
        return RepoInfo(r, r.split("/")[1], "dev", False, None, "https://x", True)

    monkeypatch.setattr("factory.api.app.lookup", fake_lookup)
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(factory)), base_url="http://test"
    )
    r = await client.get("/github/lookup", params={"url": "https://github.com/acme/demo"})
    body = r.json()
    assert body["repo"] == "acme/demo" and body["default_branch"] == "dev"
    assert body["suggested_local_path"].endswith("acme__demo")

    (repo / "factory.toml").write_text("max_open_prs = 7\n")
    r = await client.post(
        "/projects",
        json={
            "name": "demo",
            "repo": "git@github.com:acme/demo.git",
            "local_path": str(repo),
            "settings": {"daily_budget_usd": 5},
        },
    )
    assert r.status_code == 201, r.text
    p = r.json()
    assert p["repo"] == "acme/demo"
    assert p["settings"] == {"max_open_prs": 7, "daily_budget_usd": 5}
    dup = await client.post("/projects", json={"name": "demo", "repo": "acme/demo"})
    assert dup.status_code == 409
    bad = await client.post("/projects", json={"name": "x", "repo": "not a repo"})
    assert bad.status_code == 422
