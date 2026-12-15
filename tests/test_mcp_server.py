from __future__ import annotations

import asyncio
import json

import pytest

pytest.importorskip("mcp", reason="mcp is an optional extra (pip install -e '.[mcp]')")

from ghelper.mcp_server import create_mcp_server


def _tracker(n, detail, **kw):
    base = {"id": n, "repo": "org/repo", "pr_number": n, "pr_title": f"fix {n}",
            "last_detail": detail, "active": True, "jobs": []}
    base.update(kw)
    return base


class _FakeServer:
    """Duck-typed stand-in for JSONRPCServer: only what the tools read."""

    token = None
    _gh = None

    def __init__(self, trackers=()):
        self._trackers = list(trackers)

    async def _tracker_list(self):
        return {"trackers": self._trackers, "repo_configs": {}}

    async def _get_assigned_prs(self, repo=None, include_closed=False, include_drafts=False):
        return {
            "title": "Assigned PRs",
            "entries": [
                {"branch": "fix-1", "url": "https://github.com/org/repo/pull/42", "detail": "CI failed"},
                {"branch": "fix-2", "url": "https://github.com/org/repo/pull/99", "detail": "CI passed"},
                {"branch": "fix-3", "url": "https://github.com/org/repo/pull/100", "detail": "CI passed"},
            ],
        }


def _call(mcp, name, args=None):
    blocks, _ = asyncio.run(mcp.call_tool(name, args or {}))
    return blocks[0].text


def test_tool_surface_is_three_small_tools():
    mcp = create_mcp_server(_FakeServer())
    tools = asyncio.run(mcp.list_tools())
    assert sorted(t.name for t in tools) == ["my_prs", "pr_failures", "pr_status"]
    # The schemas ride in every conversation; keep them small.
    size = sum(len(json.dumps({"d": t.description, "s": t.inputSchema})) for t in tools)
    assert size < 2600, size


def test_pr_status_folds_passing_prs_and_lists_failing_ones():
    failing_run = {"id": 9, "name": "Build", "conclusion": "failure", "status": "completed", "failed_jobs": ["unit"]}
    mcp = create_mcp_server(_FakeServer([
        _tracker(1, "CI failed", jobs=[failing_run]),
        _tracker(2, "CI passed"),
        _tracker(3, "CI passed"),
    ]))
    text = _call(mcp, "pr_status")
    assert text.splitlines()[0] == "3 PRs: 1 failed, 2 passed"
    assert "← unit (run 9)" in text
    assert "passed (2): org/repo #2 #3" in text
    assert "fix 2" not in text

    assert "passed" not in _call(mcp, "pr_status", {"failing_only": True}).split("\n", 1)[1]


def test_pr_status_for_one_tracked_pr_by_bare_number_needs_no_repo():
    mcp = create_mcp_server(_FakeServer([_tracker(7, "CI passed")]))
    assert _call(mcp, "pr_status", {"refs": ["7"]}).startswith("passed  org/repo#7")


def test_pr_status_with_nothing_tracked_says_how_to_add():
    assert "No PRs tracked" in _call(create_mcp_server(_FakeServer()), "pr_status")


def test_pr_failures_for_a_passing_pr_is_just_its_status_line():
    mcp = create_mcp_server(_FakeServer([_tracker(7, "CI passed")]))
    assert _call(mcp, "pr_failures", {"refs": ["7"]}).startswith("passed")


def test_pr_failures_without_a_token_says_so():
    failing_run = {"id": 9, "name": "Build", "conclusion": "failure", "status": "completed", "failed_jobs": ["unit"]}
    mcp = create_mcp_server(_FakeServer([_tracker(1, "CI failed", jobs=[failing_run])]))
    assert "needs a GitHub token" in _call(mcp, "pr_failures")


def test_my_prs_uses_refs_and_folds_passing():
    text = _call(create_mcp_server(_FakeServer()), "my_prs")
    assert text.splitlines()[0] == "3 PRs: 1 failed, 2 passed"
    assert 'failed  org/repo#42 "fix-1"' in text
    assert "passed (2): org/repo #99 #100" in text
    assert "https://" not in text
