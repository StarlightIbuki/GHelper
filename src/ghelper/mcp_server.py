"""MCP server exposing ghelper's PR/CI tracking to AI assistants.

``create_mcp_server`` builds a fresh FastMCP instance bound to a given
JSONRPCServer, so the same tool set can run two ways:

* Standalone (``ghelper mcp``, stdio transport) — builds its own JSONRPCServer
  that loads the same on-disk cache/tracker files (``~/.ghelper-cache.jsonl``,
  ``~/.ghelper-trackers.json``) the CLI and HTTP server share, so it works with
  or without a `ghelper watch` process also running.
* Embedded (``ghelper watch --serve --mcp``, streamable-http transport) —
  shares the *same in-memory* JSONRPCServer instance the web UI/JSON-RPC API
  use, in the same process, so MCP tool calls see live state immediately with
  no extra disk round-trip.

Tool outputs are plain markdown text, not raw JSON — MCP tool results are read
by the model directly, so the condensing (which job failed, which log lines
matter) happens here rather than being left to the caller.
"""
from __future__ import annotations

import asyncio
from typing import Any, Optional

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from ghelper.cli import _RETRY_CONCLUSIONS
from ghelper.server import _PR_URL_RE, JSONRPCServer

READ_ONLY = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=True)
WRITE = ToolAnnotations(readOnlyHint=False, idempotentHint=False, openWorldHint=True)

_INSTRUCTIONS = (
    "Tools for checking on GitHub pull requests and their CI runs that "
    "ghelper is tracking (or that are assigned to the current user).\n\n"
    "list_tracked_prs finds PRs ghelper is watching; list_my_prs finds PRs "
    "assigned to the current user on GitHub; get_pr_ci_status looks up one "
    "specific PR by number (a PR can show up in more than one of these). "
    "Every tool that identifies a single PR takes pr_number (plus an "
    "optional repo, only needed if that PR number is tracked in more than "
    "one repo) — there's no separate id to look up first. Whenever a PR is "
    "reported with failing CI, call get_failing_job_log with that same "
    "pr_number to see the grepped failure lines before speculating about "
    "the cause. Tracked status is normally kept fresh by a background "
    "'ghelper watch' process; only call refresh_tracker when the user wants "
    "a live re-check right now."
)


def _fmt_tracker_line(t: dict[str, Any]) -> str:
    repo = str(t.get("repo") or "?")
    pr_number = t.get("pr_number") or 0
    title = str(t.get("pr_title") or "").strip()
    detail = str(t.get("last_detail") or "unknown")
    label = f"{repo}#{pr_number}" + (f" — {title}" if title else "")
    line = f"- {label}: **{detail}**"
    if str(t.get("backport_target") or ""):
        line += f" (backport → {t['backport_target']})"
    if not t.get("active", True):
        line += " [paused]"
    failing = [
        j for j in (t.get("jobs") or [])
        if str(j.get("conclusion") or "").lower() in _RETRY_CONCLUSIONS and j.get("failed_jobs")
    ]
    if failing:
        names = ", ".join(sorted({fj for j in failing for fj in j.get("failed_jobs", [])}))
        line += f"\n  failing checks: {names} — call get_failing_job_log(pr_number={pr_number}, repo=\"{repo}\") for details"
    if t.get("last_error"):
        line += f"\n  error: {t['last_error']}"
    return line


def _tracker_key(t: dict[str, Any]) -> Optional[tuple[str, int]]:
    """(repo, pr_number) for a tracker, lowercased.

    Freshly-added trackers only get `repo`/`pr_number` populated after their
    first successful poll — until then, fall back to parsing `target` so a
    just-added tracker is still recognized before `ghelper watch` has caught
    up with it.
    """
    repo = str(t.get("repo") or "").strip()
    pr_number = int(t.get("pr_number") or 0)
    if repo and pr_number:
        return (repo.lower(), pr_number)
    match = _PR_URL_RE.search(str(t.get("target") or ""))
    if match:
        return (match.group("repo").lower(), int(match.group("num")))
    return None


def _matching_trackers(
    trackers: list[dict[str, Any]], pr_number: int, repo: Optional[str]
) -> list[dict[str, Any]]:
    """Trackers whose repo+pr_number match, filtered by *repo* if given (case-insensitive)."""
    out = []
    for t in trackers:
        key = _tracker_key(t)
        if key is None or key[1] != pr_number:
            continue
        if repo is not None and key[0] != repo.lower():
            continue
        out.append(t)
    return out


def _ambiguous_tracker_error(pr_number: int, matches: list[dict[str, Any]]) -> str:
    repos = ", ".join(sorted({str(t.get("repo") or "?") for t in matches}))
    return f"#{pr_number} is tracked in more than one repo ({repos}) — pass repo= to disambiguate."


def create_mcp_server(
    server: JSONRPCServer,
    *,
    host: str = "127.0.0.1",
    port: int = 8000,
) -> FastMCP:
    """Build a FastMCP instance whose tools operate on *server* directly.

    *host*/*port* only matter for the streamable-http transport (ignored for
    stdio) — set them to whatever the caller will actually bind to.
    """
    mcp = FastMCP("ghelper", instructions=_INSTRUCTIONS, host=host, port=port)

    @mcp.tool(annotations=READ_ONLY)
    async def list_tracked_prs() -> str:
        """List every PR ghelper is currently tracking, with CI status and which checks are failing.

        Use this first when asked about CI status, "what's failing", or "what's
        ghelper watching" — it's the cheapest, most current view since it's read
        straight from the local cache with no GitHub API calls.
        """
        result = await server._tracker_list()
        trackers = result.get("trackers") or []
        if not trackers:
            return "No PRs are currently tracked. (Nothing has been added via `ghelper watch <PR-url>` yet.)"
        return "\n".join(_fmt_tracker_line(t) for t in trackers)

    @mcp.tool(annotations=READ_ONLY)
    async def get_failing_job_log(
        pr_number: int, repo: Optional[str] = None, run_id: Optional[int] = None
    ) -> str:
        """Fetch and grep the log for a tracked PR's failing CI job.

        Identify the PR by pr_number alone; pass repo ("owner/name") too only if
        that PR number happens to be tracked in more than one repo. Downloads
        the failing job's log (once; cached after), applies the repo's
        configured grep/context rules, and returns the matching lines. Omit
        run_id to use the tracker's first recorded failing run.
        """
        tracked = await server._tracker_list()
        matches = _matching_trackers(tracked.get("trackers") or [], pr_number, repo)
        if not matches:
            scope = f"{repo}#{pr_number}" if repo else f"#{pr_number}"
            return f"No tracked PR matches {scope}."
        if len(matches) > 1:
            return _ambiguous_tracker_error(pr_number, matches)
        tracker_id = int(matches[0].get("id", 0) or 0)
        result = await server._tracker_log_excerpt(tracker_id, run_id)
        if result.get("error"):
            return f"Could not get a log excerpt: {result['error']}"
        lines = result.get("lines") or []
        header = f"Run: {result.get('run_name', '?')} (run_id={result.get('run_id')})"
        if result.get("job_name"):
            header += f", job: {result['job_name']}"
        if not lines:
            return f"{header}\n\n(no matching lines for the configured log filter)"
        body = "\n".join(str(l) for l in lines)
        footer = "\n\n(truncated — this is the first 500 matching lines)" if result.get("truncated") else ""
        return f"{header}\n\n```\n{body}\n```{footer}"

    @mcp.tool(annotations=READ_ONLY)
    async def list_my_prs(
        repo: Optional[str] = None,
        include_closed: bool = False,
        include_drafts: bool = False,
    ) -> str:
        """List GitHub PRs assigned to the authenticated user, with CI status.

        This queries GitHub directly (via search), unlike list_tracked_prs which
        only reflects what's been explicitly added to ghelper's watch list. Use
        this for "what PRs do I have open" rather than "what is ghelper watching".
        Slower than list_tracked_prs since it may hit the GitHub API for
        not-yet-cached PRs. Entries marked [tracked] are also watched by
        ghelper — for those, pass the PR's number (and repo, from its URL) to
        get_failing_job_log if CI is failing, no lookup needed.
        """
        result, tracked = await asyncio.gather(
            server._get_assigned_prs(
                repo=repo, include_closed=include_closed, include_drafts=include_drafts
            ),
            server._tracker_list(),
        )
        entries = result.get("entries") or []
        if not entries:
            return f"{result.get('title', 'Assigned PRs')}: none found."
        tracked_keys = {
            key for t in (tracked.get("trackers") or []) if (key := _tracker_key(t)) is not None
        }
        lines = [f"# {result.get('title', 'Assigned PRs')}"]
        for e in entries:
            url = str(e.get("url", "") or "")
            match = _PR_URL_RE.search(url)
            is_tracked = bool(
                match and (match.group("repo").lower(), int(match.group("num"))) in tracked_keys
            )
            prefix = "[tracked] " if is_tracked else ""
            lines.append(f"- {prefix}[{e.get('detail', '?')}] {e.get('branch', '')} — {url}")
        return "\n".join(lines)

    @mcp.tool(annotations=READ_ONLY)
    async def get_pr_ci_status(pr_number: int, repo: Optional[str] = None) -> str:
        """Get the last-known CI status for one specific PR by number.

        repo ("owner/name", e.g. "kong/kong") is optional — only pass it if
        that PR number is tracked in more than one repo, or to look up a PR
        that isn't tracked (checking the untracked-PR cache always needs a
        repo). Only returns cached data (no live GitHub call) — the PR must
        have been seen before via list_my_prs, list_tracked_prs, or a live
        `ghelper` process.

        If this PR is tracked by ghelper, the result includes, when CI is
        failing, the failing check names — pass this same pr_number (and
        repo, if you gave one) straight to get_failing_job_log, no separate
        lookup needed.
        """
        tracked = await server._tracker_list()
        matches = _matching_trackers(tracked.get("trackers") or [], pr_number, repo)
        if len(matches) == 1:
            return _fmt_tracker_line(matches[0])
        if len(matches) > 1:
            return _ambiguous_tracker_error(pr_number, matches)

        if not repo:
            return (
                f"No tracker matches #{pr_number}, and repo wasn't given so the "
                'untracked-PR cache can\'t be checked — pass repo= (e.g. "kong/kong").'
            )
        status = await server._get_pr_status(repo, pr_number)
        if status is None:
            return (
                f"No cached status for {repo}#{pr_number}. It may not be tracked yet — "
                "try list_my_prs, or add it with `ghelper watch`."
            )
        title = f" — {status['title']}" if status.get("title") else ""
        line = f"{repo}#{pr_number}{title}: **{status.get('detail', 'unknown')}**"
        if status.get("backport_target"):
            line += f" (backport → {status['backport_target']})"
        line += "\n  (not tracked by ghelper — get_failing_job_log won't find it)"
        return line

    @mcp.tool(annotations=WRITE)
    async def refresh_tracker(pr_number: Optional[int] = None, repo: Optional[str] = None) -> str:
        """Force an immediate live re-check of one PR (by number), or every tracked PR if pr_number is omitted.

        repo is optional — only needed if pr_number is tracked in more than one
        repo. Use only when the user explicitly wants a fresh check right now —
        normal polling from a running `ghelper watch` process keeps trackers
        current without this. Calls GitHub's API directly, so it's slower than
        the other read tools.
        """
        tracker_id: Optional[int] = None
        if pr_number is not None:
            tracked = await server._tracker_list()
            matches = _matching_trackers(tracked.get("trackers") or [], pr_number, repo)
            if not matches:
                scope = f"{repo}#{pr_number}" if repo else f"#{pr_number}"
                return f"No tracker found for {scope}."
            if len(matches) > 1:
                return _ambiguous_tracker_error(pr_number, matches)
            tracker_id = int(matches[0].get("id", 0) or 0)

        await server._tracker_refresh(tracker_id)
        result = await server._tracker_list()
        trackers = result.get("trackers") or []
        if tracker_id is not None:
            trackers = [t for t in trackers if int(t.get("id", 0) or 0) == tracker_id]
        if not trackers:
            return f"No tracker found for #{pr_number}."
        return "\n".join(_fmt_tracker_line(t) for t in trackers)

    @mcp.prompt()
    def triage_ci_failures() -> str:
        """Guided flow for diagnosing why tracked PRs are failing CI."""
        return (
            "Use ghelper's tools to triage CI failures:\n"
            "1. Call list_tracked_prs to see every tracked PR and its status.\n"
            "2. For each one reported as CI failed, call get_failing_job_log with "
            "its pr_number (and repo, only if that number is tracked in more than "
            "one repo) to see the actual grepped failure lines.\n"
            "3. Summarize the likely root cause per PR from the log excerpt — "
            "don't guess without reading it.\n"
            "4. If a PR isn't in the tracked list but the user mentions it, use "
            "get_pr_ci_status or list_my_prs to find it first."
        )

    return mcp


def run(token: Optional[str] = None) -> None:
    """Entry point used by `ghelper mcp`. Builds its own server and runs over stdio."""
    server = JSONRPCServer(token=token)
    create_mcp_server(server).run(transport="stdio")
