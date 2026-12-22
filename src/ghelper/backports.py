"""Backport groups: which branches a merged PR still has to reach, and which are missing.

A *group* belongs to one merged source PR. It exists from the moment that PR merges
with a matching label, whether or not any backport PR has been created, and holds one
*target* per branch the labels ask for. Everything that depends on how a repo works is
plain data:

    intent     label regex -> branch template          (``label_rules``)
    discovery  does a PR with base == branch point back at the source PR?
    failure    nothing found within ``grace_minutes``  (no bot knowledge needed)

Config lives under ``backport`` in ~/.ghelper.json, globally and per repo
(``repos.<repo>.backport``); a per-repo key overrides the global one::

    label_rules       [{"pattern": "^backport (.+)$", "branch": "{1}"}]   (default)
    types             ["fix"]      only these PR types; empty = any labelled PR
    grace_minutes     10           wait this long after merge / labelling before "missing"
    lookback_days     30           ignore sources merged longer ago when first seen
    failure_comment   regex        a source-PR comment naming the branch explains a miss
    find_query        search query for bots that never mention the source PR number;
                      ``{n}`` source number, ``{branch}`` target branch
    auto_track        true         track discovered backport PRs automatically
    auto_discover     false        find your newly merged, labelled PRs and track them
                      (the group then appears by itself); off by default
    discover_query    "author:@me" extra search terms for that sweep, appended to
                      ``repo:<repo> is:pr is:merged merged:>=<lookback date>``

This module is pure: it takes observations and returns the next state, so the poller
only has to fetch.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

from .issue_refs import _render, repo_entry_key

logger = logging.getLogger(__name__)

WAITING = "waiting"
CREATED = "created"
MISSING = "missing"
DISMISSED = "dismissed"

DEFAULT_LABEL_RULES = [{"pattern": r"^backport (.+)$", "branch": "{1}"}]
DEFAULT_GRACE_SECONDS = 600
DEFAULT_LOOKBACK_DAYS = 30
DEFAULT_DISCOVER_QUERY = "author:@me"
MAX_TARGETS = 30
_EXCERPT_CHARS = 200


@dataclass(frozen=True)
class LabelRule:
    pattern: "re.Pattern[str]"
    branch: str = "{1}"


@dataclass(frozen=True)
class Settings:
    label_rules: tuple[LabelRule, ...] = ()
    types: frozenset[str] = frozenset()
    grace_seconds: int = DEFAULT_GRACE_SECONDS
    lookback_days: int = DEFAULT_LOOKBACK_DAYS
    failure_comment: Optional["re.Pattern[str]"] = None
    find_query: str = ""
    auto_track: bool = True
    auto_discover: bool = False
    discover_query: str = DEFAULT_DISCOVER_QUERY


def parse_label_rules(raw: Any) -> list[LabelRule]:
    """Compile rule dicts; an invalid entry is logged and skipped, never fatal."""
    rules: list[LabelRule] = []
    if not isinstance(raw, (list, tuple)):
        return rules
    for i, item in enumerate(raw):
        if not isinstance(item, dict) or not isinstance(item.get("pattern"), str) or not item["pattern"]:
            logger.warning("backport label rule #%d ignored: needs a 'pattern'", i)
            continue
        try:
            compiled = re.compile(item["pattern"], re.IGNORECASE)
        except re.error as exc:
            logger.warning("backport label rule #%d ignored: bad pattern: %s", i, exc)
            continue
        rules.append(LabelRule(compiled, str(item.get("branch") or "{1}")))
    return rules


def _compile(value: Any) -> Optional["re.Pattern[str]"]:
    if not isinstance(value, str) or not value:
        return None
    try:
        return re.compile(value, re.IGNORECASE)
    except re.error as exc:
        logger.warning("backport pattern %r ignored: %s", value, exc)
        return None


def _positive(value: Any, default: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return v if v > 0 else default


def settings_from_config(cfg: Any, repo: str) -> Settings:
    """Merge ``backport`` blocks: per-repo keys override global ones, defaults fill the rest."""
    cfg = cfg if isinstance(cfg, dict) else {}
    layers: list[dict[str, Any]] = []
    repos = cfg.get("repos")
    key = repo_entry_key(repos, repo)
    if key is not None and isinstance(repos[key], dict) and isinstance(repos[key].get("backport"), dict):
        layers.append(repos[key]["backport"])
    if isinstance(cfg.get("backport"), dict):
        layers.append(cfg["backport"])

    def pick(name: str) -> Any:
        return next((layer[name] for layer in layers if name in layer), None)

    rules: list[LabelRule] = []
    for layer in layers:  # first layer that yields any valid rule wins; layers are not unioned
        rules = parse_label_rules(layer.get("label_rules"))
        if rules:
            break
    if not rules:
        rules = parse_label_rules(DEFAULT_LABEL_RULES)

    types = pick("types")
    auto_track = pick("auto_track")
    return Settings(
        label_rules=tuple(rules),
        types=frozenset(str(t).strip().lower() for t in types if str(t).strip()) if isinstance(types, list) else frozenset(),
        grace_seconds=int(_positive(pick("grace_minutes"), DEFAULT_GRACE_SECONDS / 60) * 60),
        lookback_days=int(_positive(pick("lookback_days"), DEFAULT_LOOKBACK_DAYS)),
        failure_comment=_compile(pick("failure_comment")),
        find_query=str(pick("find_query") or ""),
        auto_track=True if auto_track is None else bool(auto_track),
        auto_discover=bool(pick("auto_discover")),
        discover_query=str(pick("discover_query") or DEFAULT_DISCOVER_QUERY).strip(),
    )


def parse_iso(value: Any) -> float:
    """GitHub's ISO-8601 timestamp (or datetime) as epoch seconds; 0.0 when absent."""
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).timestamp()
    if not isinstance(value, str) or not value:
        return 0.0
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def targets_from_labels(labels: Iterable[str], rules: Iterable[LabelRule]) -> dict[str, str]:
    """``{branch: label}`` in label order; the first label that names a branch wins."""
    out: dict[str, str] = {}
    for label in labels:
        label = str(label or "")
        for rule in rules:
            m = rule.pattern.search(label)
            if not m:
                continue
            groups: dict[str, Optional[str]] = {str(i): m.group(i) for i in range(m.re.groups + 1)}
            groups.update({name: m.group(name) for name in m.re.groupindex})
            branch = (_render(rule.branch, groups, quote_values=False) or "").strip()
            if branch and branch not in out:
                out[branch] = label
    return dict(list(out.items())[:MAX_TARGETS])


def group_id(repo: str, source_number: int) -> str:
    return "%s#%d" % (repo.lower(), int(source_number))


def _new_target(label: str, since: float) -> dict[str, Any]:
    return {
        "status": WAITING,
        "label": label,
        "since": since,
        "missing_since": 0.0,
        "reason": "",
        "pr_number": 0,
        "pr_url": "",
        "pr_state": "",
    }


def create_group(
    repo: str,
    number: int,
    *,
    url: str,
    title: str,
    pr_type: str,
    labels: Iterable[str],
    merged_at: float,
    settings: Settings,
    now: Optional[float] = None,
) -> Optional[dict[str, Any]]:
    """A group for a just-merged PR, or None when it should not have one.

    None means: no label names a branch, the PR type is filtered out, or it merged
    longer ago than ``lookback_days`` (so adopting an old tracker does not raise a
    wave of alerts for backports nobody wants any more).
    """
    now = time.time() if now is None else now
    if settings.types and (pr_type or "").lower() not in settings.types:
        return None
    if merged_at and now - merged_at > settings.lookback_days * 86400:
        return None
    wanted = targets_from_labels(labels, settings.label_rules)
    if not wanted:
        return None
    merged_at = merged_at or now
    return {
        "id": group_id(repo, number),
        "repo": repo,
        "source_number": int(number),
        "source_url": url,
        "title": title,
        "pr_type": pr_type,
        "merged_at": merged_at,
        "created_ts": now,
        "complete": False,
        "targets": {b: _new_target(lbl, merged_at) for b, lbl in wanted.items()},
    }


def mentions_source(candidate: dict[str, Any], source_number: int) -> bool:
    """Does *candidate* (title / body / head ref) point back at the source PR?"""
    n = int(source_number)
    if int(candidate.get("number") or 0) == n:
        return False
    text = "%s\n%s" % (candidate.get("title") or "", candidate.get("body") or "")
    if re.search(r"(?<![\w/&])#%d(?!\d)" % n, text):
        return True
    return bool(re.search(r"(?<!\d)%d(?!\d)" % n, str(candidate.get("head") or "")))


_STATE_RANK = {"merged": 0, "open": 1, "closed": 2}


def find_backport_pr(
    candidates: Iterable[dict[str, Any]], source_number: int, branch: str
) -> Optional[dict[str, Any]]:
    """The candidate that backports the source into *branch*; merged beats open beats closed."""
    matches = [
        c for c in candidates or ()
        if str(c.get("base") or "") == branch and (c.get("trusted") or mentions_source(c, source_number))
    ]
    if not matches:
        return None
    matches.sort(key=lambda c: (_STATE_RANK.get(str(c.get("state") or "").lower(), 3), -int(c.get("number") or 0)))
    return matches[0]


def _failure_reason(branch: str, obs: dict[str, Any], settings: Settings) -> str:
    if (obs.get("branches") or {}).get(branch) is False:
        return "target branch %s does not exist" % branch
    pattern = settings.failure_comment
    if pattern is None:
        return ""
    for comment in reversed(list(obs.get("comments") or [])):
        text = str(comment or "")
        if branch not in text or not pattern.search(text):
            continue
        line = next((ln.strip() for ln in text.splitlines() if pattern.search(ln)), text.strip())
        return "bot: " + line[:_EXCERPT_CHARS]
    return ""


def advance(
    group: dict[str, Any],
    obs: dict[str, Any],
    settings: Settings,
    now: Optional[float] = None,
) -> list[dict[str, Any]]:
    """Fold one observation of the source PR into *group* (in place); return the events.

    *obs* keys, all optional: ``labels`` (current source labels; absent = unknown, keep
    targets), ``labeled_at`` ({label: epoch}), ``candidates`` (PRs that mention the
    source: number, url, state open|closed|merged, base, head, title, body),
    ``branches`` ({branch: exists}), ``comments`` (source PR comment bodies).

    Events are ``{"type": created|merged|missing|recovered|complete, "branch": ...}``.
    """
    now = time.time() if now is None else now
    events: list[dict[str, Any]] = []
    targets: dict[str, dict[str, Any]] = group["targets"]
    labeled_at = obs.get("labeled_at") or {}
    merged_at = float(group.get("merged_at") or 0)

    if obs.get("labels") is not None:
        wanted = targets_from_labels(obs["labels"], settings.label_rules)
        for branch, label in wanted.items():
            if branch not in targets and len(targets) < MAX_TARGETS:
                targets[branch] = _new_target(label, max(merged_at, float(labeled_at.get(label) or now)))
        for branch in [b for b, t in targets.items() if b not in wanted and t["status"] in (WAITING, MISSING)]:
            del targets[branch]

    for branch, target in targets.items():
        if target["status"] == DISMISSED:
            continue
        found = find_backport_pr(obs.get("candidates"), group["source_number"], branch)
        if found:
            prev_status = target["status"]
            was_merged = target["pr_state"] == "merged"
            target.update(
                status=CREATED,
                pr_number=int(found.get("number") or 0),
                pr_url=str(found.get("url") or ""),
                pr_state=str(found.get("state") or "open").lower(),
                reason="",
                missing_since=0.0,
            )
            if prev_status != CREATED:
                events.append({
                    "type": "recovered" if prev_status == MISSING else "created",
                    "branch": branch,
                    "pr_url": target["pr_url"],
                })
            if target["pr_state"] == "merged" and not was_merged:
                events.append({"type": "merged", "branch": branch})
            continue
        if target["status"] == CREATED:
            continue  # the PR vanished from the candidates (e.g. API hiccup); keep what we knew
        since = max(merged_at, float(labeled_at.get(target["label"]) or 0), float(target["since"] or 0))
        target["since"] = since
        if now - since < settings.grace_seconds:
            target["status"] = WAITING
            continue
        reason = _failure_reason(branch, obs, settings)
        if target["status"] != MISSING:
            target.update(status=MISSING, missing_since=now, reason=reason)
            events.append({"type": "missing", "branch": branch, "reason": reason})
        elif reason and reason != target["reason"]:
            target["reason"] = reason

    if refresh_complete(group):
        events.append({"type": "complete", "branch": ""})
    return events


def refresh_complete(group: dict[str, Any]) -> bool:
    """Recompute ``complete``; True when the group has just become complete."""
    targets = group["targets"]
    done = bool(targets) and all(
        t["status"] == DISMISSED or (t["status"] == CREATED and t["pr_state"] == "merged")
        for t in targets.values()
    )
    newly = done and not group.get("complete")
    group["complete"] = done
    return newly


def overdue_targets(group: dict[str, Any], settings: Settings, now: Optional[float] = None) -> list[str]:
    """Branches with no PR yet whose grace period is over: the only ones worth a search."""
    now = time.time() if now is None else now
    return [
        b for b, t in group["targets"].items()
        if t["status"] in (WAITING, MISSING) and now - float(t["since"] or 0) >= settings.grace_seconds
    ]


def sweep_candidate(
    title: str,
    labels: Iterable[str],
    pr_type: str,
    settings: Settings,
) -> bool:
    """Should a merged PR found by the discovery sweep be tracked?

    Backport PRs themselves are skipped: bots often copy the label onto them.
    """
    if re.search(r"(?i)\b(?:backport|cherry[- ]pick)\b", title or ""):
        return False
    if settings.types and (pr_type or "").lower() not in settings.types:
        return False
    return bool(targets_from_labels(labels, settings.label_rules))


def discover_search_query(repo: str, settings: Settings, now: Optional[float] = None) -> str:
    now = time.time() if now is None else now
    since = datetime.fromtimestamp(now - settings.lookback_days * 86400, tz=timezone.utc).strftime("%Y-%m-%d")
    return " ".join(
        p for p in ("repo:%s" % repo, "is:pr", "is:merged", "merged:>=%s" % since, settings.discover_query) if p
    )


def annotate(groups: Iterable[dict[str, Any]], trackers: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Copies of *groups* joined to the trackers that follow their PRs, for display.

    Adds ``source_tracker_id``, ``member_ids`` (every tracker belonging to the group) and
    a ``tracker_id`` on each target (0 when its backport PR is not tracked), so a client
    never has to work out group membership itself.
    """
    by_pr: dict[tuple[str, int], int] = {}
    for t in trackers:
        repo, number = str(t.get("repo") or "").lower(), int(t.get("pr_number") or 0)
        if repo and number:
            by_pr.setdefault((repo, number), int(t.get("id") or 0))
    out: list[dict[str, Any]] = []
    for group in groups:
        g = {**group, "targets": {b: dict(t) for b, t in group["targets"].items()}}
        repo = str(g["repo"]).lower()
        g["source_tracker_id"] = by_pr.get((repo, int(g["source_number"])), 0)
        members = [g["source_tracker_id"]] if g["source_tracker_id"] else []
        for target in g["targets"].values():
            target["tracker_id"] = by_pr.get((repo, int(target.get("pr_number") or 0)), 0)
            if target["tracker_id"]:
                members.append(target["tracker_id"])
        g["member_ids"] = members
        out.append(g)
    return out


def dismiss_target(group: dict[str, Any], branch: str) -> bool:
    target = group["targets"].get(branch)
    if target is None or target["status"] == DISMISSED:
        return False
    target["status"] = DISMISSED
    return True


def counts(group: dict[str, Any]) -> dict[str, int]:
    out = {WAITING: 0, CREATED: 0, MISSING: 0, DISMISSED: 0}
    for t in group["targets"].values():
        out[t["status"]] = out.get(t["status"], 0) + 1
    return out


def needs_polling(group: dict[str, Any]) -> bool:
    """Complete groups are final; everything else may still change."""
    return not group.get("complete")
