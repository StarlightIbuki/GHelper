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

Everything a client pays for here is tokens: the tool schemas ride in every
conversation, and each result is read by the model.  So there are three tools
with one-line descriptions, and results come from :mod:`ghelper.agent`, which
folds passing PRs into a line and cuts a failed-job log down to the lines that
explain the failure.  The same views are on the command line (`ghelper status`,
`ghelper failures`) for agents that prefer a shell.
"""
from __future__ import annotations

import asyncio
from typing import Any, Optional

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from ghelper import agent
from ghelper.cli import _new_github
from ghelper.server import _PR_URL_RE, JSONRPCServer

READ_ONLY = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=True)

_INSTRUCTIONS = (
    "CI status of GitHub PRs. A PR is `owner/repo#N`, a PR URL, or a bare N when its repo "
    "is unambiguous. Start with pr_status; for a failing PR call pr_failures before guessing at a cause."
)


def _github(server: JSONRPCServer):
    if getattr(server, "_gh", None) is not None:
        return server._gh
    token = getattr(server, "token", None)
    return _new_github(token) if token else None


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

    async def _state() -> tuple[list[dict[str, Any]], dict[str, Any]]:
        listed = await server._tracker_list()
        return listed.get("trackers") or [], listed.get("repo_configs") or {}

    async def _backports(got: "agent.Collected", refs: Optional[list[str]], failing_only: bool) -> str:
        listed = await server._tracker_list()
        groups = agent.select_backport_groups(
            listed.get("backport_groups") or [],
            [(s.repo, s.number) for s in got.statuses] if refs else None,
            failing_only=failing_only,
        )
        return agent.format_backports(groups)

    @mcp.tool(annotations=READ_ONLY)
    async def pr_status(
        refs: Optional[list[str]] = None, failing_only: bool = False, live: bool = False
    ) -> str:
        """CI status and merge conflicts of PRs, folded to a few lines, plus backports not yet created. No refs = every tracked PR. live=true asks GitHub now (untracked PRs are always live)."""
        trackers, configs = await _state()
        got = await asyncio.to_thread(
            agent.collect_statuses,
            list(refs or []),
            trackers,
            g=_github(server),
            live=live,
            repo_configs=configs,
        )
        parts = [agent.format_status(got.statuses, failing_only=failing_only)] if got.statuses else []
        parts.append(await _backports(got, refs, failing_only))
        return "\n".join([p for p in parts if p] + got.notes) or "no PRs"

    @mcp.tool(annotations=READ_ONLY)
    async def pr_failures(
        refs: Optional[list[str]] = None,
        max_lines: int = agent.DEFAULT_MAX_LINES,
        job: Optional[str] = None,
        live: bool = False,
    ) -> str:
        """Why CI fails: first failed job's log cut to the lines that explain it, numbered against a saved full log (path given). No refs = every tracked failing PR. job=regex picks another failed job."""
        trackers, configs = await _state()
        gh = _github(server)
        failures, notes = await asyncio.to_thread(
            agent.collect_failures,
            list(refs or []),
            trackers,
            g=gh,
            token=str(getattr(server, "token", "") or ""),
            live=live,
            repo_configs=configs,
            job=job,
            max_lines=max_lines,
        )
        return agent.format_failures(failures, notes) or "no failures"

    @mcp.tool(annotations=READ_ONLY)
    async def my_prs(
        repo: Optional[str] = None, include_closed: bool = False, include_drafts: bool = False
    ) -> str:
        """PRs assigned to the authenticated user (GitHub search), with CI status, folded like pr_status."""
        result = await server._get_assigned_prs(
            repo=repo, include_closed=include_closed, include_drafts=include_drafts
        )
        statuses = []
        for e in result.get("entries") or []:
            m = _PR_URL_RE.search(str(e.get("url") or ""))
            if m:
                statuses.append(
                    agent.PRStatus(
                        m.group("repo"), int(m.group("num")),
                        title=str(e.get("branch") or ""), detail=str(e.get("detail") or ""),
                    )
                )
        return agent.format_status(statuses) if statuses else "none found"

    @mcp.prompt()
    def triage_ci_failures() -> str:
        """Guided flow for diagnosing why tracked PRs are failing CI."""
        return (
            "1. pr_failures() with no arguments: every tracked failing PR with its failure excerpt.\n"
            "2. Name the likely root cause per PR from the excerpt. If it is not enough, read the "
            "saved log file it names (sed -n / rg) or call pr_failures(refs=[...], job=...) for another job.\n"
            "3. For a PR outside the tracked list, pr_status(refs=[...]) or my_prs first."
        )

    return mcp


def run(token: Optional[str] = None) -> None:
    """Entry point used by `ghelper mcp`. Builds its own server and runs over stdio."""
    server = JSONRPCServer(token=token)
    create_mcp_server(server).run(transport="stdio")
