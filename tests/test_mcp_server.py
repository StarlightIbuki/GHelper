from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("mcp", reason="mcp is an optional extra (pip install -e '.[mcp]')")

from ghelper.mcp_server import _fmt_tracker_line, create_mcp_server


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


class _FakeServer:
    """Duck-typed stand-in for JSONRPCServer, only implementing what list_my_prs needs."""

    async def _get_assigned_prs(self, repo=None, include_closed=False, include_drafts=False):
        return {
            "title": "Assigned PRs",
            "entries": [
                {"branch": "fix-1", "url": "https://github.com/org/repo/pull/42", "detail": "CI failed"},
                {"branch": "fix-2", "url": "https://github.com/org/repo/pull/99", "detail": "CI passed"},
            ],
        }

    async def _tracker_list(self):
        return {
            "trackers": [
                # Case differs from the assigned-PR entry's URL, and repo/pr_number
                # are unprimed (blank) — matching must go through `target`, not
                # the possibly-stale repo/pr_number fields.
                {"id": 7, "target": "https://github.com/Org/Repo/pull/42", "repo": "", "pr_number": 0},
            ]
        }


def test_list_my_prs_annotates_tracker_id_for_tracked_entries():
    mcp = create_mcp_server(_FakeServer())
    blocks, _ = asyncio.run(mcp.call_tool("list_my_prs", {}))
    text = blocks[0].text
    assert "[tracker_id=7] [CI failed] fix-1" in text
    assert "fix-2 — https://github.com/org/repo/pull/99" in text
    assert "tracker_id" not in text.splitlines()[2]  # fix-2's line, untracked
