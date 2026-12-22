"""Token-lean views of PR CI state, for AI agents (CLI and MCP share this module).

Two questions cover almost everything an agent asks about CI:

* *What is the state of these PRs?*  -> :func:`collect_statuses` / :func:`format_status`
* *Why is this one failing?*         -> :func:`collect_failures` / :func:`format_failures`

Every output is built to be read by a model: passing PRs collapse into one line,
failing jobs are named once, and a failed-job log is reduced to the lines that
explain the failure (timestamps/ANSI stripped, repeats folded, capped).  The full
cleaned log is kept on disk and the output names the path and line numbers, so
an agent can ``sed -n``/``rg`` further instead of re-fetching or guessing.
"""
from __future__ import annotations

import bisect
import json
import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

from github import Github

from ghelper.cli import (
    _RETRY_CONCLUSIONS,
    _GrepSpec,
    _collect_failed_jobs,
    _decode_log_archive,
    _download_binary,
    _get_repo_lazy,
    _get_repo_log_filter,
    _job_logs_url,
    _load_pr_status_cache,
    _parse_grep_spec,
    _parse_log_filter,
    _pick_pr_status,
    _pr_has_conflicts,
    _select_failed_jobs,
)

TRACKERS_PATH = Path.home() / ".ghelper-trackers.json"
REPO_CONFIGS_PATH = Path.home() / ".ghelper-repo-configs.json"
BACKPORTS_PATH = Path.home() / ".ghelper-backports.json"
DEFAULT_LOG_DIR = Path.home() / ".ghelper-logs"

DEFAULT_MAX_LINES = 60
_STALE_AFTER_S = 15 * 60
_LOG_KEEP_S = 7 * 24 * 3600
_MAX_JOB_DOWNLOADS = 5
_WORKERS = 4

_WORD = {
    "CI failed": "failed",
    "CI pending": "pending",
    "CI passed": "passed",
    "CI unavailable": "unknown",
    "Merged": "merged",
    "Closed": "closed",
}
_ORDER = ("failed", "pending", "unknown", "passed", "merged", "closed")
# Shown one per line; the rest collapse into a single "word (n): refs" line.
_EXPANDED = ("failed", "pending")


class RefError(ValueError):
    """A PR reference that cannot be turned into owner/repo#number."""


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

@dataclass
class RunInfo:
    id: int
    name: str
    conclusion: str
    jobs: list[str] = field(default_factory=list)  # names of failed jobs in the run


@dataclass
class PRStatus:
    repo: str
    number: int
    title: str = ""
    detail: str = ""  # "CI failed", "CI passed", ... (the dashboard's vocabulary)
    failing: list[RunInfo] = field(default_factory=list)
    backport_target: str = ""
    paused: bool = False
    conflicts: bool = False  # open PR that cannot merge into its base
    age_s: Optional[float] = None  # seconds since the data was fetched; None = just now
    source: str = ""  # tracker | live | cache
    error: str = ""

    def __post_init__(self) -> None:
        # Live PyGithub runs, kept so a follow-up log fetch need not re-request them.
        # Not a dataclass field: asdict() would deep-copy them.
        self._run_objs: dict[int, Any] = {}

    @property
    def word(self) -> str:
        return _WORD.get(self.detail, "unknown")

    @property
    def ref(self) -> str:
        return f"{self.repo}#{self.number}"


@dataclass
class Excerpt:
    lines: list[str]
    omitted: int = 0  # rendered lines dropped by the cap
    total_lines: int = 0  # lines in the whole log


@dataclass
class Failure:
    status: PRStatus
    run: Optional[RunInfo] = None
    job: str = ""
    conclusion: str = ""
    steps: list[str] = field(default_factory=list)
    other_jobs: list[str] = field(default_factory=list)
    log_path: str = ""
    excerpt: Optional[Excerpt] = None
    note: str = ""  # why there is no excerpt, or what to know about it


# ---------------------------------------------------------------------------
# References
# ---------------------------------------------------------------------------

_REF_URL = re.compile(r"github\.com/(?P<repo>[^/\s]+/[^/\s]+)/pull/(?P<num>\d+)")
_REF_SHORT = re.compile(r"^(?P<repo>[\w.-]+/[\w.-]+)#(?P<num>\d+)$")
_REF_NUM = re.compile(r"^#?(?P<num>\d+)$")
_REMOTE_RE = re.compile(r"github\.com[:/](?P<repo>[^/\s]+/[^/\s]+?)(?:\.git)?/?$")


def repo_from_git(cwd: Optional[str] = None) -> Optional[str]:
    """owner/repo of the checkout in *cwd* (``upstream`` remote first, then ``origin``)."""
    for remote in ("upstream", "origin"):
        try:
            out = subprocess.run(
                ["git", "remote", "get-url", remote],
                cwd=cwd, capture_output=True, text=True, timeout=5,
            ).stdout.strip()
        except Exception:
            continue
        m = _REMOTE_RE.search(out)
        if m:
            return m.group("repo")
    return None


def tracker_key(t: dict[str, Any]) -> Optional[tuple[str, int]]:
    """(repo, pr_number) of a tracker, repo lowercased.

    A tracker only gets ``repo``/``pr_number`` after its first poll; until then
    fall back to its ``target`` URL.
    """
    repo = str(t.get("repo") or "").strip()
    number = int(t.get("pr_number") or 0)
    if repo and number:
        return (repo.lower(), number)
    m = _REF_URL.search(str(t.get("target") or ""))
    if m:
        return (m.group("repo").lower(), int(m.group("num")))
    return None


def resolve_ref(
    text: str,
    *,
    default_repo: Optional[str] = None,
    tracked: Iterable[tuple[str, int]] = (),
) -> tuple[str, int]:
    """``owner/repo#N``, a PR URL, or a bare ``N``/``#N`` -> (repo, number).

    A bare number takes its repo from *default_repo*, else from the tracked PRs
    when exactly one repo has that number, else from the current git checkout.
    """
    raw = str(text or "").strip()
    m = _REF_URL.search(raw) or _REF_SHORT.match(raw)
    if m:
        return m.group("repo"), int(m.group("num"))
    m = _REF_NUM.match(raw)
    if not m:
        raise RefError(f"{raw!r} is not a PR reference (use owner/repo#N, a PR URL, or N with -R)")
    number = int(m.group("num"))
    if default_repo:
        return default_repo, number
    repos = sorted({r for r, n in tracked if n == number})
    if len(repos) == 1:
        return repos[0], number
    if len(repos) > 1:
        raise RefError(f"#{number} is tracked in more than one repo ({', '.join(repos)}); pass owner/repo#{number}")
    repo = repo_from_git()
    if repo:
        return repo, number
    raise RefError(f"#{number}: repo unknown; pass owner/repo#{number} or -R owner/repo")


# ---------------------------------------------------------------------------
# Local state (trackers, repo configs)
# ---------------------------------------------------------------------------

def load_trackers(path: Path = TRACKERS_PATH) -> list[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    return [t for t in data if isinstance(t, dict)] if isinstance(data, list) else []


def load_repo_configs(path: Path = REPO_CONFIGS_PATH) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def load_backport_groups(path: Path = BACKPORTS_PATH) -> list[dict[str, Any]]:
    """Backport groups as `ghelper watch` stored them (no network)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    groups = data.get("groups") if isinstance(data, dict) else None
    return [
        g for g in (groups.values() if isinstance(groups, dict) else ())
        if isinstance(g, dict) and isinstance(g.get("targets"), dict) and g.get("source_number")
    ]


def select_backport_groups(
    groups: Iterable[dict[str, Any]],
    refs: Optional[Iterable[tuple[str, int]]] = None,
    *,
    failing_only: bool = False,
) -> list[dict[str, Any]]:
    """Groups still open. *refs* (repo, number) keeps those whose source PR, or one of
    whose backport PRs, is named; *failing_only* keeps those with a missing target."""
    wanted = {(r.lower(), int(n)) for r, n in refs} if refs is not None else None
    out = []
    for g in groups:
        if g.get("complete"):
            continue
        repo = str(g.get("repo") or "").lower()
        if wanted is not None:
            numbers = {int(g["source_number"])} | {int(t.get("pr_number") or 0) for t in g["targets"].values()}
            if not any((repo, n) in wanted for n in numbers):
                continue
        if failing_only and not any(t.get("status") == "missing" for t in g["targets"].values()):
            continue
        out.append(g)
    return out


def format_backports(groups: Iterable[dict[str, Any]], now: Optional[float] = None) -> str:
    """One line per open group that has targets to act on or wait for.

    ``missing`` lines come first: the bot never created that PR (or was too slow), and
    someone has to. ``waiting`` ones are inside their grace period.
    """
    now = time.time() if now is None else now
    missing_lines: list[str] = []
    waiting_lines: list[str] = []
    n_missing = n_waiting = 0
    for g in groups:
        targets = g["targets"]
        miss = {b: t for b, t in targets.items() if t.get("status") == "missing"}
        wait = [b for b, t in targets.items() if t.get("status") == "waiting"]
        head = f'{g["repo"]}#{g["source_number"]} "{_title(str(g.get("title") or ""))}"'
        if miss:
            n_missing += len(miss)
            merged = float(g.get("merged_at") or 0)
            parts = []
            for b, t in miss.items():
                why = str(t.get("reason") or "").strip() or (
                    f"no PR {_age(now - merged)} after merge" if merged else "no PR found")
                parts.append(f"{b} ({why})")
            line = f"missing {head} → {', '.join(parts)}"
            if wait:
                line += f"; waiting: {', '.join(wait)}"
            missing_lines.append(line)
            n_waiting += len(wait)
        elif wait:
            n_waiting += len(wait)
            waiting_lines.append(f"waiting {head} → {', '.join(wait)}")
    if not missing_lines and not waiting_lines:
        return ""
    summary = ", ".join(
        p for p in (f"{n_missing} not created" if n_missing else "", f"{n_waiting} waiting" if n_waiting else "") if p
    )
    return "\n".join([f"backports: {summary}", *missing_lines, *waiting_lines])


def _ignored_names(t: dict[str, Any], repo_configs: dict[str, Any]) -> set[str]:
    cfg = {str(k).lower(): v for k, v in repo_configs.items()}.get(str(t.get("repo") or "").lower(), {})
    key = "backport_ignore_jobs" if t.get("is_backport") else "ignore_jobs"
    names = list(cfg.get(key) or []) + list(t.get("ignore_jobs") or [])
    return {str(n).strip().lower() for n in names if str(n).strip()}


def status_from_tracker(
    t: dict[str, Any], repo_configs: Optional[dict[str, Any]] = None, now: Optional[float] = None
) -> PRStatus:
    key = tracker_key(t) or ("?", 0)
    detail = str(t.get("last_detail") or "CI unavailable")
    status = PRStatus(
        repo=str(t.get("repo") or key[0]),
        number=key[1],
        title=str(t.get("pr_title") or "").strip(),
        detail=detail,
        backport_target=str(t.get("backport_target") or ""),
        paused=not t.get("active", True),
        conflicts=bool(t.get("has_conflicts", False)),
        source="tracker",
        error=str(t.get("last_error") or ""),
    )
    updated = t.get("last_updated")
    if isinstance(updated, (int, float)) and updated > 0:
        status.age_s = max(0.0, (now or time.time()) - float(updated))
    if status.word == "failed":
        ignored = _ignored_names(t, repo_configs or {})
        for j in t.get("jobs") or []:
            if str(j.get("conclusion") or "").lower() not in _RETRY_CONCLUSIONS:
                continue
            names = [str(n) for n in (j.get("failed_jobs") or []) if str(n).strip()]
            run_name = str(j.get("name") or "workflow")
            if run_name.strip().lower() in ignored or (
                names and all(n.strip().lower() in ignored for n in names)
            ):
                continue
            status.failing.append(
                RunInfo(int(j.get("id") or 0), run_name, str(j.get("conclusion") or ""), names)
            )
    return status


# ---------------------------------------------------------------------------
# Live lookup
# ---------------------------------------------------------------------------

def _latest_per_workflow(runs: list[Any]) -> list[Any]:
    """Newest run of each (workflow, event): an older cancelled/failed attempt of the
    same workflow at the same SHA must not outvote its successor."""
    best: dict[Any, Any] = {}
    for run in runs:
        key = (getattr(run, "workflow_id", None) or getattr(run, "name", ""), getattr(run, "event", ""))
        cur = best.get(key)
        if cur is None or int(getattr(run, "run_number", 0) or 0) >= int(getattr(cur, "run_number", 0) or 0):
            best[key] = run
    return list(best.values())


def fetch_live(
    g: Github, repo: str, number: int, ignore: Optional[set[str]] = None
) -> PRStatus:
    """Current CI state of one PR, straight from GitHub."""
    status = PRStatus(repo=repo, number=number, source="live")
    try:
        r = _get_repo_lazy(g, repo)
        pr = r.get_pull(number)
        status.repo = str(getattr(getattr(pr.base, "repo", None), "full_name", "") or repo)
        status.title = str(pr.title or "").strip()
        base = str(getattr(pr.base, "ref", "") or "")
        if base.lower() not in ("master", "main", ""):
            status.backport_target = base
        runs = _latest_per_workflow(list(r.get_workflow_runs(head_sha=pr.head.sha)))
        status.detail = _pick_pr_status(r, pr, ignore, runs=runs)
        status.conflicts = bool(_pr_has_conflicts(pr))
        if status.word == "failed":
            ignored = {s.lower() for s in (ignore or set())}
            failing = [
                run for run in runs
                if run.status == "completed"
                and (run.conclusion or "").lower() in _RETRY_CONCLUSIONS
                and str(run.name or "").strip().lower() not in ignored
            ]
            failing.sort(key=lambda run: (run.conclusion or "").lower() == "cancelled")
            for run in failing[:4]:
                names = [str(j.name) for j in _collect_failed_jobs(run)]
                if names and all(n.strip().lower() in ignored for n in names):
                    continue
                status.failing.append(RunInfo(int(run.id), str(run.name or ""), str(run.conclusion or ""), names))
                status._run_objs[int(run.id)] = run
    except Exception as exc:
        status.error = _brief_error(exc)
    return status


def _brief_error(exc: Exception) -> str:
    data = getattr(exc, "data", None)
    msg = data.get("message") if isinstance(data, dict) else None
    code = getattr(exc, "status", None)
    return (f"GitHub {code}: {msg}" if code and msg else str(getattr(exc, "message", "") or exc)).splitlines()[0]


@dataclass
class Collected:
    statuses: list[PRStatus]
    notes: list[str] = field(default_factory=list)


def collect_statuses(
    refs: list[str],
    trackers: list[dict[str, Any]],
    *,
    g: Optional[Github] = None,
    default_repo: Optional[str] = None,
    live: bool = False,
    repo_configs: Optional[dict[str, Any]] = None,
    cache: Optional[dict[str, Any]] = None,
) -> Collected:
    """Status for *refs* (or every tracked PR when empty).

    Tracked PRs are read from the tracker data (no network) unless *live*.  A PR
    that is not tracked is looked up live; without a token, from the local cache.
    """
    configs = repo_configs or {}
    tracked = {k: t for t in trackers if (k := tracker_key(t)) is not None}
    out = Collected([])
    todo: list[tuple[str, int, Optional[dict[str, Any]]]] = []

    if not refs:
        todo = [(k[0], k[1], t) for k, t in tracked.items()]
        if not todo:
            out.notes.append("No PRs tracked. Pass owner/repo#N, or add some with `ghelper watch <PR url>`.")
    for text in refs:
        try:
            repo, number = resolve_ref(text, default_repo=default_repo, tracked=tracked.keys())
        except RefError as exc:
            out.notes.append(str(exc))
            continue
        todo.append((repo, number, tracked.get((repo.lower(), number))))

    def one(item: tuple[str, int, Optional[dict[str, Any]]]) -> PRStatus:
        repo, number, tracker = item
        if tracker is not None and not live:
            return status_from_tracker(tracker, configs)
        if g is not None:
            ignored = _ignored_names(tracker or {"repo": repo}, configs)
            return fetch_live(g, repo, number, ignored)
        if tracker is not None:
            return status_from_tracker(tracker, configs)
        entry = ((cache if cache is not None else _load_pr_status_cache()).get("prs") or {}).get(f"{repo}#{number}")
        if isinstance(entry, dict) and entry.get("detail"):
            age = time.time() - float(entry.get("ts") or 0)
            return PRStatus(repo, number, str(entry.get("title") or ""), str(entry["detail"]),
                            backport_target=str(entry.get("backport_target") or ""),
                            age_s=age, source="cache")
        return PRStatus(repo, number, error="not tracked and no GitHub token to look it up")

    if len(todo) > 1 and g is not None:
        with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
            out.statuses = list(pool.map(one, todo))
    else:
        out.statuses = [one(item) for item in todo]
    return out


# ---------------------------------------------------------------------------
# Log excerpts
# ---------------------------------------------------------------------------

_MAX_LINE_CHARS = 240
_TAIL_WINDOW = 40  # lines of step output kept before the ##[error] that ends it
_STRONG = re.compile(
    r"(?:Failure|Error) →"  # busted
    r"|^\s*(?:FAIL|FAILED|ERROR)\b|^\s*--- FAIL|^not ok\b"
    r"|\bpanic:|Traceback \(most recent call last\)|\bAssertionError\b|^E {2,}"
    r"|: error:|\bundefined reference\b|\bSegmentation fault\b",
    re.MULTILINE,
)


def _clip(line: str) -> str:
    line = line.rstrip()
    if len(line) <= _MAX_LINE_CHARS:
        return line
    return f"{line[:_MAX_LINE_CHARS]}… (+{len(line) - _MAX_LINE_CHARS} chars)"


def _merge(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for s, e in sorted(ranges):
        if merged and s <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def _grep_ranges(text: str, lines: list[str], spec: _GrepSpec) -> list[tuple[int, int]]:
    starts = [0]
    for line in lines[:-1]:
        starts.append(starts[-1] + len(line) + 1)
    n = len(lines)
    ranges = []
    for m in spec.pattern.finditer(text):  # type: ignore[union-attr]
        first = bisect.bisect_right(starts, m.start()) - 1
        last = bisect.bisect_right(starts, max(m.start(), m.end() - 1)) - 1
        ranges.append((max(0, first - spec.before), min(n - 1, last + spec.after)))
    return _merge(ranges)


def _step_output_start(lines: list[str], anchor: int) -> int:
    """First line of the step output that ends at *anchor*: just after that step's
    ``##[group]Run ...`` header block, or 0 when the log has no such header."""
    for i in range(anchor - 1, -1, -1):
        if lines[i].startswith("##[group]Run "):
            return next((j + 1 for j in range(i + 1, anchor) if lines[j].startswith("##[endgroup]")), i + 1)
    return 0


def _auto_ranges(lines: list[str]) -> list[tuple[int, int]]:
    """Where a log explains its failure when no grep is configured.

    Recognisable failure blocks (test-runner FAIL/Error lines, tracebacks, panics,
    compiler errors) win.  Otherwise take the tail of the step GitHub marked with
    ``##[error]``, preferring the "Process completed with exit code" one: a
    ``continue-on-error`` step earlier in the job can carry an unrelated error.
    """
    n = len(lines)
    ranges = [(max(0, i - 1), min(n - 1, i + 6)) for i, line in enumerate(lines) if _STRONG.search(line)]
    exit_error = next((i for i, line in enumerate(lines) if "##[error]Process completed with exit code" in line), None)
    if ranges:
        if exit_error is not None:
            ranges.append((exit_error, exit_error))
        return _merge(ranges)
    anchor = exit_error
    if anchor is None:
        anchor = next((i for i, line in enumerate(lines) if "##[error]" in line), None)
    if anchor is None:
        return [(max(0, n - _TAIL_WINDOW), n - 1)] if n else []
    return [(max(_step_output_start(lines, anchor), anchor - _TAIL_WINDOW), anchor)]


def build_excerpt(text: str, spec: Optional[_GrepSpec] = None, max_lines: int = DEFAULT_MAX_LINES) -> Excerpt:
    """Reduce a cleaned job log to the lines that explain the failure.

    *spec* with a pattern is the user's own grep (repo ``log_filter`` or
    ``--grep``); without one the failing step's tail and failure blocks are used.
    Lines render as ``<line number>: <text>``, numbered against the full log.
    Blank lines are dropped, consecutive repeats fold into ``(xN)``, and the
    result is capped at *max_lines* keeping the start (the first failure) and
    the end (the summary).
    """
    lines = text.split("\n")  # not splitlines(): _grep_ranges maps offsets by "\n" only
    if lines and lines[-1] == "":
        lines.pop()
    if not lines:
        return Excerpt([], 0, 0)
    if spec is not None and spec.pattern is not None:
        ranges = _grep_ranges(text, lines, spec)
    else:
        ranges = _auto_ranges(lines)

    items: list[tuple[int, str]] = []  # (0-based line index, text); index -1 is a gap marker
    for n_range, (s, e) in enumerate(ranges):
        if n_range:
            items.append((-1, "…"))
        for i in range(s, e + 1):
            body = _clip(lines[i])
            if body.strip():
                items.append((i, body))

    rendered: list[str] = []
    k = 0
    while k < len(items):
        i, body = items[k]
        if i == -1:
            rendered.append(body)
            k += 1
            continue
        count = 1
        while k + count < len(items) and items[k + count][0] != -1 and items[k + count][1] == body:
            count += 1
        rendered.append(f"{i + 1}: {body}" + (f"  (x{count})" if count > 1 else ""))
        k += count

    omitted = 0
    if 0 < max_lines < len(rendered):
        tail = min(12, max_lines // 3)
        head = max_lines - tail - 1
        omitted = len(rendered) - head - tail
        rendered = rendered[:head] + [f"… ({omitted} lines omitted; see log file)"] + rendered[len(rendered) - tail:]
    return Excerpt(rendered, omitted, len(lines))


def _log_dir(out_dir: Optional[str]) -> Path:
    return Path(out_dir or os.environ.get("GHELPER_LOG_DIR") or DEFAULT_LOG_DIR).expanduser()


def _prune(directory: Path) -> None:
    cutoff = time.time() - _LOG_KEEP_S
    try:
        for p in directory.glob("*.log"):
            if p.stat().st_mtime < cutoff:
                p.unlink(missing_ok=True)
    except OSError:
        pass


def load_job_log(job: Any, repo: str, token: str, out_dir: Optional[str] = None) -> tuple[str, Path]:
    """Cleaned text of a job's log, from disk when already fetched.

    A job id never changes once it has finished (a rerun creates new job ids), so
    the file is valid for good.  The default directory is pruned; one given by
    the caller is left alone.
    """
    directory = _log_dir(out_dir)
    path = directory / f"{repo.replace('/', '__')}__job-{job.id}.log"
    if path.exists():
        return path.read_text(encoding="utf-8", errors="replace"), path
    blob = _download_binary(_job_logs_url(job), token)
    text = "\n".join(t for _, t in _decode_log_archive(blob))
    directory.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    if out_dir is None:
        _prune(directory)
    return text, path


def fetch_failure(
    g: Github,
    token: str,
    status: PRStatus,
    *,
    run_id: Optional[int] = None,
    job: Optional[str] = None,
    grep: Optional[str] = None,
    max_lines: int = DEFAULT_MAX_LINES,
    out_dir: Optional[str] = None,
) -> Failure:
    """Excerpt of the first failing job of *status*'s failing run (or of *run_id*)."""
    fail = Failure(status=status)
    run_info = next((r for r in status.failing if run_id in (None, r.id)), None)
    if run_info is None and run_id:
        run_info = RunInfo(int(run_id), "", "")
    if run_info is None or not run_info.id:
        fail.note = "no failing run recorded (try --live)"
        return fail
    fail.run = run_info
    try:
        run = status._run_objs.get(run_info.id) or _get_repo_lazy(g, status.repo).get_workflow_run(run_info.id)
        if not run_info.name:
            run_info.name = str(getattr(run, "name", "") or "")
        failed = _collect_failed_jobs(run)
        if not failed:
            fail.note = "run has no failed jobs (still running?)"
            return fail
        lf = _parse_log_filter(_get_repo_log_filter(status.repo))
        pairs = _select_failed_jobs(failed, lf)
        if grep:
            spec = _parse_grep_spec(grep)
            pairs = [(j, spec) for j, _ in pairs]
        if job:
            rx = re.compile(job, re.IGNORECASE)
            pairs = [(j, s) for j, s in pairs if rx.search(str(j.name))]
            if not pairs:
                fail.note = f"no failed job matches {job!r}: " + ", ".join(str(j.name) for j in failed[:8])
                return fail
    except Exception as exc:
        fail.note = _brief_error(exc)
        return fail

    chosen = None
    for j, spec in pairs[:_MAX_JOB_DOWNLOADS]:
        try:
            text, path = load_job_log(j, status.repo, token, out_dir)
        except Exception as exc:
            fail.note = fail.note or f"cannot fetch log of {j.name}: {_brief_error(exc)}"
            continue
        excerpt = build_excerpt(text, spec, max_lines)
        if chosen is None:
            chosen = (j, path, excerpt)
        if excerpt.lines:
            chosen = (j, path, excerpt)
            break
    if chosen is None:
        return fail
    j, path, excerpt = chosen
    fail.job = str(j.name)
    fail.conclusion = str(j.conclusion or "")
    fail.steps = [str(s.name) for s in (j.steps or []) if (s.conclusion or "").lower() in _RETRY_CONCLUSIONS]
    fail.log_path = str(path)
    fail.excerpt = excerpt
    if not excerpt.lines:
        fail.note = "no lines matched the log filter"
    fail.other_jobs = [str(x.name) for x in failed if x.id != j.id]
    return fail


def collect_failures(
    refs: list[str],
    trackers: list[dict[str, Any]],
    *,
    g: Optional[Github],
    token: str = "",
    default_repo: Optional[str] = None,
    live: bool = False,
    repo_configs: Optional[dict[str, Any]] = None,
    run_id: Optional[int] = None,
    job: Optional[str] = None,
    grep: Optional[str] = None,
    max_lines: int = DEFAULT_MAX_LINES,
    out_dir: Optional[str] = None,
) -> tuple[list[Failure], list[str]]:
    """Failure excerpts for *refs*, or for every tracked PR that is failing."""
    got = collect_statuses(
        refs, trackers, g=g, default_repo=default_repo, live=live, repo_configs=repo_configs
    )
    wanted = got.statuses if refs else [s for s in got.statuses if s.word == "failed"]
    if not refs and not wanted and not got.notes:
        got.notes.append(f"No tracked PR is failing ({len(got.statuses)} tracked).")

    def one(status: PRStatus) -> Failure:
        if status.word != "failed":
            return Failure(status=status)
        if g is None:
            return Failure(status=status, note="needs a GitHub token to fetch logs")
        return fetch_failure(
            g, token, status, run_id=run_id, job=job, grep=grep, max_lines=max_lines, out_dir=out_dir
        )

    if len(wanted) > 1:
        with ThreadPoolExecutor(max_workers=min(_WORKERS, 3)) as pool:
            failures = list(pool.map(one, wanted))
    else:
        failures = [one(s) for s in wanted]
    return failures, got.notes


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def _age(seconds: float) -> str:
    if seconds < 90:
        return f"{int(seconds)}s"
    if seconds < 5400:
        return f"{int(seconds // 60)}m"
    if seconds < 172800:
        return f"{int(seconds // 3600)}h"
    return f"{int(seconds // 86400)}d"


def _title(title: str, width: int = 70) -> str:
    title = " ".join(title.split())
    return title if len(title) <= width else title[: width - 1] + "…"


def _job_summary(names: list[str], limit: int = 5) -> str:
    """'a, b, +3 more'.  Matrix jobs often share a stem, so name a few and count the rest."""
    unique = list(dict.fromkeys(names))
    if len(unique) <= limit:
        return ", ".join(unique)
    return ", ".join(unique[:limit]) + f", +{len(unique) - limit} more"


def status_line(s: PRStatus) -> str:
    line = f"{s.word:<7} {s.ref}"
    if s.title:
        line += f' "{_title(s.title)}"'
    if s.backport_target:
        line += f" [→{s.backport_target}]"
    if s.paused:
        line += " [paused]"
    if s.conflicts:
        line += " [merge conflicts]"
    if s.word == "failed" and s.failing:
        names = [n for r in s.failing for n in (r.jobs or [r.name])]
        line += f" ← {_job_summary(names)} (run {s.failing[0].id})"
        if any(r.conclusion.lower() == "cancelled" for r in s.failing) and len(s.failing) == 1:
            line += " [cancelled]"
    if s.error:
        line += f" [error: {s.error}]"
    return line


def _stale_note(statuses: list[PRStatus]) -> str:
    ages = [s.age_s for s in statuses if s.source != "live" and s.age_s is not None]
    if ages and max(ages) > _STALE_AFTER_S:
        return f"note: oldest data is {_age(max(ages))} old (no running `ghelper watch`?); add live to refresh"
    return ""


def format_status(statuses: list[PRStatus], *, failing_only: bool = False, expand_all: bool = False) -> str:
    if not statuses:
        return "no PRs"
    counts = {w: sum(1 for s in statuses if s.word == w) for w in _ORDER}
    summary = ", ".join(f"{counts[w]} {w}" for w in _ORDER if counts[w])
    conflicting = sum(1 for s in statuses if s.conflicts)
    if conflicting:
        summary += f"; {conflicting} with merge conflicts"
    lines = [f"{len(statuses)} PRs: {summary}"] if len(statuses) > 1 else []
    for word in _ORDER:
        group = [s for s in statuses if s.word == word]
        if not group or (failing_only and word != "failed"):
            continue
        if word in _EXPANDED or expand_all or len(group) == 1:
            lines.extend(status_line(s) for s in group)
            continue
        # A conflict is something to act on, so it never folds into the one-liner.
        lines.extend(status_line(s) for s in group if s.conflicts)
        group = [s for s in group if not s.conflicts]
        if not group:
            continue
        by_repo: dict[str, list[str]] = {}
        for s in group:
            by_repo.setdefault(s.repo, []).append(f"#{s.number}")
        lines.append(f"{word} ({len(group)}): " + "; ".join(f"{r} {' '.join(n)}" for r, n in by_repo.items()))
    note = _stale_note(statuses)
    if note:
        lines.append(note)
    return "\n".join(lines)


def format_failures(failures: list[Failure], notes: Iterable[str] = ()) -> str:
    blocks: list[str] = []
    for f in failures:
        block = [status_line(f.status)]
        if f.status.word != "failed":
            blocks.append("\n".join(block))
            continue
        if f.job:
            head = f"job: {f.job} ({f.conclusion})"
            if f.steps:
                head += f" · step: {', '.join(f.steps[:3])}"
            block.append(head)
        if f.other_jobs:
            block.append(f"also failed: {_job_summary(f.other_jobs)}")
        if f.excerpt is not None:
            if f.log_path:
                block.append(f"log: {f.log_path} ({f.excerpt.total_lines} lines)")
            block.extend(f.excerpt.lines or ["(empty)"])
        if f.note:
            block.append(f"note: {f.note}")
        blocks.append("\n".join(block))
    out = "\n\n".join(blocks)
    tail = "\n".join(notes)
    return f"{out}\n\n{tail}".strip() if tail and out else (out or tail)
