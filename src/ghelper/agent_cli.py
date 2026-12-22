"""`ghelper status` and `ghelper failures`: compact, non-interactive CI views for agents.

Registered on the main group by ``cli.py``.  The logic lives in
:mod:`ghelper.agent`, shared with the MCP server; imported lazily so importing
``ghelper.cli`` never loads it twice over.
"""
from __future__ import annotations

import json
from dataclasses import asdict
from typing import Any, Optional

import click

from ghelper.cli import _new_github, _optional_token_option_callback

_token_option = click.option(
    "-t", "--token",
    envvar="GITHUB_TOKEN",
    default=None,
    callback=_optional_token_option_callback,
    help="GitHub PAT (env: GITHUB_TOKEN; falls back to saved token from `auth`).",
)
_repo_option = click.option(
    "-R", "--repo", "repo_opt",
    default=None,
    metavar="OWNER/REPO",
    help="Repo for bare PR numbers (default: tracked PRs, then the current git checkout).",
)
_live_option = click.option(
    "--live", is_flag=True, default=False,
    help="Ask GitHub now instead of reading tracker data (untracked PRs are always looked up live).",
)
_json_option = click.option("--json", "as_json", is_flag=True, default=False, help="Machine-readable output.")


def _to_dict(obj: Any) -> dict[str, Any]:
    return asdict(obj)


@click.command("status")
@click.argument("refs", nargs=-1, metavar="[PR]...")
@_repo_option
@_token_option
@_live_option
@click.option("--failing", "failing_only", is_flag=True, default=False, help="Only list failing PRs.")
@click.option("--all", "expand_all", is_flag=True, default=False, help="List every PR on its own line (default folds passed/unknown/merged).")
@_json_option
def status_cmd(
    refs: tuple[str, ...],
    repo_opt: Optional[str],
    token: Optional[str],
    live: bool,
    failing_only: bool,
    expand_all: bool,
    as_json: bool,
) -> None:
    """CI status and merge conflicts of PRs in a few lines.

    PR is owner/repo#N, a PR URL, or a bare number (see -R). With no PR, every
    tracked PR: failing and pending ones one per line, the rest folded into
    counts. A PR that conflicts with its base is always listed on its own line,
    marked [merge conflicts]. Backport groups follow: PRs a merged change still
    has to reach, with the branches whose backport PR was never created. Reads
    local tracker data unless --live; no progress output.
    """
    from ghelper import agent

    got = agent.collect_statuses(
        list(refs),
        agent.load_trackers(),
        g=_new_github(token) if token else None,
        default_repo=repo_opt,
        live=live,
        repo_configs=agent.load_repo_configs(),
    )
    groups = agent.select_backport_groups(
        agent.load_backport_groups(),
        [(s.repo, s.number) for s in got.statuses] if refs else None,
        failing_only=failing_only,
    )
    if as_json:
        shown = [s for s in got.statuses if not failing_only or s.word == "failed"]
        click.echo(json.dumps({
            "prs": [{**_to_dict(s), "word": s.word} for s in shown],
            "backports": groups,
            "notes": got.notes,
        }))
        return
    if got.statuses:
        click.echo(agent.format_status(got.statuses, failing_only=failing_only, expand_all=expand_all))
    backports = agent.format_backports(groups)
    if backports:
        click.echo(backports)
    for note in got.notes:
        click.echo(note)


@click.command("failures")
@click.argument("refs", nargs=-1, metavar="[PR]...")
@_repo_option
@_token_option
@_live_option
@click.option("--run", "run_id", type=int, default=None, help="Workflow run id (default: the PR's first failing run).")
@click.option("--job", default=None, metavar="REGEX", help="Only failed jobs whose name matches.")
@click.option("--grep", default=None, metavar="REGEX", help="Override the repo log_filter; supports trailing +N/-N context.")
@click.option(
    "--max-lines", type=click.IntRange(0, 5000), default=60, show_default=True,
    help="Cap per PR (keeps the first failure and the summary); 0 = no cap.",
)
@click.option(
    "--out", "out_dir", default=None, metavar="DIR",
    help="Where full cleaned job logs are saved (default: ~/.ghelper-logs, pruned after 7 days).",
)
@_json_option
def failures_cmd(
    refs: tuple[str, ...],
    repo_opt: Optional[str],
    token: Optional[str],
    live: bool,
    run_id: Optional[int],
    job: Optional[str],
    grep: Optional[str],
    max_lines: int,
    out_dir: Optional[str],
    as_json: bool,
) -> None:
    """Why CI is failing: the first failed job's log, cut down to what explains it.

    With no PR, every tracked PR that is failing. Output per PR: status line,
    failed job and step, other failed jobs by name, then the excerpt as
    `<line>: <text>` numbered against the saved full log (path printed), so
    `sed -n` / `rg` on that file goes deeper without another download. Uses the
    repo's log_filter when set, else the failing step's tail and failure blocks.
    """
    from ghelper import agent

    if not token:
        raise click.UsageError(
            "No GitHub token available. Run `ghelper auth` to set one up, or export GITHUB_TOKEN=<token>."
        )
    if run_id is not None and len(refs) != 1:
        raise click.UsageError("--run needs exactly one PR.")
    failures, notes = agent.collect_failures(
        list(refs),
        agent.load_trackers(),
        g=_new_github(token),
        token=token,
        default_repo=repo_opt,
        live=live,
        repo_configs=agent.load_repo_configs(),
        run_id=run_id,
        job=job,
        grep=grep,
        max_lines=max_lines,
        out_dir=out_dir,
    )
    if as_json:
        click.echo(json.dumps({"failures": [_to_dict(f) for f in failures], "notes": notes}))
        return
    click.echo(agent.format_failures(failures, notes))


def register(group: click.Group) -> None:
    group.add_command(status_cmd)
    group.add_command(failures_cmd)
