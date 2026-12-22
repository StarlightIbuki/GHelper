from __future__ import annotations

from ghelper import backports as bp

NOW = 1_800_000_000.0
MIN = 60.0


def settings(cfg=None, repo="Kong/kong-ee"):
    return bp.settings_from_config(cfg or {}, repo)


def make_group(labels=("backport release/3.9", "backport release/3.8"), merged_ago=0.0, cfg=None):
    return bp.create_group(
        "Kong/kong-ee", 100, url="https://github.com/Kong/kong-ee/pull/100", title="fix: x",
        pr_type="fix", labels=labels, merged_at=NOW - merged_ago, settings=settings(cfg), now=NOW,
    )


def cand(number, base, body="Backport of #100", state="open", head="bot/x"):
    return {"number": number, "url": f"https://github.com/Kong/kong-ee/pull/{number}",
            "state": state, "base": base, "head": head, "title": "t", "body": body}


# --- intent -----------------------------------------------------------------

def test_default_rule_needs_the_space():
    s = settings()
    assert bp.targets_from_labels(["backport release/3.9", "backport-3.8", "bug"], s.label_rules) == {
        "release/3.9": "backport release/3.9"}


def test_custom_rule_with_template_and_named_group():
    cfg = {"backport": {"label_rules": [{"pattern": r"^bp:(?P<v>\d+\.\d+)$", "branch": "release/{v}.x"}]}}
    assert bp.targets_from_labels(["bp:3.9"], settings(cfg).label_rules) == {"release/3.9.x": "bp:3.9"}


def test_repo_block_overrides_global_per_key_and_rules_are_not_unioned():
    cfg = {
        "backport": {"grace_minutes": 5, "label_rules": [{"pattern": "^a-(.+)$"}]},
        "repos": {"kong/kong-ee": {"backport": {"label_rules": [{"pattern": "^b-(.+)$"}], "types": ["Fix"]}}},
    }
    s = settings(cfg)
    assert bp.targets_from_labels(["a-x", "b-y"], s.label_rules) == {"y": "b-y"}
    assert s.grace_seconds == 300 and s.types == {"fix"}


def test_bad_config_falls_back_to_defaults():
    s = settings({"backport": {"label_rules": [{"pattern": "("}], "grace_minutes": "soon", "failure_comment": "("}})
    assert bp.targets_from_labels(["backport x"], s.label_rules) == {"x": "backport x"}
    assert s.grace_seconds == 600 and s.failure_comment is None


# --- group creation ---------------------------------------------------------

def test_group_exists_with_no_backport_pr_at_all():
    g = make_group()
    assert set(g["targets"]) == {"release/3.9", "release/3.8"}
    assert {t["status"] for t in g["targets"].values()} == {bp.WAITING}


def test_no_group_without_labels_wrong_type_or_old_merge():
    assert make_group(labels=["bug"]) is None
    assert make_group(cfg={"backport": {"types": ["feat"]}}) is None
    assert make_group(merged_ago=31 * 86400) is None
    assert make_group(merged_ago=29 * 86400) is not None


# --- discovery --------------------------------------------------------------

def test_candidate_must_match_base_and_mention_source():
    assert bp.find_backport_pr([cand(1, "release/3.9")], 100, "release/3.9")["number"] == 1
    assert bp.find_backport_pr([cand(1, "release/3.8")], 100, "release/3.9") is None
    assert bp.find_backport_pr([cand(1, "release/3.9", body="unrelated #1000")], 100, "release/3.9") is None
    assert bp.find_backport_pr([cand(1, "release/3.9", body="", head="backport-100-to-release/3.9")], 100, "release/3.9")


def test_merged_beats_open_beats_closed():
    got = bp.find_backport_pr(
        [cand(5, "b", state="closed"), cand(4, "b", state="open"), cand(3, "b", state="merged")], 100, "b")
    assert got["number"] == 3


# --- state machine ----------------------------------------------------------

def test_waiting_inside_grace_then_missing_once():
    g = make_group()
    s = settings()
    assert bp.advance(g, {}, s, NOW + 9 * MIN) == []
    events = bp.advance(g, {}, s, NOW + 11 * MIN)
    assert sorted(e["branch"] for e in events if e["type"] == "missing") == ["release/3.8", "release/3.9"]
    assert bp.advance(g, {}, s, NOW + 12 * MIN) == []  # alert fires once
    assert g["targets"]["release/3.9"]["missing_since"] == NOW + 11 * MIN


def test_found_pr_is_created_and_recovers_a_missing_target():
    g = make_group()
    s = settings()
    bp.advance(g, {}, s, NOW + 11 * MIN)
    events = bp.advance(g, {"candidates": [cand(7, "release/3.9")]}, s, NOW + 12 * MIN)
    assert events == [{"type": "recovered", "branch": "release/3.9", "pr_url": "https://github.com/Kong/kong-ee/pull/7"}]
    t = g["targets"]["release/3.9"]
    assert (t["status"], t["pr_number"], t["reason"], t["missing_since"]) == (bp.CREATED, 7, "", 0.0)
    assert g["targets"]["release/3.8"]["status"] == bp.MISSING


def test_label_added_after_merge_restarts_the_clock():
    g = make_group(labels=["backport release/3.9"], merged_ago=3600)
    s = settings()
    obs = {"labels": ["backport release/3.9", "backport release/3.7"],
           "labeled_at": {"backport release/3.7": NOW + 20 * MIN}}
    events = bp.advance(g, obs, s, NOW + 21 * MIN)
    assert [e["branch"] for e in events] == ["release/3.9"]  # 3.7 only just got its label
    assert g["targets"]["release/3.7"]["status"] == bp.WAITING
    events = bp.advance(g, obs, s, NOW + 31 * MIN)
    assert [e["branch"] for e in events] == ["release/3.7"]


def test_label_removed_drops_unresolved_target_but_keeps_created_one():
    g = make_group()
    s = settings()
    bp.advance(g, {"candidates": [cand(7, "release/3.9")]}, s, NOW + 1 * MIN)
    bp.advance(g, {"labels": []}, s, NOW + 2 * MIN)
    assert list(g["targets"]) == ["release/3.9"]


def test_unknown_labels_leave_targets_alone():
    g = make_group()
    bp.advance(g, {}, settings(), NOW + 1 * MIN)
    assert len(g["targets"]) == 2


def test_missing_reason_branch_not_found_then_bot_comment():
    g = make_group(labels=["backport release/3.9"])
    s = settings({"backport": {"failure_comment": "conflict|failed"}})
    bp.advance(g, {"branches": {"release/3.9": False}}, s, NOW + 11 * MIN)
    assert "does not exist" in g["targets"]["release/3.9"]["reason"]
    obs = {"comments": ["Backport to release/3.8 failed", "Backport to release/3.9 failed:\ncould not apply abc\nconflict in a.lua"]}
    bp.advance(g, obs, s, NOW + 12 * MIN)
    assert g["targets"]["release/3.9"]["reason"] == "bot: Backport to release/3.9 failed:"


def test_comment_for_another_branch_is_not_attributed():
    g = make_group(labels=["backport release/3.9"])
    s = settings({"backport": {"failure_comment": "failed"}})
    bp.advance(g, {"comments": ["Backport to release/3.8 failed"]}, s, NOW + 11 * MIN)
    assert g["targets"]["release/3.9"]["reason"] == ""


def test_dismissed_target_is_never_alerted_and_group_completes():
    g = make_group(labels=["backport release/3.9", "backport release/3.8"])
    s = settings()
    assert bp.dismiss_target(g, "release/3.8")
    events = bp.advance(g, {"candidates": [cand(7, "release/3.9", state="merged")]}, s, NOW + 20 * MIN)
    assert [e["type"] for e in events] == ["created", "merged", "complete"]
    assert g["complete"] and not bp.needs_polling(g)


def test_closed_unmerged_backport_keeps_group_open():
    g = make_group(labels=["backport release/3.9"])
    bp.advance(g, {"candidates": [cand(7, "release/3.9", state="closed")]}, settings(), NOW)
    assert not g["complete"]
    assert bp.counts(g)[bp.CREATED] == 1


def test_labeled_at_learned_later_pushes_an_existing_target_back_to_waiting():
    g = make_group(labels=["backport release/3.9"], merged_ago=3600)
    obs = {"labeled_at": {"backport release/3.9": NOW + 20 * MIN}}
    assert bp.advance(g, obs, settings(), NOW + 21 * MIN) == []
    assert g["targets"]["release/3.9"]["status"] == bp.WAITING


def test_annotate_joins_groups_to_the_trackers_following_their_prs():
    g = make_group()
    bp.advance(g, {"candidates": [cand(7, "release/3.9")]}, settings(), NOW)
    trackers = [
        {"id": 1, "repo": "kong/kong-ee", "pr_number": 100},
        {"id": 2, "repo": "Kong/Kong-EE", "pr_number": 7},
        {"id": 3, "repo": "other/repo", "pr_number": 100},
        {"id": 4, "repo": "", "pr_number": 0},
    ]
    (out,) = bp.annotate([g], trackers)
    assert out["source_tracker_id"] == 1 and out["member_ids"] == [1, 2]
    assert out["targets"]["release/3.9"]["tracker_id"] == 2
    assert out["targets"]["release/3.8"]["tracker_id"] == 0
    assert "tracker_id" not in g["targets"]["release/3.9"]  # the stored group is not modified


def test_annotate_group_without_any_tracker():
    (out,) = bp.annotate([make_group()], [])
    assert out["member_ids"] == [] and out["source_tracker_id"] == 0
