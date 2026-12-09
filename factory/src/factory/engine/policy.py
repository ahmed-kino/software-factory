"""Risk tiers and the merge decision. Pure functions: no I/O, fully unit-tested."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from fnmatch import fnmatch
from typing import Any

from factory.db.models import RiskTier

_ORDER = {RiskTier.LOW: 0, RiskTier.MEDIUM: 1, RiskTier.HIGH: 2}

DEFAULT_RISK_GLOBS: dict[RiskTier, list[str]] = {
    RiskTier.HIGH: [
        "**/migrations/**",
        "supabase/**",
        "**/auth/**",
        "**/billing/**",
        ".github/**",
        "**/*.tf",
        "Dockerfile",
        "**/Dockerfile",
        ".env*",
        "**/package.json",
        "**/pnpm-lock.yaml",
        "**/pyproject.toml",
        "**/uv.lock",
        "AGENTS.md",
        "factory.toml",
    ],
    RiskTier.LOW: [
        "docs/**",
        "**/*.md",
        "**/*.test.*",
        "**/*.spec.*",
        "tests/**",
        "e2e/**",
        "**/*.css",
        "**/*.stories.*",
    ],
}


def max_tier(tiers: Iterable[RiskTier]) -> RiskTier:
    result = RiskTier.LOW
    for t in tiers:
        if _ORDER[t] > _ORDER[result]:
            result = t
    return result


def _match(path: str, patterns: Sequence[str]) -> bool:
    # fnmatch's "*" already crosses "/"; also try with a leading "**/" stripped so
    # "**/x/**" matches top-level "x/...".
    return any(fnmatch(path, p) or (p.startswith("**/") and fnmatch(path, p[3:])) for p in patterns)


def file_tier(path: str, globs: Mapping[RiskTier, Sequence[str]]) -> RiskTier:
    if _match(path, globs.get(RiskTier.HIGH, ())):
        return RiskTier.HIGH
    if _match(path, globs.get(RiskTier.LOW, ())):
        return RiskTier.LOW
    return RiskTier.MEDIUM


def risk_globs(project_settings: Mapping[str, Any]) -> dict[RiskTier, list[str]]:
    """Project ``[risk]`` settings extend the defaults."""
    custom = project_settings.get("risk", {}) or {}
    out = {tier: list(globs) for tier, globs in DEFAULT_RISK_GLOBS.items()}
    for tier in (RiskTier.HIGH, RiskTier.LOW):
        out.setdefault(tier, []).extend(custom.get(tier.value, []))
    return out


def change_tier(
    paths: Iterable[str],
    globs: Mapping[RiskTier, Sequence[str]],
    declared: RiskTier = RiskTier.LOW,
) -> RiskTier:
    """Tier of a change = highest tier of any changed file, never below the declared tier."""
    return max_tier([declared, *(file_tier(p, globs) for p in paths)])


class Decision(StrEnum):
    WAIT = "wait"  # CI pending or review not done yet
    REVIEW = "review"  # CI green, needs a review
    FIX = "fix"  # CI failed or review asked for changes
    MERGE = "merge"
    VERIFY_PREVIEW = "verify_preview"  # medium tier needs a preview check first
    NEEDS_HUMAN = "needs_human"


@dataclass(frozen=True)
class PrFacts:
    tier: RiskTier
    ci_state: str  # pending|success|failure
    review_verdict: str | None  # None|approve|changes
    preview_verified: bool | None  # None = not run yet
    fix_attempts: int
    max_fix_attempts: int
    auto_merge: Mapping[RiskTier, bool]


def decide(f: PrFacts) -> Decision:
    if f.ci_state == "pending":
        return Decision.WAIT
    needs_fix = f.ci_state == "failure" or f.review_verdict == "changes"
    if needs_fix:
        if f.fix_attempts >= f.max_fix_attempts:
            return Decision.NEEDS_HUMAN
        return Decision.FIX
    if f.review_verdict is None:
        return Decision.REVIEW
    # CI green + approved
    if not f.auto_merge.get(f.tier, False):
        return Decision.NEEDS_HUMAN
    if f.tier is RiskTier.MEDIUM and not f.preview_verified:
        if f.preview_verified is False:
            return Decision.NEEDS_HUMAN
        return Decision.VERIFY_PREVIEW
    return Decision.MERGE


DEFAULT_AUTO_MERGE: dict[RiskTier, bool] = {
    RiskTier.LOW: True,
    RiskTier.MEDIUM: False,  # turned on per project once the Verifier is set up
    RiskTier.HIGH: False,  # never: high tier always goes to a human
}


def auto_merge_settings(project_settings: Mapping[str, Any]) -> dict[RiskTier, bool]:
    custom = project_settings.get("auto_merge", {}) or {}
    out = dict(DEFAULT_AUTO_MERGE)
    for tier in (RiskTier.LOW, RiskTier.MEDIUM):
        if tier.value in custom:
            out[tier] = bool(custom[tier.value])
    out[RiskTier.HIGH] = False
    return out
