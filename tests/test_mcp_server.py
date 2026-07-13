from __future__ import annotations

import pytest

pytest.importorskip("mcp", reason="mcp is an optional extra (pip install -e '.[mcp]')")

from ghelper.mcp_server import _fmt_tracker_line


def _tracker(**overrides):
    base = {
        "id": 1,
        "repo": "org/repo",
        "pr_number": 42,
        "pr_title": "fix things",
        "last_detail": "CI passed",
        "active": True,
        "jobs": [],
    }
    base.update(overrides)
    return base


def test_passing_tracker_has_no_failing_checks_line():
    # A job that failed on an earlier attempt but now shows a "success"
    # conclusion (post-rerun) must not be reported as still failing — the
    # tracker's `failed_jobs` list is stale data from before the retry.
    t = _tracker(jobs=[{"name": "ci", "conclusion": "success", "failed_jobs": ["unit-tests"]}])
    line = _fmt_tracker_line(t)
    assert "**CI passed**" in line
    assert "failing checks" not in line


def test_failing_tracker_lists_failing_checks_with_hint():
    t = _tracker(
        last_detail="CI failed",
        jobs=[{"name": "ci", "conclusion": "failure", "failed_jobs": ["unit-tests"]}],
    )
    line = _fmt_tracker_line(t)
    assert "**CI failed**" in line
    assert "failing checks: unit-tests" in line
    assert "get_failing_job_log(tracker_id=1)" in line


def test_backport_and_paused_annotations():
    t = _tracker(backport_target="release/3.10.x", active=False)
    line = _fmt_tracker_line(t)
    assert "(backport → release/3.10.x)" in line
    assert "[paused]" in line
