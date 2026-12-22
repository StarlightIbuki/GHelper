"""Find the ticket a PR points to (GitHub issue, Jira, Linear, ...) in its description.

A *rule* is plain data: a regex plus an optional URL template. Rules are tried in
order and the first rule that matches anything wins, so a specific rule (for
example one scoped to an "Issue reference" heading) can fall back to a looser one
when a PR has no such section. Order of precedence:

    per-repo rules  ->  global rules  ->  GitHub's own linked issues  ->  built-in GitHub rules

Rule fields::

    pattern   regex, searched with re.MULTILINE over the description (required)
    url       template for the link; default is the first capture group (or the whole match)
    label     template for the chip text; default is the first capture group (or the whole match)
    name      free text, shown as a tooltip

Templates use ``{0}`` (whole match), ``{1}``... (capture groups), ``{name}``
(named groups) and ``{repo}`` (the PR's ``owner/name``). A match whose referenced
group did not participate is skipped.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Iterable, Optional
from urllib.parse import quote

logger = logging.getLogger(__name__)

MAX_BODY_CHARS = 100_000
MAX_REFS = 10

_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")
_SCHEME_RE = re.compile(r"^https?://", re.IGNORECASE)


@dataclass(frozen=True)
class Rule:
    pattern: "re.Pattern[str]"
    url: str = ""
    label: str = ""
    name: str = ""


_CLOSING = r"(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)"

BUILTIN_GITHUB_RULES_RAW: list[dict[str, str]] = [
    {
        "name": "GitHub issue URL",
        "pattern": r"https://github\.com/([\w.-]+/[\w.-]+)/issues/(\d+)",
        "url": "https://github.com/{1}/issues/{2}",
        "label": "{1}#{2}",
    },
    {
        "name": "GitHub closing keyword",
        "pattern": r"(?i)\b" + _CLOSING + r"\b:?[ \t]+([\w.-]+/[\w.-]+)#(\d+)",
        "url": "https://github.com/{1}/issues/{2}",
        "label": "{1}#{2}",
    },
    {
        "name": "GitHub closing keyword",
        "pattern": r"(?i)\b" + _CLOSING + r"\b:?[ \t]+#(\d+)\b",
        "url": "https://github.com/{repo}/issues/{1}",
        "label": "#{1}",
    },
    {
        "name": "GitHub issue under an issue heading",
        "pattern": r"(?i)^#{1,6}[ \t]*(?:related |linked )?(?:issue|ticket)s?(?: reference)?s?[ \t]*\n+[ \t]*#(\d+)\b",
        "url": "https://github.com/{repo}/issues/{1}",
        "label": "#{1}",
    },
    {
        "name": "owner/repo#N",
        "pattern": r"(?<![\w/.-])([\w.-]+/[\w.-]+)#(\d+)\b",
        "url": "https://github.com/{1}/issues/{2}",
        "label": "{1}#{2}",
    },
]


def parse_rules(raw: Any) -> list[Rule]:
    """Compile rule dicts; an invalid entry is logged and skipped, never fatal."""
    rules: list[Rule] = []
    if not isinstance(raw, (list, tuple)):
        return rules
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            logger.warning("issue rule #%d ignored: not an object", i)
            continue
        pattern = item.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            logger.warning("issue rule #%d ignored: missing 'pattern'", i)
            continue
        try:
            compiled = re.compile(pattern, re.MULTILINE)
        except re.error as exc:
            logger.warning("issue rule #%d ignored: bad pattern %r: %s", i, pattern, exc)
            continue
        rules.append(Rule(
            pattern=compiled,
            url=str(item.get("url") or ""),
            label=str(item.get("label") or ""),
            name=str(item.get("name") or ""),
        ))
    return rules


BUILTIN_GITHUB_RULES: list[Rule] = parse_rules(BUILTIN_GITHUB_RULES_RAW)


def _render(template: str, groups: dict[str, Optional[str]], quote_values: bool) -> Optional[str]:
    """Fill *template*; None when a placeholder has no value."""
    missing = False

    def sub(m: "re.Match[str]") -> str:
        nonlocal missing
        value = groups.get(m.group(1))
        if not value:
            missing = True
            return ""
        return quote(value, safe="/") if quote_values else value

    out = _PLACEHOLDER_RE.sub(sub, template)
    return None if missing else out


def _apply_rule(rule: Rule, text: str, repo: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for m in rule.pattern.finditer(text):
        n_groups = m.re.groups
        primary = next((m.group(i) for i in range(1, n_groups + 1) if m.group(i)), m.group(0))
        groups: dict[str, Optional[str]] = {"0": m.group(0), "repo": repo}
        for idx in range(1, n_groups + 1):
            groups[str(idx)] = m.group(idx)
        for gname in m.re.groupindex:
            groups[gname] = m.group(gname)
        url = _render(rule.url, groups, quote_values=True) if rule.url else primary
        if not url or not _SCHEME_RE.match(url):
            continue
        label = _render(rule.label, groups, quote_values=False) if rule.label else _SCHEME_RE.sub("", primary)
        if not label or url in seen:
            continue
        seen.add(url)
        found.append({"label": label, "url": url, "source": rule.name})
    return found


def _linked_refs(linked: Iterable[dict[str, Any]], repo: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in linked or []:
        url = str(item.get("url") or "")
        number = item.get("number")
        if not url or not number or url in seen or not _SCHEME_RE.match(url):
            continue
        seen.add(url)
        item_repo = str(item.get("repo") or "")
        same_repo = not item_repo or item_repo.lower() == repo.lower()
        out.append({
            "label": ("#%s" % number) if same_repo else "%s#%s" % (item_repo, number),
            "url": url,
            "source": "GitHub linked issue",
            "title": str(item.get("title") or ""),
            "state": str(item.get("state") or "").lower(),
        })
    return out


def extract_refs(
    body: str,
    repo: str,
    rules: Iterable[Rule] = (),
    linked: Iterable[dict[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Return the ticket links for a PR: ``[{label, url, source, title?, state?}]``.

    *rules* are the user's, in priority order. They are followed by *linked*
    (issues GitHub itself resolved for the PR) and the built-in GitHub rules.
    The first stage that yields anything wins.
    """
    text = _HTML_COMMENT_RE.sub("", (body or "")[:MAX_BODY_CHARS].replace("\r\n", "\n"))
    for rule in rules:
        try:
            found = _apply_rule(rule, text, repo)
        except Exception:
            logger.warning("issue rule %r failed", rule.pattern.pattern, exc_info=True)
            continue
        if found:
            return found[:MAX_REFS]
    found = _linked_refs(linked, repo)
    if found:
        return found[:MAX_REFS]
    for rule in BUILTIN_GITHUB_RULES:
        found = _apply_rule(rule, text, repo)
        if found:
            return found[:MAX_REFS]
    return []


def validate_rules(raw: Any) -> list[dict[str, str]]:
    """Strict version of :func:`parse_rules` for saving and importing: raises ValueError."""
    if not isinstance(raw, list):
        raise ValueError("issue_rules must be a list")
    out: list[dict[str, str]] = []
    for i, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            raise ValueError("rule %d: must be an object" % i)
        pattern = item.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise ValueError("rule %d: 'pattern' is required" % i)
        try:
            re.compile(pattern, re.MULTILINE)
        except re.error as exc:
            raise ValueError("rule %d: invalid pattern: %s" % (i, exc))
        entry = {"pattern": pattern}
        for key in ("url", "label", "name"):
            value = item.get(key)
            if value in (None, ""):
                continue
            if not isinstance(value, str):
                raise ValueError("rule %d: '%s' must be a string" % (i, key))
            entry[key] = value
        url = entry.get("url", "")
        if url and not (url.startswith("{") or _SCHEME_RE.match(url)):
            raise ValueError("rule %d: 'url' must start with http(s):// or a {placeholder}" % i)
        out.append(entry)
    return out


def repo_entry_key(repos: Any, repo: str) -> Optional[str]:
    """The key in the ``repos`` config dict for *repo*: exact match, else case-insensitive."""
    if not isinstance(repos, dict):
        return None
    if repo in repos:
        return repo
    wanted = repo.lower()
    return next((k for k in repos if str(k).lower() == wanted), None)


def rules_from_config(cfg: Any, repo: str) -> list[Rule]:
    """Per-repo rules first, then global ones, from the ~/.ghelper.json dict."""
    if not isinstance(cfg, dict):
        return []
    rules: list[Rule] = []
    repos = cfg.get("repos")
    key = repo_entry_key(repos, repo)
    if key is not None and isinstance(repos[key], dict):
        rules.extend(parse_rules(repos[key].get("issue_rules")))
    rules.extend(parse_rules(cfg.get("issue_rules")))
    return rules
