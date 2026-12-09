"""Claude Code harness: runs ``claude -p`` (print mode) as a subprocess in the task worktree."""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

from factory.harness.base import (
    EventSink,
    HarnessRequest,
    HarnessResult,
    _noop_sink,
    extract_json,
)

READ_ONLY_TOOLS = [
    "Read",
    "Glob",
    "Grep",
    "Bash(git diff:*)",
    "Bash(git log:*)",
    "Bash(git show:*)",
]


class ClaudeCodeHarness:
    name = "claude-code"

    def __init__(self, binary: str = "claude", permission_mode: str = "acceptEdits") -> None:
        self.binary = binary
        self.permission_mode = permission_mode

    def build_command(self, req: HarnessRequest) -> list[str]:
        # stream-json (needs --verbose in print mode): one JSON object per line as the agent
        # works, ending with the same "result" object that --output-format json prints.
        cmd = [self.binary, "-p", req.prompt, "--output-format", "stream-json", "--verbose"]
        if req.model:
            cmd += ["--model", req.model]
        if req.system_prompt:
            cmd += ["--append-system-prompt", req.system_prompt]
        if req.output_schema:
            cmd += ["--json-schema", json.dumps(req.output_schema)]
        if req.max_budget_usd is not None:
            cmd += ["--max-budget-usd", f"{req.max_budget_usd:.2f}"]
        if req.read_only:
            cmd += ["--permission-mode", "default", "--allowedTools", *READ_ONLY_TOOLS]
        else:
            cmd += ["--permission-mode", self.permission_mode]
            if req.allowed_tools:
                cmd += ["--allowedTools", *req.allowed_tools]
        return cmd

    @staticmethod
    def parse_output(stdout: str) -> HarnessResult:
        """Parse a json result object, or a stream-json transcript (uses its last result line)."""
        payload: dict[str, Any] | None = None
        try:
            whole = json.loads(stdout)
            payload = whole if isinstance(whole, dict) else None
        except json.JSONDecodeError:
            for line in reversed(stdout.splitlines()):
                obj = _json_line(line)
                if obj and obj.get("type") == "result":
                    payload = obj
                    break
        if payload is None:
            return HarnessResult(ok=False, text=stdout[-4000:], error="harness output was not JSON")
        return _result_from(payload)

    async def run(self, req: HarnessRequest, on_event: EventSink = _noop_sink) -> HarnessResult:
        cmd = self.build_command(req)
        await on_event("log", {"msg": f"starting {self.name}", "model": req.model})
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=req.cwd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={**os.environ, **req.env},
            limit=_LINE_LIMIT,
        )
        assert proc.stdout is not None and proc.stderr is not None
        stderr_task = asyncio.create_task(proc.stderr.read())
        final: dict[str, Any] | None = None
        tools: dict[str, str] = {}  # tool_use id -> tool name, to label results
        try:
            async with asyncio.timeout(req.timeout_s):
                while line := await proc.stdout.readline():
                    obj = _json_line(line.decode(errors="replace"))
                    if obj is None:
                        continue
                    if obj.get("type") == "result":
                        final = obj
                        continue
                    for kind, data in stream_events(obj, tools):
                        await on_event(kind, data)
                await proc.wait()
        except TimeoutError:
            proc.kill()
            await proc.wait()
            stderr_task.cancel()
            return HarnessResult(ok=False, error=f"timed out after {req.timeout_s}s")
        stderr = (await stderr_task).decode(errors="replace")
        if final is None:
            return HarnessResult(
                ok=False, error=stderr[-4000:] or f"{self.name} exited with {proc.returncode}"
            )
        result = _result_from(final)
        await on_event(
            "result",
            {"ok": result.ok, "cost_usd": result.cost_usd, "text": result.text[-2000:]},
        )
        return result


_LINE_LIMIT = 64 * 1024 * 1024  # one stream-json line can hold a whole file read by a tool
_MAX_TEXT = 4000


def _json_line(line: str) -> dict[str, Any] | None:
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def _clip(text: str, n: int = _MAX_TEXT) -> str:
    return text if len(text) <= n else f"{text[:n]}\n… ({len(text) - n} more chars)"


def _tool_summary(name: str, args: dict[str, Any]) -> str:
    """One readable line for a tool call, like a terminal would show it."""
    for key in ("command", "file_path", "path", "pattern", "url", "query", "description"):
        value = args.get(key)
        if isinstance(value, str) and value:
            return value
    return json.dumps(args, ensure_ascii=False)[:500]


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(c.get("text", ""))
            for c in content
            if isinstance(c, dict) and c.get("type") == "text"
        )
    return ""


def stream_events(obj: dict[str, Any], tools: dict[str, str]) -> list[tuple[str, dict[str, Any]]]:
    """Turn one stream-json line into run events for the live log."""
    kind = obj.get("type")
    out: list[tuple[str, dict[str, Any]]] = []
    if kind == "system" and obj.get("subtype") == "init":
        out.append(("log", {"msg": f"session started · model {obj.get('model', '?')}"}))
    elif kind == "assistant":
        for block in (obj.get("message") or {}).get("content") or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and str(block.get("text", "")).strip():
                out.append(("text", {"text": _clip(str(block["text"]))}))
            elif block.get("type") == "tool_use":
                name = str(block.get("name", "tool"))
                tools[str(block.get("id", ""))] = name
                raw = block.get("input")
                args: dict[str, Any] = raw if isinstance(raw, dict) else {}
                out.append(("tool", {"tool": name, "msg": _clip(_tool_summary(name, args), 1000)}))
    elif kind == "user":
        for block in (obj.get("message") or {}).get("content") or []:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                text = _result_text(block.get("content"))
                out.append(
                    (
                        "tool_result",
                        {
                            "tool": tools.get(str(block.get("tool_use_id", "")), "tool"),
                            "is_error": bool(block.get("is_error")),
                            "text": _clip(text, 2000),
                        },
                    )
                )
    return out


def _result_from(payload: dict[str, Any]) -> HarnessResult:
    text = str(payload.get("result") or "")
    structured = payload.get("structured_output")
    if not isinstance(structured, dict):
        structured = extract_json(text)
    usage = payload.get("usage") or {}
    is_error = bool(payload.get("is_error")) or payload.get("subtype") not in (None, "success")
    return HarnessResult(
        ok=not is_error,
        text=text,
        structured=structured,
        cost_usd=float(payload.get("total_cost_usd") or 0.0),
        input_tokens=int(usage.get("input_tokens") or 0)
        + int(usage.get("cache_read_input_tokens") or 0)
        + int(usage.get("cache_creation_input_tokens") or 0),
        output_tokens=int(usage.get("output_tokens") or 0),
        error=text[-2000:] if is_error else None,
        raw=payload,
    )
