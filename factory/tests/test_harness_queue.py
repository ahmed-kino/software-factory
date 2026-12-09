from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from factory.engine import queue
from factory.engine.context import Factory
from factory.harness import ClaudeCodeHarness, CommandHarness, HarnessRequest, extract_json
from factory.integrations.github import verify_signature


def test_extract_json_prefers_last_block() -> None:
    text = 'x\n```json\n{"a": 1}\n```\nmore\n```json\n{"a": 2}\n```'
    assert extract_json(text) == {"a": 2}
    assert extract_json('{"b": 3}') == {"b": 3}
    assert extract_json("no json") is None


def test_claude_code_command_read_only(tmp_path: Path) -> None:
    h = ClaudeCodeHarness()
    cmd = h.build_command(
        HarnessRequest(
            agent="reviewer",
            prompt="P",
            cwd=tmp_path,
            model="m",
            read_only=True,
            output_schema={"type": "object"},
            max_budget_usd=2,
        )
    )
    assert cmd[:3] == ["claude", "-p", "P"]
    assert "--json-schema" in cmd and "--max-budget-usd" in cmd
    assert cmd[cmd.index("--permission-mode") + 1] == "default"
    assert "Edit" not in cmd and "Write" not in cmd


def test_claude_code_parse_output() -> None:
    out = ClaudeCodeHarness.parse_output(
        json.dumps(
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": 'done\n```json\n{"verdict": "approve"}\n```',
                "total_cost_usd": 0.42,
                "usage": {"input_tokens": 10, "output_tokens": 5},
            }
        )
    )
    assert out.ok and out.structured == {"verdict": "approve"} and out.cost_usd == 0.42
    native = ClaudeCodeHarness.parse_output(
        json.dumps({"subtype": "success", "result": "", "structured_output": {"x": 1}})
    )
    assert native.structured == {"x": 1}
    bad = ClaudeCodeHarness.parse_output(json.dumps({"subtype": "error_max_turns", "result": "x"}))
    assert not bad.ok


async def test_command_harness_runs_cli(tmp_path: Path) -> None:
    h = CommandHarness("echo", ["sh", "-c", "printf '```json\\n{\"ok\": true}\\n```'"])
    res = await h.run(HarnessRequest(agent="a", prompt="p", cwd=tmp_path))
    assert res.ok and res.structured == {"ok": True}


def test_webhook_signature() -> None:
    import hashlib
    import hmac

    sig = "sha256=" + hmac.new(b"s3", b"body", hashlib.sha256).hexdigest()
    assert verify_signature("s3", b"body", sig)
    assert not verify_signature("s3", b"other", sig)
    assert not verify_signature("s3", b"body", None)


async def test_queue_dedupe_lease_retry(factory: Factory) -> None:
    async with factory.db.session() as s:
        a = await queue.enqueue(s, "k", {"x": 1}, dedupe_key="d", max_attempts=2)
        assert a is not None
        assert await queue.enqueue(s, "k", {"x": 1}, dedupe_key="d") is None
    async with factory.db.session() as s:
        job = await queue.lease(s, "w", 60, postgres=False)
        assert job is not None and job.attempts == 1
        assert await queue.lease(s, "w", 60, postgres=False) is None
        assert await queue.fail(s, job.id, "boom") is True  # retried later (backoff)
    async with factory.db.session() as s:
        assert await queue.lease(s, "w", 60, postgres=False) is None  # backoff not elapsed


def test_blank_secrets_mean_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    from factory.config import Settings

    monkeypatch.setenv("FACTORY_API_TOKEN", "")
    monkeypatch.setenv("FACTORY_GITHUB_WEBHOOK_SECRET", "  ")
    monkeypatch.setenv("FACTORY_DATABASE_URL", "")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.api_token is None and s.github_webhook_secret is None
    assert s.database_url.startswith("sqlite")


async def test_claude_code_streams_events(tmp_path: Path) -> None:
    """A fake `claude` printing stream-json: events arrive live, the result line is parsed."""
    lines = [
        {"type": "system", "subtype": "init", "model": "claude-opus-5-5"},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "Looking."}]}},
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}
                ]
            },
        },
        {
            "type": "user",
            "message": {
                "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "a.py"}]
            },
        },
        {
            "type": "result",
            "subtype": "success",
            "result": "done",
            "structured_output": {"x": 1},
            "total_cost_usd": 0.25,
            "usage": {"input_tokens": 10, "output_tokens": 5},
        },
    ]
    script = tmp_path / "claude"
    body = "\n".join(json.dumps(x) for x in lines)
    script.write_text(f"#!/bin/sh\ncat <<'EOF'\n{body}\nEOF\n")
    script.chmod(0o755)
    events: list[tuple[str, dict[str, Any]]] = []

    async def sink(kind: str, data: dict[str, Any]) -> None:
        events.append((kind, data))

    h = ClaudeCodeHarness(binary=str(script))
    res = await h.run(HarnessRequest(agent="builder", prompt="p", cwd=tmp_path), sink)
    assert res.ok and res.structured == {"x": 1} and res.cost_usd == 0.25
    kinds = [k for k, _ in events]
    assert kinds == ["log", "log", "text", "tool", "tool_result", "result"]
    assert events[3][1] == {"tool": "Bash", "msg": "ls"}
    assert events[4][1]["tool"] == "Bash" and events[4][1]["text"] == "a.py"
    assert "stream-json" in h.build_command(HarnessRequest(agent="a", prompt="p", cwd=tmp_path))
