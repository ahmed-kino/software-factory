"""Runtime settings, read from env vars prefixed with ``FACTORY_`` (and a ``.env`` file)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FACTORY_", env_file=".env", extra="ignore", env_ignore_empty=True
    )

    # Storage
    database_url: str = "sqlite+aiosqlite:///./factory.db"

    # GitHub
    # GitHub API auth comes from the GitHub CLI login (`gh auth login`, manageable in the UI);
    # no token is configured here. Git itself uses the machine's SSH key / credential helper.
    github_webhook_secret: SecretStr | None = None
    github_api_url: str = "https://api.github.com"

    # Harness defaults (per-agent overrides live in the agent registry)
    default_harness: str = "claude-code"
    default_model: str = "claude-opus-5-5"
    claude_bin: str = "claude"
    harness_timeout_s: int = 3600

    # Workspace for git worktrees used by agent runs
    workspace_dir: Path = Path("./.factory/workspaces")
    # Where the UI's "clone it for me" puts target repos
    repos_dir: Path = Path("./.factory/repos")

    # Limits
    max_open_prs: int = Field(default=3, ge=1)
    max_fixer_attempts: int = Field(default=3, ge=1)
    max_job_attempts: int = Field(default=3, ge=1)
    job_lease_s: int = Field(default=3900, ge=60)
    daily_budget_usd: float = Field(default=50.0, ge=0)

    # API
    api_token: SecretStr | None = None  # bearer token for the control-plane API

    @field_validator("github_webhook_secret", "api_token", mode="before")
    @classmethod
    def _blank_is_unset(cls, v: object) -> object:
        # `FACTORY_API_TOKEN=` (as copied from .env.example) means "not set", not "empty token".
        return None if isinstance(v, str) and not v.strip() else v


@lru_cache
def get_settings() -> Settings:
    return Settings()
