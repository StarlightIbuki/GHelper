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
    "checkGroupMerged",
]


def _runtime():
    node = shutil.which("node")
    if node:
        return node
    return shutil.which("jsc") or (JSC_MAC if Path(JSC_MAC).exists() else None)


RUNTIME = _runtime()
pytestmark = pytest.mark.skipif(RUNTIME is None, reason="no JS runtime (node or jsc) available")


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
var out = { toasts: [], desktop: [], opened: [] };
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
    });
}
"""


def _run(scenario: str) -> dict:
    source = INDEX_HTML.read_text()
    code = "\n".join([PRELUDE, *(_extract(source, n) for n in FUNCTIONS), scenario])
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
