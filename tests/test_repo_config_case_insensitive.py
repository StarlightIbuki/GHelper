from __future__ import annotations

import asyncio
import json
from pathlib import Path

import ghelper.server as server


def _make_server(tmp_path: Path) -> server.JSONRPCServer:
    return server.JSONRPCServer(
        token="x",
        cache_path=tmp_path / "c.json",
        session_path=tmp_path / "s.json",
        trackers_path=tmp_path / "t.json",
        repo_configs_path=tmp_path / "rc.json",
    )


def test_effective_ignore_matches_regardless_of_repo_casing(tmp_path):
    srv = _make_server(tmp_path)

    asyncio.run(srv._repo_config_set(repo="Kong/kong", ignore_jobs=["flaky-job"]))

    # A tracker whose `repo` field carries a different casing (e.g. from a
    # pasted URL, before GitHub's canonical full_name has been adopted)
    # must still resolve the ignore list saved under a different casing.
    tracker = {"repo": "kong/kong", "is_backport": False}
    assert srv._effective_ignore_for(tracker) == {"flaky-job"}

    tracker_upper = {"repo": "KONG/KONG", "is_backport": False}
    assert srv._effective_ignore_for(tracker_upper) == {"flaky-job"}


def test_repo_config_get_is_case_insensitive(tmp_path):
    srv = _make_server(tmp_path)

    asyncio.run(srv._repo_config_set(repo="kong/kong", ignore_jobs=["lint"]))
    result = asyncio.run(srv._repo_config_get(repo="Kong/Kong"))
    assert result["ignore_jobs"] == ["lint"]


def test_repo_config_set_recomputes_trackers_with_different_casing(tmp_path):
    srv = _make_server(tmp_path)
    srv._trackers.append({
        "id": 1,
        "repo": "Kong/kong",
        "is_backport": False,
        "jobs": [
            {"name": "flaky-job", "status": "completed", "conclusion": "failure"},
            {"name": "build", "status": "completed", "conclusion": "success"},
        ],
        "last_detail": "CI failed",
    })

    asyncio.run(srv._repo_config_set(repo="kong/kong", ignore_jobs=["flaky-job"]))

    tracker = srv._trackers[0]
    assert tracker["last_action"] == "status-recomputed"
    assert "failed" not in tracker["last_detail"].lower()


def test_load_repo_configs_merges_legacy_mixed_case_keys(tmp_path):
    rc_path = tmp_path / "rc.json"
    rc_path.write_text(
        json.dumps({
            "Kong/kong": {"ignore_jobs": ["a"]},
            "kong/kong": {"ignore_jobs": ["b"]},
        }),
        encoding="utf-8",
    )
    srv = _make_server(tmp_path)
    assert list(srv._repo_configs.keys()) == ["kong/kong"]
