from unittest.mock import MagicMock

from ghelper import graphql
from ghelper.cli import _count_approved_reviews, _pick_pr_status


def _suite(run_id, name, status="COMPLETED", conclusion="SUCCESS", created="2026-01-01T00:00:00Z"):
    return {
        "status": status,
        "conclusion": conclusion,
        "workflowRun": {
            "databaseId": run_id,
            "url": f"https://github.com/o/r/actions/runs/{run_id}",
            "createdAt": created,
            "workflow": {"databaseId": run_id * 10, "name": name},
        },
    }


def _repo_payload(suites, reviews=()):
    return {
        "nameWithOwner": "Kong/Kong-EE",
        "pullRequest": {
            "number": 7, "title": "t", "body": "b", "state": "OPEN", "merged": False,
            "mergedAt": None, "headRefName": "feat", "baseRefName": "master", "headRefOid": "abc",
            "author": {"login": "alice"},
            "labels": {"nodes": [{"name": "x"}]},
            "reviews": {"nodes": list(reviews)},
            "reviewThreads": {"nodes": [{"isResolved": True}, {"isResolved": False}, {"isResolved": False}]},
            "commits": {"nodes": [{"commit": {"checkSuites": {"nodes": suites}}}]},
        },
    }


def test_snapshot_matches_pygithub_shape():
    snap = graphql._build_snapshot(
        _repo_payload(
            [
                _suite(1, "Build", created="2026-01-01T00:00:00Z"),
                {"status": "COMPLETED", "conclusion": "SUCCESS", "workflowRun": None},
                _suite(2, "Lint", status="IN_PROGRESS", conclusion=None, created="2026-01-01T00:00:05Z"),
            ],
            reviews=[
                {"state": "APPROVED", "author": {"login": "a"}},
                {"state": "APPROVED", "author": {"login": "b"}},
                {"state": "CHANGES_REQUESTED", "author": {"login": "b"}},
            ],
        ),
        MagicMock(),
    )
    assert snap.base.repo.full_name == "Kong/Kong-EE"
    assert snap.user.login == "alice"
    assert snap.unresolved_threads == 2
    assert snap.head.sha == "abc" and snap.state == "open" and not snap.merged
    assert [l.name for l in snap.labels] == ["x"]
    assert [r.id for r in snap.runs] == [2, 1]  # newest first, non-workflow suites dropped
    assert (snap.runs[0].status, snap.runs[0].conclusion) == ("in_progress", None)
    assert snap.runs[1].conclusion == "success"
    assert _count_approved_reviews(snap) == 1
    assert _pick_pr_status(MagicMock(), snap, None, runs=snap.runs) == "CI pending"


def test_run_resolves_real_workflow_run_lazily():
    repo = MagicMock()
    snap = graphql._build_snapshot(_repo_payload([_suite(1, "Build")]), repo)
    run = snap.runs[0]
    repo.get_workflow_run.assert_not_called()
    run.rerun_failed_jobs()
    run.jobs()
    repo.get_workflow_run.assert_called_once_with(1)
    repo.get_workflow_run.return_value.rerun_failed_jobs.assert_called_once()


def test_fetch_batches_prs_into_one_request_and_omits_unresolved(monkeypatch):
    posts = []

    class Resp:
        def raise_for_status(self): pass
        def json(self):
            return {"data": {"p0": _repo_payload([_suite(1, "Build")]), "p1": {"pullRequest": None}}}

    class Session:
        headers = {}
        def post(self, url, json, timeout):
            posts.append(json["query"])
            return Resp()

    monkeypatch.setattr(graphql.requests, "Session", Session)
    out = graphql.fetch_pr_snapshots("tok", [("o/r", 1), ("o/r", 2), ("o/r", 1)], lambda n: MagicMock())
    assert len(posts) == 1
    assert list(out) == [("o/r", 1)]


def test_failed_batch_returns_nothing_so_callers_fall_back(monkeypatch):
    class Session:
        headers = {}
        def post(self, *a, **k):
            raise RuntimeError("boom")

    monkeypatch.setattr(graphql.requests, "Session", Session)
    assert graphql.fetch_pr_snapshots("tok", [("o/r", 1)], lambda n: MagicMock()) == {}
