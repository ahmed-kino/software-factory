from __future__ import annotations

import pytest

from factory.db.models import RiskTier, TaskState
from factory.engine.policy import (
    DEFAULT_AUTO_MERGE,
    Decision,
    PrFacts,
    auto_merge_settings,
    change_tier,
    decide,
    file_tier,
    risk_globs,
)
from factory.engine.states import can_transition

G = risk_globs({})


@pytest.mark.parametrize(
    ("path", "tier"),
    [
        ("docs/guide.md", RiskTier.LOW),
        ("README.md", RiskTier.LOW),
        ("src/app/page.test.tsx", RiskTier.LOW),
        ("src/app/page.tsx", RiskTier.MEDIUM),
        ("supabase/migrations/001.sql", RiskTier.HIGH),
        ("db/migrations/001.sql", RiskTier.HIGH),
        ("src/auth/login.ts", RiskTier.HIGH),
        (".github/workflows/ci.yml", RiskTier.HIGH),
        ("package.json", RiskTier.HIGH),
    ],
)
def test_file_tier(path: str, tier: RiskTier) -> None:
    assert file_tier(path, G) is tier


def test_change_tier_is_max_and_respects_declared() -> None:
    assert change_tier(["docs/a.md"], G) is RiskTier.LOW
    assert change_tier(["docs/a.md", "src/x.py"], G) is RiskTier.MEDIUM
    assert change_tier(["docs/a.md"], G, declared=RiskTier.HIGH) is RiskTier.HIGH


def test_project_globs_extend_defaults() -> None:
    g = risk_globs({"risk": {"high": ["src/payments/**"]}})
    assert file_tier("src/payments/charge.py", g) is RiskTier.HIGH


def test_high_tier_auto_merge_cannot_be_enabled() -> None:
    s = auto_merge_settings({"auto_merge": {"high": True, "medium": True}})
    assert s[RiskTier.HIGH] is False
    assert s[RiskTier.MEDIUM] is True


def facts(**kw: object) -> PrFacts:
    base: dict[str, object] = dict(
        tier=RiskTier.LOW,
        ci_state="success",
        review_verdict="approve",
        preview_verified=None,
        fix_attempts=0,
        max_fix_attempts=3,
        auto_merge=DEFAULT_AUTO_MERGE,
    )
    base.update(kw)
    return PrFacts(**base)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("kw", "expected"),
    [
        ({"ci_state": "pending"}, Decision.WAIT),
        ({"review_verdict": None}, Decision.REVIEW),
        ({"ci_state": "failure"}, Decision.FIX),
        ({"review_verdict": "changes"}, Decision.FIX),
        ({"ci_state": "failure", "fix_attempts": 3}, Decision.NEEDS_HUMAN),
        ({}, Decision.MERGE),
        ({"tier": RiskTier.HIGH}, Decision.NEEDS_HUMAN),
        ({"tier": RiskTier.MEDIUM}, Decision.NEEDS_HUMAN),  # medium auto-merge off by default
        (
            {"tier": RiskTier.MEDIUM, "auto_merge": {RiskTier.MEDIUM: True}},
            Decision.VERIFY_PREVIEW,
        ),
        (
            {
                "tier": RiskTier.MEDIUM,
                "auto_merge": {RiskTier.MEDIUM: True},
                "preview_verified": True,
            },
            Decision.MERGE,
        ),
    ],
)
def test_decide(kw: dict[str, object], expected: Decision) -> None:
    assert decide(facts(**kw)) is expected


def test_transitions() -> None:
    assert can_transition(TaskState.READY, TaskState.BUILDING)
    assert not can_transition(TaskState.READY, TaskState.MERGED)
    assert can_transition(TaskState.IN_REVIEW, TaskState.NEEDS_HUMAN)
    assert not can_transition(TaskState.VERIFIED, TaskState.NEEDS_HUMAN)
    assert not can_transition(TaskState.NEEDS_HUMAN, TaskState.NEEDS_HUMAN)
