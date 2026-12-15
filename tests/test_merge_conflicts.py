from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from ghelper import agent, graphql
from ghelper.cli import _pr_has_conflicts
from ghelper.server import JSONRPCServer


def _payload(mergeable, state="OPEN", merged=False):
    return {
        "nameWithOwner": "org/repo",
        "pullRequest": {
            "number": 7, "title": "t", "body": "", "state": state, "merged": merged,
            "mergedAt": None, "mergeable": mergeable, "headRefName": "feat",
            "baseRefName": "master", "headRefOid": "abc",
            "labels": {"nodes": []}, "reviews": {"nodes": []},
            "commits": {"nodes": [{"commit": {"checkSuites": {"nodes": []}}}]},
        },
    }


def _snap(mergeable):
    return graphql._build_snapshot(_payload(mergeable), MagicMock())


@pytest.mark.parametrize(
    "graphql_value, expected",
    [("CONFLICTING", True), ("MERGEABLE", False), ("UNKNOWN", None), (None, None)],
)
def test_graphql_mergeable_maps_to_has_conflicts(graphql_value, expected):
    assert _pr_has_conflicts(_snap(graphql_value)) is expected


def test_merged_and_closed_prs_never_conflict():
    assert _pr_has_conflicts(SimpleNamespace(mergeable=False, merged=True)) is False
    assert _pr_has_conflicts(SimpleNamespace(mergeable=False, state="closed")) is False
    assert _pr_has_conflicts(SimpleNamespace(mergeable=False, state="open")) is True


def _server(tmp_path: Path) -> JSONRPCServer:
    (tmp_path / "trackers.json").write_text("[]", encoding="utf-8")
    srv = JSONRPCServer(
        token=None,
        cache_path=tmp_path / "cache.json",
        session_path=tmp_path / "sessions.json",
        trackers_path=tmp_path / "trackers.json",
    )
    srv._gh = MagicMock()
    return srv


def test_tracker_records_conflicts_and_keeps_them_while_github_recomputes(tmp_path: Path):
    srv = _server(tmp_path)
    tracker = srv.submit_tracker_sync("https://github.com/org/repo/pull/7")

    srv._update_tracker(tracker, _snap("CONFLICTING"))
    assert tracker["has_conflicts"] is True

    srv._update_tracker(tracker, _snap("UNKNOWN"))
    assert tracker["has_conflicts"] is True  # unknown must not flap the verdict

    srv._update_tracker(tracker, _snap("MERGEABLE"))
    assert tracker["has_conflicts"] is False


def test_conflicts_survive_a_restart(tmp_path: Path):
    srv = _server(tmp_path)
    srv.submit_tracker_sync("https://github.com/org/repo/pull/7")
    tracker = srv._trackers[0]
    srv._update_tracker(tracker, _snap("CONFLICTING"))
    srv._save_trackers()

    again = JSONRPCServer(
        token=None,
        cache_path=tmp_path / "cache.json",
        session_path=tmp_path / "sessions.json",
        trackers_path=tmp_path / "trackers.json",
    )
    assert [t["has_conflicts"] for t in again.snapshot_trackers()] == [True]


def _tracker(n, detail="CI passed", **kw):
    base = {"id": n, "repo": "org/repo", "pr_number": n, "pr_title": f"title {n}",
            "last_detail": detail, "active": True, "jobs": []}
    base.update(kw)
    return base


def test_status_marks_conflicts_and_never_folds_them():
    sts = [agent.status_from_tracker(_tracker(n)) for n in (1, 2, 3)]
    sts.append(agent.status_from_tracker(_tracker(4, has_conflicts=True)))
    lines = agent.format_status(sts).splitlines()
    assert lines[0] == "4 PRs: 4 passed; 1 with merge conflicts"
    assert any(l.startswith("passed") and "#4" in l and "[merge conflicts]" in l for l in lines)
    assert "passed (3): org/repo #1 #2 #3" in lines


def test_single_conflicting_pr_status_line_and_json_field():
    st = agent.status_from_tracker(_tracker(9, "CI failed", has_conflicts=True))
    assert "[merge conflicts]" in agent.status_line(st)
    assert asdict(st)["conflicts"] is True
    assert agent.status_from_tracker(_tracker(9)).conflicts is False
