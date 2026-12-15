import asyncio
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

from ghelper.cli import _pick_pr_status
from ghelper.server import JSONRPCServer


def _pr(merged=False, state="open"):
    return SimpleNamespace(merged=merged, merged_at=None, state=state, head=SimpleNamespace(sha="abc"))


def _run(status="completed", conclusion="success", name="ci"):
    return SimpleNamespace(status=status, conclusion=conclusion, name=name)


def test_pick_pr_status_uses_supplied_runs_without_api_call():
    repo = MagicMock()
    assert _pick_pr_status(repo, _pr(), None, runs=[_run()]) == "CI passed"
    assert _pick_pr_status(repo, _pr(), None, runs=[_run(conclusion="failure")]) == "CI failed"
    assert _pick_pr_status(repo, _pr(), None, runs=[]) == "CI unavailable"
    repo.get_workflow_runs.assert_not_called()


def test_pick_pr_status_still_fetches_runs_when_not_supplied():
    repo = MagicMock()
    repo.get_workflow_runs.return_value = [_run(status="in_progress")]
    assert _pick_pr_status(repo, _pr()) == "CI pending"
    repo.get_workflow_runs.assert_called_once()


def test_trackers_are_updated_in_parallel(tmp_path):
    srv = JSONRPCServer(
        cache_path=tmp_path / "cache.jsonl",
        session_path=tmp_path / "sessions.json",
        trackers_path=tmp_path / "trackers.json",
        repo_configs_path=tmp_path / "repo-configs.json",
    )
    active = 0
    peak = 0
    lock = threading.Lock()

    def slow_update(tracker, snapshot=None):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.2)
        with lock:
            active -= 1
        return True

    srv._update_tracker = slow_update
    trackers = [{"id": i, "interval_seconds": 60} for i in range(8)]
    start = time.time()
    asyncio.run(srv._update_trackers_concurrently(trackers))
    assert time.time() - start < 1.0
    assert peak > 1
    assert all(t["next_check_ts"] > time.time() for t in trackers)
