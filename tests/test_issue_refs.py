from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from ghelper import graphql
from ghelper.issue_refs import extract_refs, parse_rules, rules_from_config
from ghelper.server import JSONRPCServer

JIRA_RULES = parse_rules([
    {
        "name": "Jira (issue reference section)",
        "pattern": r"#+\s*[Ii]ssue [Rr]eference\s*\n+\s*([A-Z][A-Z0-9]+-\d+)",
        "url": "https://example.atlassian.net/browse/{1}",
    },
    {
        "name": "Jira (anywhere)",
        "pattern": r"\b(PROJ-\d+)\b",
        "url": "https://example.atlassian.net/browse/{1}",
    },
])
JIRA_URL = "https://example.atlassian.net/browse/PROJ-11176"


def urls(refs):
    return [r["url"] for r in refs]


def test_section_rule_matches_with_crlf_and_trailing_space():
    body = "## Summary\r\nstuff\r\n\r\n### Issue reference\r\n\r\nPROJ-11176 \r\n"
    refs = extract_refs(body, "Kong/kong", JIRA_RULES)
    assert urls(refs) == [JIRA_URL]
    assert refs[0]["label"] == "PROJ-11176"


def test_falls_back_to_next_rule_when_section_is_missing():
    body = "Mention of PROJ-11176 in prose, no heading."
    assert urls(extract_refs(body, "Kong/kong", JIRA_RULES)) == [JIRA_URL]


def test_section_rule_wins_over_looser_rule():
    body = "Related to PROJ-1.\n\n### Issue reference\n\nPROJ-2\n"
    assert urls(extract_refs(body, "Kong/kong", JIRA_RULES)) == [
        "https://example.atlassian.net/browse/PROJ-2"
    ]


def test_html_comment_placeholders_are_ignored():
    body = "### Issue reference\n\n<!-- e.g. PROJ-0000 -->\n"
    assert extract_refs(body, "Kong/kong", JIRA_RULES) == []


def test_closing_keyword_is_github_default():
    refs = extract_refs("Fixes #42", "Kong/kong")
    assert urls(refs) == ["https://github.com/Kong/kong/issues/42"]
    assert refs[0]["label"] == "#42"


def test_cross_repo_and_url_forms():
    assert urls(extract_refs("Closes other/repo#7", "Kong/kong")) == ["https://github.com/other/repo/issues/7"]
    assert urls(extract_refs("see https://github.com/a/b/issues/9", "Kong/kong")) == ["https://github.com/a/b/issues/9"]


def test_bare_hash_in_prose_is_not_a_ticket():
    assert extract_refs("Backport of #123, see also #456", "Kong/kong") == []


def test_issue_heading_with_bare_number():
    assert urls(extract_refs("### Issue reference\n\n#77\n", "Kong/kong")) == ["https://github.com/Kong/kong/issues/77"]


def test_user_rules_beat_github_linked_issues_which_beat_body_rules():
    linked = [{"number": 5, "url": "https://github.com/Kong/kong/issues/5", "title": "T", "state": "OPEN", "repo": "Kong/kong"}]
    body = "Fixes #42\n\nPROJ-11176"
    assert urls(extract_refs(body, "Kong/kong", JIRA_RULES, linked)) == [JIRA_URL]
    refs = extract_refs(body, "Kong/kong", [], linked)
    assert urls(refs) == ["https://github.com/Kong/kong/issues/5"]
    assert (refs[0]["title"], refs[0]["state"], refs[0]["label"]) == ("T", "open", "#5")


def test_linked_issue_from_another_repo_is_labelled_with_repo():
    linked = [{"number": 5, "url": "https://github.com/o/r/issues/5", "repo": "o/r"}]
    assert extract_refs("", "Kong/kong", [], linked)[0]["label"] == "o/r#5"


def test_url_only_rule_needs_no_template_and_rejects_non_http():
    rules = parse_rules([{"pattern": r"Ticket:\s*(\S+)"}])
    refs = extract_refs("Ticket: https://linear.app/x/issue/ENG-1", "o/r", rules)
    assert urls(refs) == ["https://linear.app/x/issue/ENG-1"]
    assert refs[0]["label"] == "linear.app/x/issue/ENG-1"
    assert extract_refs("Ticket: javascript:alert(1)", "o/r", rules) == []


def test_match_with_missing_group_is_skipped_and_label_template_used():
    rules = parse_rules([{
        "pattern": r"(?:(ENG)-(\d+))|(?:BUG-(\d+))",
        "url": "https://t/{1}/{2}",
        "label": "{1}-{2}",
    }])
    refs = extract_refs("BUG-3 and ENG-4", "o/r", rules)
    assert [r["label"] for r in refs] == ["ENG-4"]


def test_named_groups_and_dedupe():
    rules = parse_rules([{"pattern": r"(?P<key>FTI-\d+)", "url": "https://j/{key}"}])
    assert urls(extract_refs("FTI-1 FTI-1 FTI-2", "o/r", rules)) == ["https://j/FTI-1", "https://j/FTI-2"]


def test_invalid_rules_are_skipped_not_fatal():
    rules = parse_rules([{"pattern": "("}, {"nope": 1}, "x", {"pattern": r"(A-\d)", "url": "https://j/{1}"}])
    assert urls(extract_refs("A-1", "o/r", rules)) == ["https://j/A-1"]


def test_rules_from_config_repo_rules_come_first_case_insensitively():
    cfg = {
        "issue_rules": [{"pattern": r"(G-\d+)", "url": "https://g/{1}"}],
        "repos": {"kong/KONG": {"issue_rules": [{"pattern": r"(R-\d+)", "url": "https://r/{1}"}]}},
    }
    rules = rules_from_config(cfg, "Kong/kong")
    assert urls(extract_refs("G-1 R-2", "Kong/kong", rules)) == ["https://r/R-2"]
    assert urls(extract_refs("G-1", "Kong/kong", rules)) == ["https://g/G-1"]


def test_graphql_snapshot_carries_closing_issues():
    payload = {
        "nameWithOwner": "org/repo",
        "pullRequest": {
            "number": 7, "title": "t", "body": "b", "state": "OPEN", "merged": False,
            "mergedAt": None, "mergeable": "MERGEABLE", "headRefName": "f",
            "baseRefName": "master", "headRefOid": "abc",
            "labels": {"nodes": []}, "reviews": {"nodes": []},
            "closingIssuesReferences": {"nodes": [
                {"number": 3, "url": "https://github.com/org/repo/issues/3", "title": "x",
                 "state": "OPEN", "repository": {"nameWithOwner": "org/repo"}},
            ]},
            "commits": {"nodes": [{"commit": {"checkSuites": {"nodes": []}}}]},
        },
    }
    snap = graphql._build_snapshot(payload, MagicMock())
    assert snap.closing_issues[0]["number"] == 3
    assert "closingIssuesReferences" in graphql._PR_FIELDS


def test_server_stores_refs_on_tracker_and_picks_up_config_edits(tmp_path: Path):
    cfg = tmp_path / "user.json"
    (tmp_path / "trackers.json").write_text("[]", encoding="utf-8")
    srv = JSONRPCServer(
        token=None,
        cache_path=tmp_path / "cache.json",
        session_path=tmp_path / "sessions.json",
        trackers_path=tmp_path / "trackers.json",
        repo_configs_path=tmp_path / "rc.json",
        user_config_path=cfg,
    )
    pr = SimpleNamespace(closing_issues=[])
    assert srv._resolve_issue_refs("o/r", "PROJ-9", pr) == []
    cfg.write_text(json.dumps({"issue_rules": [
        {"pattern": r"\b(PROJ-\d+)\b", "url": "https://j/{1}"}
    ]}), encoding="utf-8")
    assert urls(srv._resolve_issue_refs("o/r", "PROJ-9", pr)) == ["https://j/PROJ-9"]


# ---- per-repo storage, export / import --------------------------------------

import asyncio

import pytest

from ghelper import cli
from ghelper.issue_refs import validate_rules

RULE = {"name": "Jira", "pattern": r"\b(PROJ-\d+)\b", "url": "https://j/{1}"}


@pytest.fixture
def cfg_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_CONFIG_PATH", tmp_path / "ghelper.json")
    monkeypatch.setattr(cli, "_REPO_CONFIGS_PATH", tmp_path / "repo-configs.json")
    return tmp_path


def test_bundle_roundtrips_issue_rules_per_repo(cfg_paths):
    cli._apply_config_bundle("o/r", {"issue_rules": [RULE]})
    assert cli._config_bundle("o/r")["issue_rules"] == [RULE]
    assert cli._config_bundle("o/other")["issue_rules"] == []
    stored = json.loads((cfg_paths / "ghelper.json").read_text())
    assert stored["repos"]["o/r"]["issue_rules"] == [RULE]
    assert "issue_rules" not in stored


def test_bundle_without_issue_rules_leaves_them_alone(cfg_paths):
    cli._apply_config_bundle("o/r", {"issue_rules": [RULE]})
    cli._apply_config_bundle("o/r", {"requirements": {"required_labels": ["x"]}})
    assert cli._config_bundle("o/r")["issue_rules"] == [RULE]
    cli._apply_config_bundle("o/r", {"issue_rules": []})
    assert cli._config_bundle("o/r")["issue_rules"] == []


def test_bundle_rejects_bad_rules_before_writing_anything(cfg_paths):
    with pytest.raises(Exception, match="invalid pattern"):
        cli._apply_config_bundle(
            "o/r", {"requirements": {"required_labels": ["x"]}, "issue_rules": [{"pattern": "("}]}
        )
    assert cli._config_bundle("o/r")["requirements"]["required_labels"] == []


def test_set_reuses_existing_key_with_other_casing(cfg_paths):
    (cfg_paths / "ghelper.json").write_text(json.dumps({"repos": {"kong/kong-ee": {"ignore_ci": ["a"]}}}))
    cli._set_repo_issue_rules("Kong/kong-ee", [RULE])
    stored = json.loads((cfg_paths / "ghelper.json").read_text())
    assert list(stored["repos"]) == ["kong/kong-ee"]
    assert stored["repos"]["kong/kong-ee"]["ignore_ci"] == ["a"]
    assert cli._get_repo_issue_rules("KONG/kong-ee") == [RULE]


@pytest.mark.parametrize("bad, msg", [
    ("x", "must be a list"),
    ([1], "must be an object"),
    ([{"url": "https://x"}], "'pattern' is required"),
    ([{"pattern": "a", "url": "javascript:{0}"}], "http"),
    ([{"pattern": "a", "label": 3}], "must be a string"),
])
def test_validate_rules_rejects(bad, msg):
    with pytest.raises(ValueError, match=msg):
        validate_rules(bad)


def test_rpc_set_get_and_refresh_trackers(cfg_paths):
    (cfg_paths / "trackers.json").write_text("[]", encoding="utf-8")
    srv = JSONRPCServer(
        token=None,
        cache_path=cfg_paths / "cache.json",
        session_path=cfg_paths / "sessions.json",
        trackers_path=cfg_paths / "trackers.json",
        repo_configs_path=cfg_paths / "rc.json",
        user_config_path=cfg_paths / "ghelper.json",
    )
    srv._trackers = [{"id": 1, "repo": "O/R", "next_check_ts": 9e12}, {"id": 2, "repo": "x/y", "next_check_ts": 9e12}]
    out = asyncio.run(srv._repo_issue_rules_set("o/r", [RULE]))
    assert out["rules"] == [RULE]
    assert asyncio.run(srv._repo_issue_rules_get("o/r"))["rules"] == [RULE]
    assert [t["next_check_ts"] for t in srv._trackers] == [0.0, 9e12]
    assert urls(srv._resolve_issue_refs("o/r", "PROJ-5", SimpleNamespace())) == ["https://j/PROJ-5"]
    from ghelper.server import JSONRPCError
    with pytest.raises(JSONRPCError):
        asyncio.run(srv._repo_issue_rules_set("o/r", [{"pattern": "("}]))
    assert asyncio.run(srv._repo_issue_rules_get("o/r"))["rules"] == [RULE]
