"""Generic CLI harness for any agent with a non-interactive mode (Codex CLI, Gemini CLI, ...).

Configured with an argv template. Placeholders: ``{prompt}``, ``{cwd}``, ``{model}``.
Example (Codex): ``["codex", "exec", "--full-auto", "-C", "{cwd}", "{prompt}"]``.
The final answer is read from the last ```json block on stdout.
"""

from __future__ import annotations

import asyncio
import os
import re

from factory.harness.base import (
    EventSink,
    HarnessRequest,
    HarnessResult,
    _noop_sink,
    extract_json,
    output_instructions,
)


class CommandHarness:
    def __init__(self, name: str, argv_template: list[str], *, read_only_note: bool = True) -> None:
        self.name = name
        self.argv_template = argv_template
        self.read_only_note = read_only_note

    def render_prompt(self, req: HarnessRequest) -> str:
        parts = []
        if req.system_prompt:
            parts.append(req.system_prompt)
        if req.read_only and self.read_only_note:
            parts.append("You are in READ-ONLY mode: do not modify, create or delete any files.")
        parts.append(req.prompt)
        return "\n\n".join(parts) + output_instructions(req.output_schema)

    def build_command(self, req: HarnessRequest) -> list[str]:
        values = {"prompt": self.render_prompt(req), "cwd": str(req.cwd), "model": req.model or ""}
        # Single-pass substitution (not str.format): literal braces in templates are safe, and
        # placeholder-looking text inside the prompt is never expanded.
        pattern = re.compile(r"\{(prompt|cwd|model)\}")
        return [pattern.sub(lambda m: values[m.group(1)], arg) for arg in self.argv_template]

    async def run(self, req: HarnessRequest, on_event: EventSink = _noop_sink) -> HarnessResult:
        cmd = self.build_command(req)
        await on_event("log", {"msg": f"starting {self.name}"})
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=req.cwd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={**os.environ, **req.env},
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=req.timeout_s)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            return HarnessResult(ok=False, error=f"timed out after {req.timeout_s}s")
        stdout = stdout_b.decode(errors="replace")
        if proc.returncode != 0:
            err = stderr_b.decode(errors="replace")[-4000:] or stdout[-4000:]
            return HarnessResult(ok=False, text=stdout[-4000:], error=err)
        return HarnessResult(ok=True, text=stdout[-8000:], structured=extract_json(stdout))
