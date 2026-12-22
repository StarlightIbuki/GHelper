"""All backport PRs in a group merged -> sticky toast + desktop notification to update the ticket.

The logic lives in the dashboard's inline script, so these tests lift the real functions out of
index.html and run them under a JS runtime (node, or JavaScriptCore's ``jsc`` on macOS).
Skipped when neither is installed.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

INDEX_HTML = Path(__file__).resolve().parents[1] / "src/ghelper/web/pages/index.html"
COMMON_JS = INDEX_HTML.parents[1] / "static" / "common.js"
JSC_MAC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc"

FUNCTIONS = [
    "getRepoConfig",
    "_isRetrying",
    "classifyTrackerState",
    "normalizeAggregateTitle",
    "trackerGroupKey",
    "uniqueRefs",
    "allMerged",
    "desktopNotify",
    "notifyGroupMerged",
    "checkGroupMerged",
    "bpAgo",
    "bpMissingCount",
    "bpTargetKey",
    "bpEntries",
    "trackerStateKeys",
    "bpStateCounts",
    "groupStateEntries",
    "groupRollup",
    "bpRowHtml",
    "bpGroupVisible",
    "renderBpTarget",
    "checkBackportMissing",
]


def _runtime():
    node = shutil.which("node")
    if node:
        return node
    return shutil.which("jsc") or (JSC_MAC if Path(JSC_MAC).exists() else None)


RUNTIME = _runtime()
pytestmark = pytest.mark.skipif(RUNTIME is None, reason="no JS runtime (node or jsc) available")


CONSTANTS = ["BP_RANK"]


def _extract_const(source: str, name: str) -> str:
    m = re.search(rf"^[ \t]*const {re.escape(name)} = .*?;$", source, re.M)
    assert m, f"constant {name} not found in index.html"
    return m.group(0)


def _extract(source: str, name: str) -> str:
    m = re.search(rf"^[ \t]*function {re.escape(name)}\(", source, re.M)
    assert m, f"function {name} not found in index.html"
    start = source.index("{", m.end())
    depth = 0
    for i in range(start, len(source)):
        if source[i] == "{":
            depth += 1
        elif source[i] == "}":
            depth -= 1
            if depth == 0:
                return source[m.start():i + 1]
    raise AssertionError(f"unbalanced braces in {name}")


PRELUDE = """
var out = { toasts: [], desktop: [], opened: [], extra: null };
var window = globalThis;
window.focus = function () {};
window.open = function (u) { out.opened.push(u); };
function showToast(message, type, ms) { out.toasts.push({ message: message, type: type, ms: ms }); }
class Notification {
    constructor(title, opts) { this.title = title; this.opts = opts; out.desktop.push(this); }
    close() {}
}
Notification.permission = 'granted';
window.Notification = Notification;
var notificationsEnabled = true;
var repoConfigs = {};
var trackerRows = [];
var refsMergedState = new Map();
var backportGroups = [];
var statusFilter = new Set();
var missingBackportOnly = false;
var bpAlerted = new Set();
var BP_ALERTED_LS_KEY = 'ghelper.bpAlerted';
var stored = {};
var localStorage = { setItem: function (k, v) { stored[k] = v; }, getItem: function (k) { return stored[k] || null; } };
var _id = 0;
function pr(detail, extra) {
    _id += 1;
    return Object.assign({ id: _id, repo: 'org/repo', pr_number: _id, pr_title: 'fix(x): thing',
                           last_detail: detail, issue_refs: [], jobs: [] }, extra || {});
}
var REF = { url: 'https://jira/KONG-1', label: 'KONG-1', title: 'ticket' };
function report() {
    return JSON.stringify({
        toasts: out.toasts,
        desktop: out.desktop.map(function (n) {
            return { title: n.title, body: n.opts.body, sticky: n.opts.requireInteraction };
        }),
        opened: out.opened,
        extra: out.extra,
        stored: stored,
    });
}
"""


def _run(scenario: str) -> dict:
    source = INDEX_HTML.read_text()
    code = "\n".join([PRELUDE, COMMON_JS.read_text(),
                      *(_extract_const(source, n) for n in CONSTANTS),
                      *(_extract(source, n) for n in FUNCTIONS), scenario])
    code += "\n(typeof print === 'function' ? print : console.log)(report());\n"
    with tempfile.TemporaryDirectory() as d:
        script = Path(d) / "scenario.js"
        script.write_text(code)
        proc = subprocess.run([RUNTIME, str(script)], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_all_merged_with_ticket_pops_sticky_toast_and_desktop_notification():
    r = _run("""
        trackerRows = [pr('CI passed', { issue_refs: [REF] }), pr('CI passed')];
        checkGroupMerged();
        trackerRows.forEach(function (t) { t.last_detail = 'Merged'; });
        checkGroupMerged();
        out.desktop[0].onclick();
    """)
    assert len(r["toasts"]) == 1
    assert r["toasts"][0]["ms"] == 0  # sticky: stays until dismissed
    assert "All 2 PRs merged" in r["toasts"][0]["message"]
    assert "KONG-1" in r["toasts"][0]["message"]
    assert len(r["desktop"]) == 1
    assert r["desktop"][0]["sticky"] is True
    assert "KONG-1" in r["desktop"][0]["body"]
    assert r["opened"] == ["https://jira/KONG-1"]


def test_fires_once_per_completion():
    r = _run("""
        trackerRows = [pr('CI passed', { issue_refs: [REF] })];
        checkGroupMerged();
        trackerRows[0].last_detail = 'Merged';
        checkGroupMerged();
        checkGroupMerged();
    """)
    assert len(r["toasts"]) == 1
    assert len(r["desktop"]) == 1


def test_already_merged_on_first_sight_is_silent():
    r = _run("""
        trackerRows = [pr('Merged', { issue_refs: [REF] })];
        checkGroupMerged();
        checkGroupMerged();
    """)
    assert r["toasts"] == [] and r["desktop"] == []


def test_partially_merged_group_is_silent():
    r = _run("""
        trackerRows = [pr('CI passed', { issue_refs: [REF] }), pr('CI passed')];
        checkGroupMerged();
        trackerRows[0].last_detail = 'Merged';
        checkGroupMerged();
    """)
    assert r["toasts"] == [] and r["desktop"] == []


def test_group_without_linked_ticket_is_silent():
    r = _run("""
        trackerRows = [pr('CI passed'), pr('CI passed')];
        checkGroupMerged();
        trackerRows.forEach(function (t) { t.last_detail = 'Merged'; });
        checkGroupMerged();
    """)
    assert r["toasts"] == [] and r["desktop"] == []


def test_silent_when_every_pr_has_notifications_off():
    r = _run("""
        trackerRows = [pr('CI passed', { issue_refs: [REF], notify: false })];
        checkGroupMerged();
        trackerRows[0].last_detail = 'Merged';
        checkGroupMerged();
    """)
    assert r["toasts"] == [] and r["desktop"] == []


def test_one_pr_with_notifications_on_is_enough():
    r = _run("""
        trackerRows = [pr('CI passed', { issue_refs: [REF], notify: false }), pr('CI passed')];
        checkGroupMerged();
        trackerRows.forEach(function (t) { t.last_detail = 'Merged'; });
        checkGroupMerged();
    """)
    assert len(r["toasts"]) == 1


def test_desktop_notification_off_still_shows_toast():
    r = _run("""
        notificationsEnabled = false;
        trackerRows = [pr('CI passed', { issue_refs: [REF] })];
        checkGroupMerged();
        trackerRows[0].last_detail = 'Merged';
        checkGroupMerged();
    """)
    assert len(r["toasts"]) == 1
    assert r["desktop"] == []


# ---- backport groups ---------------------------------------------------------------------

GROUP_PRELUDE = """
var NOW = Math.floor(Date.now() / 1000);
function tgt(status, extra) {
    return Object.assign({ status: status, label: 'backport x', since: NOW, missing_since: 0, reason: '',
                           pr_number: 0, pr_url: '', pr_state: '', tracker_id: 0 }, extra || {});
}
function grp(id, targets, extra) {
    return Object.assign({ id: id, repo: 'org/repo', source_number: 1, source_url: 'https://github.com/org/repo/pull/1',
                           title: 'fix(x): thing', pr_type: 'fix', merged_at: NOW - 7200, complete: false,
                           source_tracker_id: 0, member_ids: [], targets: targets }, extra || {});
}
"""


def _run_group(scenario: str) -> dict:
    return _run(GROUP_PRELUDE + scenario)


def test_backport_group_completion_toasts_once_when_nothing_is_outstanding():
    r = _run_group("""
        var src = pr('Merged', { issue_refs: [REF] });
        var bp1 = pr('CI passed');
        trackerRows = [src, bp1];
        var g = grp('g1', { 'release/3.9': tgt('created', { tracker_id: bp1.id, pr_state: 'open' }) },
                    { source_tracker_id: src.id, member_ids: [src.id, bp1.id] });
        backportGroups = [g];
        checkGroupMerged();
        bp1.last_detail = 'Merged';
        g.targets['release/3.9'].pr_state = 'merged';
        g.complete = true;
        checkGroupMerged();
        checkGroupMerged();
    """)
    assert len(r["toasts"]) == 1 and "All 2 PRs merged" in r["toasts"][0]["message"]
    assert len(r["desktop"]) == 1


def test_all_tracked_prs_merged_but_a_target_missing_is_not_done():
    r = _run_group("""
        var src = pr('Merged', { issue_refs: [REF] });
        var bp1 = pr('CI passed');
        trackerRows = [src, bp1];
        var g = grp('g1', { 'release/3.9': tgt('created', { tracker_id: bp1.id, pr_state: 'open' }),
                            'release/3.8': tgt('missing', { missing_since: NOW }) },
                    { source_tracker_id: src.id, member_ids: [src.id, bp1.id] });
        backportGroups = [g];
        checkGroupMerged();
        bp1.last_detail = 'Merged';
        g.targets['release/3.9'].pr_state = 'merged';
        checkGroupMerged();
    """)
    assert r["toasts"] == [] and r["desktop"] == []


def test_group_where_everything_was_dismissed_is_not_a_merge():
    r = _run_group("""
        var src = pr('Merged', { issue_refs: [REF] });
        trackerRows = [src];
        var g = grp('g1', { 'release/3.9': tgt('waiting') }, { source_tracker_id: src.id, member_ids: [src.id] });
        backportGroups = [g];
        checkGroupMerged();
        g.targets['release/3.9'].status = 'dismissed';
        g.complete = true;
        checkGroupMerged();
    """)
    assert r["toasts"] == []


def test_group_members_are_not_also_counted_as_a_title_group():
    r = _run_group("""
        var src = pr('Merged', { issue_refs: [REF] });
        var bp1 = pr('CI passed');
        trackerRows = [src, bp1];
        var g = grp('g1', { 'release/3.9': tgt('created', { tracker_id: bp1.id, pr_state: 'open' }),
                            'release/3.8': tgt('missing', { missing_since: NOW }) },
                    { source_tracker_id: src.id, member_ids: [src.id, bp1.id] });
        backportGroups = [g];
        checkGroupMerged();
        bp1.last_detail = 'Merged';
        g.targets['release/3.8'].status = 'dismissed';
        g.targets['release/3.9'].pr_state = 'merged';
        g.complete = true;
        checkGroupMerged();
    """)
    assert len(r["toasts"]) == 1  # the group's, not a second one from the title grouping


MISSING_SCENARIO = """
    var src = pr('Merged');
    trackerRows = [src];
    var g = grp('g1', { 'release/3.8': tgt('missing', { missing_since: 111 }) }, { source_tracker_id: src.id });
    backportGroups = [g];
"""


def test_missing_target_alerts_once_with_a_sticky_toast_and_desktop_notification():
    r = _run_group(MISSING_SCENARIO + """
        checkBackportMissing();
        checkBackportMissing();
        out.desktop[0].onclick();
    """)
    assert len(r["toasts"]) == 1
    assert r["toasts"][0]["ms"] == 0 and r["toasts"][0]["type"] == "error"
    assert "Backport PR not created" in r["toasts"][0]["message"] and "release/3.8" in r["toasts"][0]["message"]
    assert len(r["desktop"]) == 1 and r["desktop"][0]["sticky"] is True
    assert r["opened"] == ["https://github.com/org/repo/pull/1"]
    assert json.loads(r["stored"]["ghelper.bpAlerted"]) == ["g1|release/3.8|111"]


def test_waiting_and_dismissed_targets_never_alert():
    r = _run_group("""
        backportGroups = [grp('g1', { 'a': tgt('waiting'), 'b': tgt('dismissed'), 'c': tgt('created') })];
        checkBackportMissing();
    """)
    assert r["toasts"] == [] and r["desktop"] == []


def test_target_that_recovers_and_fails_again_alerts_again():
    r = _run_group(MISSING_SCENARIO + """
        checkBackportMissing();
        g.targets['release/3.8'].status = 'created';
        checkBackportMissing();
        g.targets['release/3.8'].status = 'missing';
        g.targets['release/3.8'].missing_since = 222;
        checkBackportMissing();
    """)
    assert len(r["toasts"]) == 2
    assert json.loads(r["stored"]["ghelper.bpAlerted"]) == ["g1|release/3.8|222"]  # stale keys are pruned


def test_several_new_missing_targets_make_one_combined_alert():
    r = _run_group("""
        backportGroups = [grp('g1', { 'a': tgt('missing', { missing_since: 1 }), 'b': tgt('missing', { missing_since: 1 }),
                                       'c': tgt('missing', { missing_since: 1 }), 'd': tgt('missing', { missing_since: 1 }) })];
        checkBackportMissing();
    """)
    assert len(r["toasts"]) == 1 and len(r["desktop"]) == 1
    assert "4 backport PRs not created" in r["toasts"][0]["message"] and "+1 more" in r["toasts"][0]["message"]


def test_source_pr_with_notifications_off_is_silent_but_still_remembered():
    r = _run_group("""
        var src = pr('Merged', { notify: false });
        trackerRows = [src];
        backportGroups = [grp('g1', { 'a': tgt('missing', { missing_since: 1 }) }, { source_tracker_id: src.id })];
        checkBackportMissing();
        checkBackportMissing();
    """)
    assert r["toasts"] == [] and r["desktop"] == []
    assert json.loads(r["stored"]["ghelper.bpAlerted"]) == ["g1|a|1"]


def test_targets_sort_missing_first_and_merged_after_open_ones():
    r = _run_group("""
        var t = pr('Merged');
        trackerRows = [t];
        out.extra = bpEntries(grp('g1', {
            'z-dismissed': tgt('dismissed'), 'm-merged': tgt('created', { pr_state: 'merged' }),
            'w-wait': tgt('waiting'), 'c-open': tgt('created', { pr_state: 'open' }),
            'a-missing': tgt('missing'), 'x-closed': tgt('created', { pr_state: 'closed' }),
            'tracked-merged': tgt('created', { tracker_id: t.id }),
        })).map(function (e) { return e.branch + ':' + e.key; });
    """)
    assert r["extra"] == ["a-missing:missing", "x-closed:closed", "c-open:created", "w-wait:waiting",
                          "m-merged:merged", "tracked-merged:merged", "z-dismissed:dismissed"]


def test_group_visibility_follows_the_filters():
    r = _run_group("""
        var withMissing = grp('a', { 'x': tgt('missing') }, { member_ids: [1] });
        var clean = grp('b', { 'x': tgt('waiting') }, { member_ids: [2] });
        var res = {};
        res.none = [bpGroupVisible(withMissing, new Set()), bpGroupVisible(clean, new Set())];
        missingBackportOnly = true;
        res.missingOnly = [bpGroupVisible(withMissing, new Set()), bpGroupVisible(clean, new Set())];
        missingBackportOnly = false;
        statusFilter = new Set(['failed']);
        res.status = [bpGroupVisible(withMissing, new Set([1])), bpGroupVisible(clean, new Set([1]))];
        out.extra = res;
    """)
    assert r["extra"] == {"none": [True, True], "missingOnly": [True, False], "status": [True, False]}


def test_target_rows_offer_the_right_actions_and_escape_their_content():
    r = _run_group("""
        var g = grp('g<1>', {});
        function row(key, t, branch) {
            return renderBpTarget(g, { branch: branch || 'release/3.9', target: t, key: key });
        }
        out.extra = {
            missing: row('missing', tgt('missing', { reason: '<img src=x onerror=alert(1)>' }), '<b>x</b>'),
            waiting: row('waiting', tgt('waiting')),
            dismissed: row('dismissed', tgt('dismissed')),
            created: row('created', tgt('created', { pr_number: 7, pr_url: 'https://github.com/org/repo/pull/7' })),
            merged: row('merged', tgt('created', { pr_number: 7, pr_url: 'https://github.com/org/repo/pull/7' })),
        };
    """)
    x = r["extra"]
    assert "Dismiss" in x["missing"] and "Not created" in x["missing"]
    assert "<img" not in x["missing"] and "&lt;img" in x["missing"]
    assert "<b>x</b>" not in x["missing"] and "data-gid=\"g&lt;1&gt;\"" in x["missing"]
    assert "Dismiss" in x["waiting"] and "Waiting for bot" in x["waiting"]
    assert "<button" not in x["dismissed"]
    assert "Track" in x["created"] and "#7" in x["created"]
    assert "<button" not in x["merged"]


def test_group_states_are_one_vocabulary_for_tracked_prs_and_bare_targets():
    r = _run_group("""
        var ci = pr('CI pending');
        var merged = pr('Merged');
        trackerRows = [ci, merged];
        var entries = bpEntries(grp('g1', {
            'a-tracked-ci': tgt('created', { tracker_id: ci.id }),
            'b-tracked-merged': tgt('created', { tracker_id: merged.id }),
            'c-missing': tgt('missing'), 'd-missing': tgt('missing'),
            'e-waiting': tgt('waiting'),
            'f-bare-merged': tgt('created', { pr_state: 'merged' }),
            'g-bare-open': tgt('created', { pr_state: 'open' }),
            'h-dismissed': tgt('dismissed'),
        }));
        out.extra = {
            counts: bpStateCounts(entries),
            states: groupStateEntries(bpStateCounts(entries)).map(function (e) { return e.n + ' ' + e.label; }),
        };
    """)
    assert r["extra"]["counts"] == {"pending": 1, "merged": 2, "bp_missing": 2, "bp_waiting": 1, "bp_untracked": 1}
    # missing first, then the usual order; dismissed targets are not counted at all
    assert r["extra"]["states"] == ["2 not created", "1 CI pending", "2 merged", "1 waiting for bot", "1 not tracked"]


def test_group_rollup_is_the_most_pressing_state_with_the_breakdown_as_tooltip():
    r = _run_group("""
        out.extra = {
            mixed: groupRollup({ failed: 1, ready: 2, merged: 1 }),
            missing: groupRollup({ bp_missing: 2, merged: 3 }),
            done: groupRollup({ merged: 3 }),
            late: groupRollup({ merged: 2, bp_untracked: 1 }),
            empty: groupRollup({}),
        };
    """)
    x = r["extra"]
    assert x["mixed"] == {"cls": "failed", "label": "1 CI failed", "title": "1 CI failed · 2 passing · 1 merged"}
    assert x["missing"]["label"] == "2 not created" and x["missing"]["cls"] == "failed"
    assert x["done"] == {"cls": "merged", "label": "All merged", "title": "3 merged"}
    assert x["late"]["label"] == "1 not tracked"
    assert x["empty"]["label"] == "No PRs"
