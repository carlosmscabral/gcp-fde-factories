"""Regression tests for excluding PR-body hygiene checks from Kaizen CI pass-rate rollups."""
from __future__ import annotations

import pytest

from scripts.lib.ci_gate import HYGIENE_CHECK_NAMES
from scripts.lib.kaizen_repo_sources import _pr_status_rollup_passed
from scripts.lib.kaizen_verifier import _pr_ci_checks_passed


@pytest.mark.regression("SDD-PRESET-LITE")
@pytest.mark.parametrize("evaluator", [_pr_ci_checks_passed, _pr_status_rollup_passed])
def test_kaizen_ci_rollup_excludes_hygiene_checks(evaluator) -> None:
    """Confirm require-linked-issue and require-mini-spec never inflate or poison CI pass-rate rollups."""
    assert HYGIENE_CHECK_NAMES == frozenset({"require-linked-issue", "pr-hygiene", "require-mini-spec"})

    # Hygiene-only SUCCESS (CheckRun name or StatusContext context) must return None, not True.
    assert evaluator({"statusCheckRollup": [{"name": "require-mini-spec", "conclusion": "SUCCESS"}]}) is None
    assert evaluator({"statusCheckRollup": [{"name": "require-linked-issue", "conclusion": "SUCCESS"}]}) is None
    assert evaluator({"statusCheckRollup": [{"context": "require-mini-spec", "state": "SUCCESS"}]}) is None
    assert evaluator({
        "statusCheckRollup": [
            {"name": "require-linked-issue", "conclusion": "SUCCESS"},
            {"name": "require-mini-spec", "conclusion": "SUCCESS"},
        ]
    }) is None

    # Real CI FAILURE is never masked by passing hygiene checks.
    assert evaluator({
        "statusCheckRollup": [
            {"name": "require-mini-spec", "conclusion": "SUCCESS"},
            {"name": "l1-ci", "conclusion": "FAILURE"},
        ]
    }) is False

    # Hygiene FAILURE is excluded when real build CI passes.
    assert evaluator({
        "statusCheckRollup": [
            {"name": "require-mini-spec", "conclusion": "FAILURE"},
            {"name": "l1-ci", "conclusion": "SUCCESS"},
        ]
    }) is True

    # Both passing returns True, while SKIPPED real CI + passing hygiene returns False (zero real SUCCESS).
    assert evaluator({
        "statusCheckRollup": [
            {"name": "require-mini-spec", "conclusion": "SUCCESS"},
            {"name": "l1-ci", "conclusion": "SUCCESS"},
        ]
    }) is True
    assert evaluator({
        "statusCheckRollup": [
            {"name": "require-mini-spec", "conclusion": "SUCCESS"},
            {"name": "l1-ci", "conclusion": "SKIPPED"},
        ]
    }) is False
