from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from ghelper import backports as bp
from ghelper import graphql
from ghelper.backport_store import BackportStore
from ghelper.server import JSONRPCError, JSONRPCServer

REPO = "Kong/kong-ee"
PR_URL = "https://github.com/Kong/kong-ee/pull/%d"
LABELS = ["backport release/3.9", "backport release/3.8"]
ISO = "2026-12-01T10:00:00Z"
MERGED_AT = bp.parse_iso(ISO)


# ---------------------------------------------------------------- graphql ----

def payload(xrefs=None, labeled=None, comments=None, refs=None, resolved=True):
    data = {"nameWithOwner": REPO}
    for i, exists in enumerate(refs or []):
        data["branch%d" % i] = {"name": "x"} if exists else None
    data["pullRequest"] = {
        "labels": {"nodes": [{"name": n} for n in LABELS]},
        "labeled": {"nodes": labeled or []},
        "xrefs": {"nodes": xrefs or []},
        "comments": {"nodes": [{"body": b} for b in (comments or [])]},
    } if resolved else None
    return data


def xref(number, base, repo=REPO, merged=False, state="OPEN", body="Backport of #100"):
    return {"source": {
        "number": number, "url": PR_URL % number, "state": state, "merged": merged,
        "baseRefName": base, "headRefName": "bot/%d" % number, "title": "t", "body": body,
        "repository": {"nameWithOwner": repo},
    }}


def test_observation_shape():
    obs = graphql.parse_backport_observation(
        payload(
            xrefs=[xref(7, "release/3.9"), xref(8, "release/3.8", merged=True, state="MERGED"),
                   xref(9, "release/3.9", repo="other/repo"), {}, xref(7, "release/3.9")],
            labeled=[{"createdAt": ISO, "label": {"name": LABELS[0]}},
                     {"createdAt": "2026-12-02T10:00:00Z", "label": {"name": LABELS[0]}}],
            comments=["hi"], refs=[True, False],
        ),
        ["release/3.9", "release/3.8"],
    )
    assert [(c["number"], c["state"], c["base"]) for c in obs["candidates"]] == [
        (7, "open", "release/3.9"), (8, "merged", "release/3.8")]
    assert obs["labels"] == LABELS
    assert obs["labeled_at"] == {LABELS[0]: bp.parse_iso("2026-12-02T10:00:00Z")}  # latest labelling wins
    assert obs["branches"] == {"release/3.9": True, "release/3.8": False}
    assert obs["comments"] == ["hi"]


def test_unresolved_pr_is_none_not_an_empty_observation():
    assert graphql.parse_backport_observation(payload(resolved=False), []) is None


class FakeSession:
    def __init__(self, data):
        self.data, self.queries = data, []

    def post(self, url, json=None, timeout=None):
        self.queries.append(json["query"])
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"data": self.data})


def test_chunk_query_checks_branches_and_drops_unresolved_sources():
    session = FakeSession({"s0": payload(refs=[True]), "s1": payload(resolved=False)})
    out = graphql._fetch_backport_chunk(
        session, [((REPO, 100), ['release/3.9"x']), ((REPO, 101), [])])
    assert list(out) == [(REPO.lower(), 100)]
    query = session.queries[0]
    assert 'ref(qualifiedName: "refs/heads/release/3.9\\"x")' in query  # branch names are escaped
    assert "pullRequest(number: 100)" in query and "pullRequest(number: 101)" in query


def test_chunk_skips_malformed_repo_names():
    session = FakeSession({})
    assert graphql._fetch_backport_chunk(session, [(("bad repo/x", 1), [])]) == {}
    assert session.queries == []


# ------------------------------------------------------------------ store ----

def make_store(tmp_path, cfg=None):
    return BackportStore(tmp_path / "bp.json", lambda repo: bp.settings_from_config(cfg or {}, repo))


def ensure(store, number=100, labels=LABELS, **kw):
    return store.ensure_group(
        REPO, number, url=PR_URL % number, title="fix: x", pr_type=kw.pop("pr_type", "fix"),
        labels=labels, merged_at=kw.pop("merged_at", time.time()), **kw)


def test_store_creates_once_and_survives_restart(tmp_path):
    store = make_store(tmp_path)
    assert ensure(store)["id"] == "kong/kong-ee#100"
    assert ensure(store) is None
    reloaded = make_store(tmp_path)
    assert [g["id"] for g in reloaded.snapshot()] == ["kong/kong-ee#100"]
    assert reloaded.known(REPO, 100)


def test_store_does_not_create_for_unqualified_prs(tmp_path):
    store = make_store(tmp_path, {"backport": {"types": ["fix"]}})
    assert ensure(store, labels=["bug"]) is None
    assert ensure(store, pr_type="feat") is None
    assert store.snapshot() == []


def test_removed_group_is_not_recreated_even_after_restart(tmp_path):
    store = make_store(tmp_path)
    ensure(store)
    assert store.remove("kong/kong-ee#100")
    assert ensure(make_store(tmp_path)) is None


def test_dismissing_every_target_completes_the_group_and_stops_polling(tmp_path):
    store = make_store(tmp_path)
    ensure(store)
    assert [g["id"] for g in store.pending()] == ["kong/kong-ee#100"]
    assert store.dismiss("kong/kong-ee#100", "release/3.9")
    assert store.pending()
    assert store.dismiss("kong/kong-ee#100", "release/3.8")
    assert store.pending() == []
    assert not store.dismiss("kong/kong-ee#100", "release/3.8")
    assert not store.dismiss("nope", "x")


def test_corrupt_store_file_starts_empty(tmp_path):
    (tmp_path / "bp.json").write_text("{not json")
    assert make_store(tmp_path).snapshot() == []


# ----------------------------------------------------------------- server ----

def build_server(tmp_path, backport_cfg=None, repos_cfg=None):
    cfg = {}
    if backport_cfg is not None:
        cfg["backport"] = backport_cfg
    if repos_cfg is not None:
        cfg["repos"] = repos_cfg
    (tmp_path / "user.json").write_text(json.dumps(cfg))
    srv = JSONRPCServer(
        token=None,
        cache_path=tmp_path / "cache.json",
        session_path=tmp_path / "sessions.json",
        trackers_path=tmp_path / "trackers.json",
        repo_configs_path=tmp_path / "rc.json",
        user_config_path=tmp_path / "user.json",
    )
    srv.token = "t"
    srv._gh = MagicMock()
    return srv


def snapshot(number=100, base="main", merged=True, labels=LABELS, title="fix: thing", head="feat"):
    return SimpleNamespace(
        number=number, title=title, body="", state="closed" if merged else "open", merged=merged,
        merged_at=ISO if merged else None, mergeable=None,
        head=SimpleNamespace(ref=head, sha="abc"),
        base=SimpleNamespace(ref=base, repo=SimpleNamespace(full_name=REPO)),
        labels=[SimpleNamespace(name=n) for n in labels],
        closing_issues=[], runs=[], get_reviews=lambda: [],
    )


def track(srv, number=100):
    tracker = srv.submit_tracker_sync(PR_URL % number)
    return next(t for t in srv._trackers if t["id"] == tracker["id"])


def test_merged_labelled_pr_gets_a_group_with_no_backport_pr_at_all(tmp_path):
    srv = build_server(tmp_path)
    srv._update_tracker(track(srv), snapshot())
    (group,) = srv.backports.snapshot()
    assert group["source_number"] == 100 and group["merged_at"] == MERGED_AT
    assert {b: t["status"] for b, t in group["targets"].items()} == {
        "release/3.9": bp.WAITING, "release/3.8": bp.WAITING}
    assert all(t["pr_number"] == 0 for t in group["targets"].values())
    listed = asyncio.run(srv._tracker_list())["backport_groups"][0]
    assert listed["id"] == group["id"] and listed["member_ids"] == [srv._trackers[0]["id"]]


@pytest.mark.parametrize("kwargs", [
    {"merged": False},
    {"labels": ["bug"]},
    {"base": "release/3.9"},
], ids=["still-open", "no-backport-label", "is-itself-a-backport"])
def test_no_group_for(tmp_path, kwargs):
    srv = build_server(tmp_path)
    srv._update_tracker(track(srv), snapshot(**kwargs))
    assert srv.backports.snapshot() == []


def test_group_is_not_recreated_on_every_poll(tmp_path):
    srv = build_server(tmp_path)
    tracker = track(srv)
    srv._update_tracker(tracker, snapshot())
    srv.backports.dismiss("kong/kong-ee#100", "release/3.9")
    srv._update_tracker(tracker, snapshot())
    assert srv.backports.snapshot()[0]["targets"]["release/3.9"]["status"] == bp.DISMISSED


def seed_group(srv, merged_ago=3600):
    srv.backports.ensure_group(
        REPO, 100, url=PR_URL % 100, title="fix: thing", pr_type="fix", labels=LABELS,
        merged_at=time.time() - merged_ago)


def observation(**kw):
    obs = {"labels": LABELS, "labeled_at": {}, "candidates": [], "branches": {}, "comments": []}
    obs.update(kw)
    return obs


def pr_candidate(number, base, state="open"):
    return {"number": number, "url": PR_URL % number, "state": state, "base": base,
            "head": "bot/x", "title": "t", "body": "Backport of #100"}


def run_poll(srv, monkeypatch, obs):
    calls = []

    def fake_fetch(token, wanted):
        calls.append(dict(wanted))
        return obs

    monkeypatch.setattr("ghelper.server.fetch_backport_observations", fake_fetch)
    asyncio.run(srv._poll_backport_groups())
    return calls


def statuses(srv):
    return {b: t["status"] for b, t in srv.backports.snapshot()[0]["targets"].items()}


def test_poll_marks_missing_and_auto_tracks_the_ones_that_exist(tmp_path, monkeypatch):
    srv = build_server(tmp_path)
    seed_group(srv)
    calls = run_poll(srv, monkeypatch, {(REPO.lower(), 100): observation(
        candidates=[pr_candidate(7, "release/3.9")], branches={"release/3.8": False})})
    assert calls == [{(REPO, 100): ["release/3.9", "release/3.8"]}]
    assert statuses(srv) == {"release/3.9": bp.CREATED, "release/3.8": bp.MISSING}
    assert "does not exist" in srv.backports.snapshot()[0]["targets"]["release/3.8"]["reason"]
    assert [t["target"] for t in srv._trackers] == [(PR_URL % 7).lower()]
    assert any("missing release/3.8" in e for e in srv.snapshot_events())


def test_auto_track_can_be_turned_off(tmp_path, monkeypatch):
    srv = build_server(tmp_path, {"auto_track": False})
    seed_group(srv)
    run_poll(srv, monkeypatch, {(REPO.lower(), 100): observation(candidates=[pr_candidate(7, "release/3.9")])})
    assert statuses(srv)["release/3.9"] == bp.CREATED
    assert srv._trackers == []


def test_a_removed_auto_tracked_pr_is_not_tracked_again(tmp_path, monkeypatch):
    srv = build_server(tmp_path)
    seed_group(srv)
    obs = {(REPO.lower(), 100): observation(candidates=[pr_candidate(7, "release/3.9")])}
    run_poll(srv, monkeypatch, obs)
    srv.remove_tracker_sync(srv._trackers[0]["id"])
    run_poll(srv, monkeypatch, obs)
    assert srv._trackers == []


def test_unresolved_source_never_turns_into_missing(tmp_path, monkeypatch):
    srv = build_server(tmp_path)
    seed_group(srv)
    run_poll(srv, monkeypatch, {})
    assert set(statuses(srv).values()) == {bp.WAITING}


def test_missing_target_recovers_when_the_pr_shows_up_later(tmp_path, monkeypatch):
    srv = build_server(tmp_path)
    seed_group(srv)
    key = (REPO.lower(), 100)
    run_poll(srv, monkeypatch, {key: observation()})
    assert set(statuses(srv).values()) == {bp.MISSING}
    run_poll(srv, monkeypatch, {key: observation(candidates=[pr_candidate(7, "release/3.9")])})
    assert statuses(srv) == {"release/3.9": bp.CREATED, "release/3.8": bp.MISSING}
    assert any("recovered release/3.9" in e for e in srv.snapshot_events())


def test_find_query_search_runs_only_for_overdue_targets_and_is_throttled(tmp_path, monkeypatch):
    srv = build_server(tmp_path, {"find_query": 'base:{branch} head:bot/{n}'})
    seed_group(srv, merged_ago=3600)
    srv.backports.ensure_group(
        REPO, 101, url=PR_URL % 101, title="x", pr_type="fix", labels=["backport release/3.9"],
        merged_at=time.time())  # fresh: still inside grace
    srv._gh.search_issues.return_value = [SimpleNamespace(
        number=55, html_url=PR_URL % 55, state="open", pull_request=SimpleNamespace(merged_at=None))]
    key = (REPO.lower(), 100)
    fresh = (REPO.lower(), 101)
    run_poll(srv, monkeypatch, {key: observation(), fresh: observation(labels=["backport release/3.9"])})
    queries = [c.args[0] for c in srv._gh.search_issues.call_args_list]
    assert sorted(queries) == [
        "repo:Kong/kong-ee is:pr base:release/3.8 head:bot/100",
        "repo:Kong/kong-ee is:pr base:release/3.9 head:bot/100",
    ]
    assert statuses(srv) == {"release/3.9": bp.CREATED, "release/3.8": bp.CREATED}  # search results are trusted
    srv._gh.search_issues.reset_mock()
    run_poll(srv, monkeypatch, {key: observation()})
    srv._gh.search_issues.assert_not_called()


def test_search_that_finds_nothing_is_retried_only_after_the_throttle_window(tmp_path, monkeypatch):
    srv = build_server(tmp_path, {"find_query": "base:{branch} head:bot/{n}"})
    seed_group(srv)
    srv._gh.search_issues.return_value = []
    obs = {(REPO.lower(), 100): observation()}
    run_poll(srv, monkeypatch, obs)
    assert srv._gh.search_issues.call_count == 2  # one per overdue branch
    run_poll(srv, monkeypatch, obs)
    assert srv._gh.search_issues.call_count == 2
    with srv.backports._lock:
        for target in srv.backports._groups["kong/kong-ee#100"]["targets"].values():
            target["searched_at"] = time.time() - 601
    run_poll(srv, monkeypatch, obs)
    assert srv._gh.search_issues.call_count == 4
    assert set(statuses(srv).values()) == {bp.MISSING}


def test_no_find_query_means_no_search(tmp_path, monkeypatch):
    srv = build_server(tmp_path)
    seed_group(srv)
    run_poll(srv, monkeypatch, {(REPO.lower(), 100): observation()})
    srv._gh.search_issues.assert_not_called()


# ------------------------------------------------------------- discovery ----

def issue(number, title="fix: thing", labels=LABELS):
    return SimpleNamespace(
        number=number, title=title, html_url=PR_URL % number,
        labels=[SimpleNamespace(name=n) for n in labels])


def test_discovery_is_off_by_default(tmp_path):
    srv = build_server(tmp_path, repos_cfg={REPO: {}})
    assert srv._discover_backport_sources() == 0
    srv._gh.search_issues.assert_not_called()


def test_discovery_tracks_new_labelled_prs_and_the_poll_then_creates_their_groups(tmp_path):
    srv = build_server(tmp_path, {"auto_discover": True, "types": ["fix"]}, repos_cfg={REPO: {}})
    srv._gh.search_issues.return_value = [
        issue(100),
        issue(101, labels=["bug"]),
        issue(102, title="chore(backport): fix: thing"),
        issue(103, title="feat: shiny"),
    ]
    assert srv._discover_backport_sources() == 1
    query = srv._gh.search_issues.call_args.args[0]
    assert query.startswith("repo:Kong/kong-ee is:pr is:merged merged:>=") and query.endswith("author:@me")
    assert [t["target"] for t in srv._trackers] == [(PR_URL % 100).lower()]
    srv._update_tracker(srv._trackers[0], snapshot())
    assert [g["id"] for g in srv.backports.snapshot()] == ["kong/kong-ee#100"]


def test_discovery_skips_prs_with_a_group_or_a_removed_group_or_an_existing_tracker(tmp_path):
    srv = build_server(tmp_path, {"auto_discover": True}, repos_cfg={REPO: {}})
    seed_group(srv)
    srv.backports.ensure_group(REPO, 101, url=PR_URL % 101, title="x", pr_type="fix", labels=LABELS, merged_at=time.time())
    srv.backports.remove("kong/kong-ee#101")
    srv.submit_tracker_sync(PR_URL % 102)
    srv._gh.search_issues.return_value = [issue(100), issue(101), issue(102)]
    assert srv._discover_backport_sources() == 0
    assert len(srv._trackers) == 1


def test_discovery_uses_repos_of_existing_trackers_and_a_custom_query(tmp_path):
    srv = build_server(tmp_path, {"auto_discover": True, "discover_query": "assignee:@me", "lookback_days": 7})
    tracker = track(srv, 1)
    tracker["repo"] = REPO
    srv._gh.search_issues.return_value = []
    srv._discover_backport_sources()
    query = srv._gh.search_issues.call_args.args[0]
    assert query.endswith("assignee:@me") and "repo:Kong/kong-ee" in query
    since = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 7 * 86400))
    assert "merged:>=" + since in query


def test_discovery_is_per_repo(tmp_path):
    srv = build_server(tmp_path, repos_cfg={REPO: {"backport": {"auto_discover": True}}, "o/other": {}})
    srv._gh.search_issues.return_value = []
    srv._discover_backport_sources()
    assert [c.args[0].split()[0] for c in srv._gh.search_issues.call_args_list] == ["repo:Kong/kong-ee"]


def test_discovery_search_error_is_not_fatal(tmp_path):
    srv = build_server(tmp_path, {"auto_discover": True}, repos_cfg={REPO: {}})
    srv._gh.search_issues.side_effect = RuntimeError("rate limited")
    assert srv._discover_backport_sources() == 0


def test_tick_only_sweeps_and_polls_on_their_own_schedule(tmp_path, monkeypatch):
    srv = build_server(tmp_path)
    calls = []
    monkeypatch.setattr(srv, "_discover_backport_sources", lambda: calls.append("sweep") or 0)

    async def fake_poll():
        calls.append("poll")

    monkeypatch.setattr(srv, "_poll_backport_groups", fake_poll)
    asyncio.run(srv._backport_tick())
    asyncio.run(srv._backport_tick())
    assert calls == ["sweep", "poll"]
    srv._backport_next_poll = 0.0
    asyncio.run(srv._backport_tick())
    assert calls == ["sweep", "poll", "poll"]
    srv._gh = None
    srv._backport_next_poll = 0.0
    asyncio.run(srv._backport_tick())
    assert calls == ["sweep", "poll", "poll"]


# ------------------------------------------------------------------- rpc ----

def test_rpc_dismiss_remove_and_refresh(tmp_path):
    srv = build_server(tmp_path)
    seed_group(srv)
    gid = "kong/kong-ee#100"
    assert asyncio.run(srv._dispatch_method("backportGroupDismiss", gid, "release/3.9")) == {"ok": True}
    with pytest.raises(JSONRPCError):
        asyncio.run(srv._backport_group_dismiss(gid, "release/3.9"))
    srv._backport_next_poll = 9e12
    asyncio.run(srv._backport_group_refresh())
    assert srv._backport_next_poll == 0.0
    assert asyncio.run(srv._backport_group_remove(gid)) == {"ok": True}
    with pytest.raises(JSONRPCError):
        asyncio.run(srv._backport_group_remove(gid))
    assert asyncio.run(srv._tracker_list())["backport_groups"] == []
    methods = asyncio.run(srv._list_methods())["methods"]
    assert {"backportGroupDismiss", "backportGroupRemove", "backportGroupRefresh"} <= set(methods)
