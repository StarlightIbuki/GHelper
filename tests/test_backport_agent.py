from __future__ import annotations

import asyncio
import json
import time

import pytest
from click.testing import CliRunner

from ghelper import agent
from ghelper import backports as bp
from ghelper.backport_store import BackportStore
from ghelper.cli import main

NOW = 1_800_000_000.0
HOUR = 3600.0


def target(status, **kw):
    t = {"status": status, "label": "", "since": 0.0, "missing_since": 0.0, "reason": "",
         "pr_number": 0, "pr_url": "", "pr_state": ""}
    t.update(kw)
    return t


def group(number=100, targets=None, repo="Kong/kong-ee", complete=False, merged_ago=2 * HOUR, title="fix: x"):
    return {"id": f"{repo.lower()}#{number}", "repo": repo, "source_number": number, "title": title,
            "source_url": f"https://github.com/{repo}/pull/{number}", "merged_at": NOW - merged_ago,
            "complete": complete, "targets": targets or {}}


# --- formatting ---------------------------------------------------------------

def test_missing_targets_are_listed_with_reason_or_age_and_come_first():
    groups = [
        group(200, {"release/3.9": target("waiting")}, title="fix: later"),
        group(100, {
            "release/3.8": target("missing", reason="bot: Backport to release/3.8 failed"),
            "release/3.7": target("missing"),
            "release/3.6": target("waiting"),
            "release/3.5": target("created", pr_number=5, pr_state="open"),
        }),
    ]
    assert agent.format_backports(groups, now=NOW) == "\n".join([
        "backports: 2 not created, 2 waiting",
        'missing Kong/kong-ee#100 "fix: x" → release/3.8 (bot: Backport to release/3.8 failed), '
        "release/3.7 (no PR 2h after merge); waiting: release/3.6",
        'waiting Kong/kong-ee#200 "fix: later" → release/3.9',
    ])


def test_nothing_to_act_on_prints_nothing():
    assert agent.format_backports([], now=NOW) == ""
    done = group(targets={"release/3.9": target("created", pr_state="merged"), "release/3.8": target("dismissed")})
    assert agent.format_backports([done], now=NOW) == ""


# --- selection ----------------------------------------------------------------

def test_select_skips_complete_groups_and_filters_by_refs_and_failing():
    a = group(100, {"release/3.9": target("missing")})
    b = group(200, {"release/3.9": target("created", pr_number=7, pr_state="open")})
    c = group(300, {"release/3.9": target("waiting")}, complete=True)
    d = group(400, {"release/3.9": target("waiting")})
    groups = [a, b, c, d]
    assert agent.select_backport_groups(groups) == [a, b, d]
    assert agent.select_backport_groups(groups, failing_only=True) == [a]
    assert agent.select_backport_groups(groups, [("kong/KONG-ee", 100)]) == [a]  # by source PR, any casing
    assert agent.select_backport_groups(groups, [("Kong/kong-ee", 7)]) == [b]  # by one of its backport PRs
    assert agent.select_backport_groups(groups, [("other/repo", 100)]) == []
    assert agent.select_backport_groups(groups, []) == []


# --- storage ------------------------------------------------------------------

def test_loads_what_the_store_wrote_and_tolerates_a_bad_file(tmp_path):
    path = tmp_path / "bp.json"
    store = BackportStore(path, lambda repo: bp.settings_from_config({}, repo))
    store.ensure_group("Kong/kong-ee", 100, url="u", title="fix: x", pr_type="fix",
                       labels=["backport release/3.9"], merged_at=time.time())
    (loaded,) = agent.load_backport_groups(path)
    assert loaded["source_number"] == 100 and list(loaded["targets"]) == ["release/3.9"]
    assert agent.load_backport_groups(tmp_path / "missing.json") == []
    path.write_text("{nope")
    assert agent.load_backport_groups(path) == []


# --- CLI ----------------------------------------------------------------------

@pytest.fixture
def cli_env(monkeypatch):
    trackers = [{"id": 1, "repo": "Kong/kong-ee", "pr_number": 100, "pr_title": "fix: x",
                 "last_detail": "Merged", "active": True, "jobs": []}]
    groups = [group(100, {"release/3.8": target("missing", reason="bot: failed"), "release/3.9": target("waiting")})]
    monkeypatch.setattr(agent, "load_trackers", lambda *a, **k: trackers)
    monkeypatch.setattr(agent, "load_repo_configs", lambda *a, **k: {})
    monkeypatch.setattr(agent, "load_backport_groups", lambda *a, **k: groups)
    monkeypatch.setenv("GITHUB_TOKEN", "")
    monkeypatch.setattr("ghelper.cli._resolve_saved_token", lambda: None)
    return groups


def test_cli_status_lists_backports_after_the_prs(cli_env):
    out = CliRunner().invoke(main, ["status"])
    assert out.exit_code == 0, out.output
    lines = out.output.splitlines()
    assert lines[0].startswith("merged") and lines[1] == "backports: 1 not created, 1 waiting"
    assert "release/3.8 (bot: failed); waiting: release/3.9" in lines[2]


def test_cli_status_json_carries_the_groups(cli_env):
    data = json.loads(CliRunner().invoke(main, ["status", "--json"]).output)
    assert [g["source_number"] for g in data["backports"]] == [100]
    assert data["backports"][0]["targets"]["release/3.8"]["status"] == "missing"


def test_cli_status_failing_hides_groups_with_nothing_missing(cli_env):
    cli_env[0]["targets"]["release/3.8"]["status"] = "waiting"
    out = CliRunner().invoke(main, ["status", "--failing"])
    assert "backports" not in out.output


def test_cli_status_for_a_ref_only_shows_its_groups(cli_env):
    cli_env.append(group(555, {"release/3.9": target("missing")}, title="fix: unrelated"))
    out = CliRunner().invoke(main, ["status", "Kong/kong-ee#100"])
    assert "#100" in out.output and "unrelated" not in out.output


# --- MCP ----------------------------------------------------------------------

def test_mcp_pr_status_reports_backports():
    pytest.importorskip("mcp", reason="mcp is an optional extra")
    from ghelper.mcp_server import create_mcp_server

    class Server:
        token = None
        _gh = None

        async def _tracker_list(self):
            return {
                "trackers": [{"id": 1, "repo": "Kong/kong-ee", "pr_number": 100, "pr_title": "fix: x",
                              "last_detail": "Merged", "active": True, "jobs": []}],
                "repo_configs": {},
                "backport_groups": [group(100, {"release/3.8": target("missing", reason="bot: failed")})],
            }

    mcp = create_mcp_server(Server())
    blocks, _ = asyncio.run(mcp.call_tool("pr_status", {}))
    assert "backports: 1 not created" in blocks[0].text
    assert "release/3.8 (bot: failed)" in blocks[0].text
    blocks, _ = asyncio.run(mcp.call_tool("pr_status", {"refs": ["Kong/kong-ee#100"], "failing_only": True}))
    assert "backports: 1 not created" in blocks[0].text
