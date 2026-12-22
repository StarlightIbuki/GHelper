"""Batched PR snapshots over GitHub GraphQL.

One GraphQL request resolves many PRs (metadata, labels, reviews and the head
commit's workflow runs), replacing ~3 REST round-trips per PR. The snapshots are
shaped like the PyGithub objects ``_update_tracker`` already consumes, so the
rest of the poll logic is unchanged.
"""
from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any, Callable, Iterable, Optional

import requests

logger = logging.getLogger(__name__)

GRAPHQL_URL = "https://api.github.com/graphql"
# App id of GitHub Actions; filters out check suites from other apps.
_ACTIONS_APP_ID = 15368
# PRs per request. Server-side cost grows with PRs per query, so several
# smaller requests in parallel finish sooner than one big one.
CHUNK_SIZE = 10
MAX_PARALLEL_REQUESTS = 4

_PR_FIELDS = """
  number title body state merged mergedAt mergeable headRefName baseRefName headRefOid
  labels(first: 50) { nodes { name } }
  closingIssuesReferences(first: 10) { nodes { number url title state repository { nameWithOwner } } }
  reviews(last: 100) { nodes { state author { login } } }
  commits(last: 1) { nodes { commit {
    checkSuites(first: 100, filterBy: {appId: %d}) { nodes {
      status conclusion
      workflowRun { databaseId url createdAt workflow { databaseId name } }
    } }
  } } }
""" % _ACTIONS_APP_ID

_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")

Snapshots = dict[tuple[str, int], SimpleNamespace]


class GraphQLRun:
    """Workflow-run summary with the PyGithub WorkflowRun surface the tracker uses.

    Jobs listing and reruns are only needed for failed runs, so they go through
    a real WorkflowRun fetched on demand.
    """

    def __init__(self, data: dict[str, Any], repo: Any) -> None:
        run = data["workflowRun"]
        workflow = run.get("workflow") or {}
        self.id = int(run["databaseId"])
        self.workflow_id = workflow.get("databaseId")
        self.name = str(workflow.get("name") or "")
        self.html_url = str(run.get("url") or "")
        self.created_at = str(run.get("createdAt") or "")
        self.status = str(data.get("status") or "").lower()
        self.conclusion = str(data["conclusion"]).lower() if data.get("conclusion") else None
        self._repo = repo
        self._real: Any = None

    def _resolve(self) -> Any:
        if self._real is None:
            self._real = self._repo.get_workflow_run(self.id)
        return self._real

    def jobs(self, *args: Any, **kwargs: Any) -> Any:
        return self._resolve().jobs(*args, **kwargs)

    def rerun(self) -> Any:
        return self._resolve().rerun()

    def rerun_failed_jobs(self) -> Any:
        return self._resolve().rerun_failed_jobs()


def _build_snapshot(repo_data: dict[str, Any], repo_handle: Any) -> Optional[SimpleNamespace]:
    pr = (repo_data or {}).get("pullRequest")
    if not pr:
        return None
    commits = (pr.get("commits") or {}).get("nodes") or []
    suites: list[Any] = []
    if commits:
        suites = (((commits[0].get("commit") or {}).get("checkSuites") or {}).get("nodes")) or []
    runs = [
        GraphQLRun(s, repo_handle)
        for s in suites
        if s and (s.get("workflowRun") or {}).get("databaseId")
    ]
    # REST lists runs newest-first by creation time, which the dedupe-by-workflow
    # step relies on (ISO-8601 UTC strings sort chronologically).
    runs.sort(key=lambda r: (r.created_at, r.id), reverse=True)
    reviews = [
        SimpleNamespace(
            user=SimpleNamespace(login=((r.get("author") or {}).get("login"))),
            state=str(r.get("state") or ""),
        )
        for r in ((pr.get("reviews") or {}).get("nodes") or [])
        if r
    ]
    labels = [
        SimpleNamespace(name=n.get("name") or "")
        for n in ((pr.get("labels") or {}).get("nodes") or [])
        if n
    ]
    closing_issues = [
        {
            "number": n.get("number"),
            "url": n.get("url") or "",
            "title": n.get("title") or "",
            "state": n.get("state") or "",
            "repo": (n.get("repository") or {}).get("nameWithOwner") or "",
        }
        for n in ((pr.get("closingIssuesReferences") or {}).get("nodes") or [])
        if n
    ]
    return SimpleNamespace(
        number=int(pr["number"]),
        title=pr.get("title") or "",
        body=pr.get("body") or "",
        state=str(pr.get("state") or "").lower(),
        merged=bool(pr.get("merged")),
        merged_at=pr.get("mergedAt"),
        # PyGithub shape: True / False / None (GitHub has not computed it yet).
        mergeable={"MERGEABLE": True, "CONFLICTING": False}.get(str(pr.get("mergeable") or "").upper()),
        head=SimpleNamespace(ref=pr.get("headRefName") or "", sha=pr.get("headRefOid") or ""),
        base=SimpleNamespace(
            ref=pr.get("baseRefName") or "",
            repo=SimpleNamespace(full_name=repo_data.get("nameWithOwner") or ""),
        ),
        labels=labels,
        closing_issues=closing_issues,
        runs=runs,
        get_reviews=lambda: reviews,
    )


def _fetch_chunk(
    session: requests.Session,
    chunk: list[tuple[str, int]],
    get_repo: Callable[[str], Any],
) -> Snapshots:
    parts = []
    aliases: dict[str, tuple[str, int]] = {}
    for i, (repo, number) in enumerate(chunk):
        owner, _, name = repo.partition("/")
        if not (_NAME_RE.match(owner) and _NAME_RE.match(name)):
            continue
        alias = f"p{i}"
        aliases[alias] = (repo, number)
        parts.append(
            f'{alias}: repository(owner: "{owner}", name: "{name}") '
            f"{{ nameWithOwner pullRequest(number: {int(number)}) {{ {_PR_FIELDS} }} }}"
        )
    if not parts:
        return {}
    resp = session.post(GRAPHQL_URL, json={"query": "query { %s }" % " ".join(parts)}, timeout=60)
    resp.raise_for_status()
    data = (resp.json() or {}).get("data") or {}
    out: Snapshots = {}
    for alias, (repo, number) in aliases.items():
        snapshot = _build_snapshot(data.get(alias) or {}, get_repo(repo))
        if snapshot is not None:
            out[(repo.lower(), number)] = snapshot
    return out


def fetch_pr_snapshots(
    token: str,
    targets: Iterable[tuple[str, int]],
    get_repo: Callable[[str], Any],
) -> Snapshots:
    """Snapshots keyed by (lowercased repo, number).

    PRs GraphQL could not resolve (or whose request failed) are simply absent,
    so callers fall back to the REST path for them. *get_repo* maps "owner/name"
    to a PyGithub repository handle used for the on-demand job/rerun calls.
    """
    unique = list(dict.fromkeys((str(r), int(n)) for r, n in targets))
    if not unique:
        return {}
    chunks = [unique[i : i + CHUNK_SIZE] for i in range(0, len(unique), CHUNK_SIZE)]
    session = requests.Session()
    session.headers.update({"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})

    def _run(chunk: list[tuple[str, int]]) -> Snapshots:
        try:
            return _fetch_chunk(session, chunk, get_repo)
        except Exception as exc:
            logger.warning("GraphQL batch of %d PRs failed, falling back to REST: %s", len(chunk), exc)
            return {}

    out: Snapshots = {}
    with ThreadPoolExecutor(min(len(chunks), MAX_PARALLEL_REQUESTS)) as ex:
        for part in ex.map(_run, chunks):
            out.update(part)
    return out
