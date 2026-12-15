from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from ghelper import agent
from ghelper.cli import _parse_grep_spec


# ---------------------------------------------------------------------------
# refs
# ---------------------------------------------------------------------------

def test_resolve_ref_forms():
    assert agent.resolve_ref("Kong/kong-ee#12") == ("Kong/kong-ee", 12)
    assert agent.resolve_ref("https://github.com/Kong/kong-ee/pull/12/files") == ("Kong/kong-ee", 12)
    assert agent.resolve_ref("#12", default_repo="a/b") == ("a/b", 12)
    assert agent.resolve_ref("12", default_repo="a/b") == ("a/b", 12)


def test_resolve_bare_number_uses_the_unique_tracked_repo():
    assert agent.resolve_ref("7", tracked=[("a/b", 7), ("a/b", 8)]) == ("a/b", 7)
    with pytest.raises(agent.RefError, match="more than one repo"):
        agent.resolve_ref("7", tracked=[("a/b", 7), ("c/d", 7)])


def test_resolve_bare_number_falls_back_to_git_then_errors(monkeypatch):
    monkeypatch.setattr(agent, "repo_from_git", lambda cwd=None: "x/y")
    assert agent.resolve_ref("5") == ("x/y", 5)
    monkeypatch.setattr(agent, "repo_from_git", lambda cwd=None: None)
    with pytest.raises(agent.RefError, match="repo unknown"):
        agent.resolve_ref("5")
    with pytest.raises(agent.RefError, match="not a PR reference"):
        agent.resolve_ref("banana")


def test_tracker_key_falls_back_to_target_before_first_poll():
    assert agent.tracker_key({"target": "https://github.com/Org/Repo/pull/9"}) == ("org/repo", 9)
    assert agent.tracker_key({"repo": "Org/Repo", "pr_number": 3}) == ("org/repo", 3)
    assert agent.tracker_key({"target": "https://github.com/Org/Repo/actions/runs/1"}) is None


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------

def _tracker(n=1, detail="CI passed", **kw):
    base = {"id": n, "repo": "org/repo", "pr_number": n, "pr_title": f"title {n}",
            "last_detail": detail, "active": True, "jobs": []}
    base.update(kw)
    return base


FAILED_RUN = {"id": 900, "name": "Build", "conclusion": "failure", "status": "completed",
              "failed_jobs": ["unit", "lint"]}


def test_failed_tracker_lists_failing_jobs_and_run():
    s = agent.status_from_tracker(_tracker(2, "CI failed", jobs=[FAILED_RUN]))
    assert s.word == "failed"
    assert [(r.id, r.jobs) for r in s.failing] == [(900, ["unit", "lint"])]
    line = agent.status_line(s)
    assert "org/repo#2" in line and "unit, lint" in line and "run 900" in line


def test_passing_tracker_reports_no_failing_runs_even_with_stale_failed_jobs():
    s = agent.status_from_tracker(_tracker(2, "CI passed", jobs=[dict(FAILED_RUN, conclusion="success")]))
    assert s.failing == []


def test_ignored_jobs_are_not_reported_as_failing():
    t = _tracker(2, "CI failed", jobs=[
        dict(FAILED_RUN, id=1, failed_jobs=["Did manager approve this backport?"]),
        dict(FAILED_RUN, id=2, failed_jobs=["unit"]),
    ])
    configs = {"Org/Repo": {"ignore_jobs": ["Did manager approve this backport?"]}}
    s = agent.status_from_tracker(t, configs)
    assert [r.id for r in s.failing] == [2]


def test_format_status_folds_passing_and_expands_failing():
    sts = [agent.status_from_tracker(_tracker(1, "CI failed", jobs=[FAILED_RUN]))]
    sts += [agent.status_from_tracker(_tracker(n, "CI passed")) for n in (2, 3, 4)]
    sts += [agent.status_from_tracker(_tracker(5, "CI pending"))]
    text = agent.format_status(sts)
    lines = text.splitlines()
    assert lines[0] == "5 PRs: 1 failed, 1 pending, 3 passed"
    assert any(l.startswith("failed") and "#1" in l for l in lines)
    assert any(l.startswith("pending") and "#5" in l for l in lines)
    assert "passed (3): org/repo #2 #3 #4" in lines
    assert "title 2" not in text  # folded entries carry no titles
    only = agent.format_status(sts, failing_only=True)
    assert "pending" not in only.splitlines()[1:] and "passed (3)" not in only
    assert "#1" in only


def test_single_pr_status_has_no_summary_header():
    text = agent.format_status([agent.status_from_tracker(_tracker(1, "CI passed"))])
    assert text.count("\n") == 0 and text.startswith("passed")


def test_stale_tracker_data_is_flagged_but_live_is_not():
    old = agent.status_from_tracker(_tracker(1, last_updated=time.time() - 3 * 3600))
    assert "3h old" in agent.format_status([old])
    old.source = "live"
    assert "old" not in agent.format_status([old])


def test_collect_statuses_reads_trackers_without_a_client():
    got = agent.collect_statuses(["org/repo#1", "1"], [_tracker(1, "CI failed", jobs=[FAILED_RUN])])
    assert [s.ref for s in got.statuses] == ["org/repo#1", "org/repo#1"]
    assert got.statuses[0].source == "tracker"


def test_collect_statuses_untracked_without_token_uses_cache_then_says_so():
    cache = {"prs": {"a/b#9": {"detail": "CI passed", "title": "cached", "ts": time.time()}}}
    got = agent.collect_statuses(["a/b#9", "a/b#10"], [], cache=cache)
    assert got.statuses[0].source == "cache" and got.statuses[0].word == "passed"
    assert "no GitHub token" in got.statuses[1].error


def test_collect_statuses_no_trackers_gives_a_hint():
    got = agent.collect_statuses([], [])
    assert got.statuses == [] and "No PRs tracked" in got.notes[0]


def test_collect_statuses_reports_bad_refs_as_notes():
    got = agent.collect_statuses(["banana"], [])
    assert got.statuses == [] and "not a PR reference" in got.notes[0]


# ---------------------------------------------------------------------------
# excerpts
# ---------------------------------------------------------------------------

def _log(*lines):
    return "\n".join(lines) + "\n"


def test_excerpt_picks_failure_blocks_not_setup_noise():
    noise = [f"setup line {i}" for i in range(500)]
    text = _log(*noise, "Failure → spec/foo_spec.lua @ 10", "expected 1 got 2", *noise[:300], "1 success / 1 failure")
    ex = agent.build_excerpt(text)
    assert ex.total_lines == 803
    body = "\n".join(ex.lines)
    assert "501: Failure → spec/foo_spec.lua @ 10" in body and "502: expected 1 got 2" in body
    assert len(ex.lines) < 15


def test_excerpt_prefers_exit_code_error_over_an_unrelated_earlier_error():
    # A continue-on-error step earlier in the job also logs ##[error]; the failing
    # step is the one that ends in "Process completed with exit code".
    text = _log(
        "##[group]Run actions/download-artifact",
        "##[endgroup]",
        "##[error]Unable to download artifact(s): not found",
        "##[group]Run make test",
        "make test",
        "##[endgroup]",
        "compiling",
        "linking failed: missing symbol foo",
        "##[error]Process completed with exit code 2.",
    )
    ex = agent.build_excerpt(text)
    body = "\n".join(ex.lines)
    assert "linking failed: missing symbol foo" in body
    assert "Process completed with exit code 2" in body
    assert "Unable to download" not in body
    assert "make test" not in body  # step header block is not output


def test_excerpt_without_any_marker_is_the_log_tail():
    ex = agent.build_excerpt(_log(*[f"l{i}" for i in range(200)]))
    assert ex.lines[0].startswith("161: l160") and ex.lines[-1].startswith("200: l199")


def test_excerpt_with_user_grep_uses_context_and_ignores_auto_markers():
    text = _log("FAIL auto-marker", "a", "b", "needle", "c", "d", "e")
    ex = agent.build_excerpt(text, _parse_grep_spec("needle +1 -1"))
    assert ex.lines == ["3: b", "4: needle", "5: c"]


def test_excerpt_grep_maps_offsets_for_crlf_logs():
    ex = agent.build_excerpt("one\r\ntwo\r\nneedle\r\nfour\r\n", _parse_grep_spec("needle"))
    assert ex.lines == ["3: needle"]


def test_excerpt_folds_repeats_drops_blanks_and_clips_long_lines():
    text = _log("FAIL x", "retrying", "retrying", "retrying", "", "y" * 1000)
    ex = agent.build_excerpt(text)
    assert "2: retrying  (x3)" in ex.lines
    assert not any(l.endswith(": ") for l in ex.lines)
    long = next(l for l in ex.lines if l.startswith("6:"))
    assert len(long) < 300 and "+760 chars" in long


def test_excerpt_cap_keeps_first_failure_and_the_summary():
    fails = [f"FAIL spec_{i}" for i in range(100)]
    text = _log(*[f"filler {i}\n{f}\nfiller" for i, f in enumerate(fails)], "SUMMARY 100 failed")
    ex = agent.build_excerpt(text, None, max_lines=20)
    assert len(ex.lines) == 20
    assert "FAIL spec_0" in ex.lines[0] or "FAIL spec_0" in "\n".join(ex.lines[:5])
    assert "SUMMARY 100 failed" in ex.lines[-1]
    assert ex.omitted > 0 and "omitted" in "\n".join(ex.lines)


def test_excerpt_of_empty_log_is_empty():
    assert agent.build_excerpt("").lines == []


# ---------------------------------------------------------------------------
# fetch_failure
# ---------------------------------------------------------------------------

def _job(id_, name, conclusion="failure", steps=("Run Tests",)):
    return SimpleNamespace(
        id=id_, name=name, conclusion=conclusion, logs_url=f"https://x/{id_}",
        steps=[SimpleNamespace(name=s, conclusion="failure") for s in steps],
    )


@pytest.fixture
def fake_logs(monkeypatch):
    calls = []
    log = (
        "2026-12-15T07:00:00.1234567Z \x1b[31mFAIL\x1b[0m spec/a_spec.lua:1: boom\n"
        "2026-12-15T07:00:01.0000000Z detail\n"
    ).encode()

    def download(url, token):
        calls.append(url)
        return log

    monkeypatch.setattr(agent, "_download_binary", download)
    monkeypatch.setattr(agent, "_get_repo_log_filter", lambda repo: "")
    return calls


def _failing_status(jobs):
    run = SimpleNamespace(name="Build", jobs=lambda: jobs)
    s = agent.PRStatus("org/repo", 1, detail="CI failed", failing=[agent.RunInfo(900, "Build", "failure")])
    s._run_objs[900] = run
    return s


def test_fetch_failure_cleans_log_names_other_jobs_and_caches_on_disk(fake_logs, tmp_path):
    jobs = [_job(11, "Busted / Runner 5"), _job(12, "PDK tests"), _job(13, "lint", "success")]
    s = _failing_status(jobs)
    f = agent.fetch_failure(None, "tok", s, out_dir=str(tmp_path))
    assert f.job == "Busted / Runner 5" and f.steps == ["Run Tests"]
    assert f.other_jobs == ["PDK tests"]
    assert f.excerpt.lines == ["1: FAIL spec/a_spec.lua:1: boom", "2: detail"]
    assert (tmp_path / "org__repo__job-11.log").read_text().startswith("FAIL spec/a_spec.lua")

    agent.fetch_failure(None, "tok", s, out_dir=str(tmp_path))
    assert len(fake_logs) == 1  # second call read the saved log


def test_fetch_failure_job_filter_and_no_match(fake_logs, tmp_path):
    s = _failing_status([_job(11, "Busted / Runner 5"), _job(12, "PDK tests")])
    f = agent.fetch_failure(None, "tok", s, job="pdk", out_dir=str(tmp_path))
    assert f.job == "PDK tests"
    f = agent.fetch_failure(None, "tok", s, job="nope", out_dir=str(tmp_path))
    assert f.excerpt is None and "no failed job matches" in f.note


def test_fetch_failure_without_a_recorded_run_says_how_to_proceed(fake_logs):
    s = agent.PRStatus("org/repo", 1, detail="CI failed")
    assert "--live" in agent.fetch_failure(None, "tok", s).note


def test_default_log_dir_is_pruned_but_a_given_one_is_not(monkeypatch, tmp_path, fake_logs):
    default = tmp_path / "default"
    default.mkdir()
    old = default / "stale.log"
    old.write_text("x")
    import os
    os.utime(old, (1, 1))
    monkeypatch.setenv("GHELPER_LOG_DIR", str(default))
    agent.load_job_log(_job(1, "j"), "org/repo", "tok")
    assert not old.exists()

    given = tmp_path / "given"
    given.mkdir()
    keep = given / "stale.log"
    keep.write_text("x")
    os.utime(keep, (1, 1))
    agent.load_job_log(_job(2, "j"), "org/repo", "tok", str(given))
    assert keep.exists()


def test_failure_serialises_without_copying_live_run_objects(fake_logs, tmp_path):
    import threading
    from dataclasses import asdict

    s = _failing_status([_job(11, "Busted / Runner 5")])
    s._run_objs[900].unpicklable = threading.Lock()  # asdict would deep-copy this and raise
    f = agent.fetch_failure(None, "tok", s, out_dir=str(tmp_path))
    data = asdict(f)
    assert data["job"] == "Busted / Runner 5" and "_run_objs" not in json.dumps(data, default=str)


def test_format_failures_layout(fake_logs, tmp_path):
    s = _failing_status([_job(11, "Busted / Runner 5"), _job(12, "PDK tests")])
    f = agent.fetch_failure(None, "tok", s, out_dir=str(tmp_path))
    text = agent.format_failures([f], ["a note"])
    lines = text.splitlines()
    assert lines[0].startswith("failed  org/repo#1")
    assert "job: Busted / Runner 5 (failure) · step: Run Tests" in lines
    assert "also failed: PDK tests" in lines
    assert any(l.startswith("log: ") and "(2 lines)" in l for l in lines)
    assert "1: FAIL spec/a_spec.lua:1: boom" in lines and lines[-1] == "a note"


def test_collect_failures_defaults_to_failing_tracked_prs(fake_logs, tmp_path, monkeypatch):
    jobs = [_job(11, "Busted / Runner 5")]
    monkeypatch.setattr(
        agent, "_get_repo_lazy",
        lambda g, repo: SimpleNamespace(get_workflow_run=lambda rid: SimpleNamespace(name="Build", jobs=lambda: jobs)),
    )
    trackers = [_tracker(1, "CI passed"), _tracker(2, "CI failed", jobs=[FAILED_RUN])]
    failures, notes = agent.collect_failures([], trackers, g=object(), token="t", out_dir=str(tmp_path))
    assert [f.status.number for f in failures] == [2]
    assert failures[0].job == "Busted / Runner 5"

    failures, notes = agent.collect_failures([], [_tracker(1, "CI passed")], g=object(), token="t")
    assert failures == [] and "No tracked PR is failing" in notes[0]


def test_collect_failures_for_a_passing_pr_is_just_its_status():
    failures, _ = agent.collect_failures(["1"], [_tracker(1, "CI passed")], g=None)
    assert failures[0].excerpt is None
    assert agent.format_failures(failures).startswith("passed")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def test_cli_status_and_failures(monkeypatch):
    from click.testing import CliRunner

    from ghelper.cli import main

    trackers = [_tracker(1, "CI failed", jobs=[FAILED_RUN]), _tracker(2, "CI passed")]
    monkeypatch.setattr(agent, "load_trackers", lambda *a, **k: trackers)
    monkeypatch.setattr(agent, "load_repo_configs", lambda *a, **k: {})
    monkeypatch.setenv("GITHUB_TOKEN", "")
    monkeypatch.setattr("ghelper.cli._resolve_saved_token", lambda: None)

    out = CliRunner().invoke(main, ["status"])
    assert out.exit_code == 0, out.output
    assert out.output.splitlines()[0] == "2 PRs: 1 failed, 1 passed"

    out = CliRunner().invoke(main, ["status", "--failing", "--json"])
    data = json.loads(out.output)
    assert [p["number"] for p in data["prs"]] == [1] and data["prs"][0]["failing"][0]["id"] == 900
    assert "_run_objs" not in out.output

    out = CliRunner().invoke(main, ["failures"])
    assert out.exit_code != 0 and "No GitHub token" in out.output
