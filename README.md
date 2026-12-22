# ghelper

A self-hosted, third-party dashboard for your GitHub pull requests and CI. ghelper
tracks the PRs you care about and shows their check status, reviews, and
failed-job logs in one place — as a terminal TUI or a web UI — so you don't have
to bounce between GitHub tabs to see where everything stands.

Think of it as a focused status board for *the PRs you're shepherding right now*:
paste in PR or run URLs (or pull in everything assigned to you), watch their CI
live, drill into the first failing job's log without leaving the page, and group
backport PRs together. Because it runs as a server, the board stays current even
when your laptop is off — and it can optionally re-run failed CI for you while
you're away, so a flaky job doesn't block a PR overnight.

Pairs naturally with the **Backport Tracker** userscript: pipe its copy-summary output directly into `ghelper watch` to populate the dashboard.

## Requirements

- Python 3.9+
- A GitHub personal access token (see [Authentication](#authentication))

## Installation

```bash
pip install -e .
```

This installs the `ghelper` command.

## Authentication

You need a GitHub token with permission to read and trigger workflow reruns.

The default sign-in flow uses GitHub's device authorization flow:

```
ghelper auth
```

prints a browser URL and short code, then polls GitHub until you approve the
device login.

If you prefer to keep using a PAT, pass `--pat` to fall back to the previous
token-based flow.

### Device flow

1. Run `ghelper auth`.
2. Open the URL printed by the command if your browser does not open automatically.
3. Enter the short code shown in the terminal.
4. Approve the login in GitHub.

Device-flow tokens use the `repo` scope and work for repos you can access,
including org-owned repos.

**`auth` options:**

| Flag | Description |
|---|---|
| `--device` / `--pat` | Device flow (default) or PAT consent-page mode |
| `--classic` | Use the classic-PAT consent page (PAT mode only) |
| `--org ORG_OR_USER` | Pre-select an org/user on the fine-grained PAT page (PAT mode only) |
| `--no-browser` | Don't auto-open the browser; just print the URL |

On success the token is validated against the GitHub API and saved to
`~/.ghelper.json` (chmod 600), so later `watch` / `ls` / `logs` invocations pick
it up without `--token` or `GITHUB_TOKEN`.

### PAT mode

Use `ghelper auth --pat` if you want to keep using a PAT.

Fine-grained PATs:

1. Follow the link printed by `ghelper auth --pat`.
2. Select the target repository.
3. Under **Repository permissions → Actions**, choose **Read and write**.
4. No other permissions are needed.

Classic PATs:

1. Follow the classic link printed by `ghelper auth --pat --classic`.
2. The `repo` scope will be pre-selected — that is sufficient.

> The `repo` scope grants write access to all repository resources, not just
> Actions. Use a fine-grained PAT if you want tighter access control.

### Providing the token

```bash
export GITHUB_TOKEN=ghp_your_token_here
```

For device flow, the GitHub OAuth client ID is built in. You only need to set
the client secret for the `/auth?code=...` OAuth exchange path:

```bash
export GHELPER_GITHUB_CLIENT_SECRET=your_client_secret_here
```

You can still override the embedded client ID by setting
`GHELPER_GITHUB_CLIENT_ID` if needed.

---

## Command overview

| Command | What it does |
|---|---|
| `ghelper auth` | Start device flow by default; `--pat` keeps PAT mode |
| `ghelper watch [TARGETS]...` | The dashboard: live PR/CI status as a TUI and/or web UI, with optional auto-rerun |
| `ghelper ls` | List assigned PRs as Backport-Tracker-compatible markdown |
| `ghelper logs [TARGETS]...` | Print failed-job logs (`--grep` to filter) |
| `ghelper status [PR]...` | CI status in a few lines — for agents and scripts (see [below](#ghelper-status-and-ghelper-failures)) |
| `ghelper failures [PR]...` | Why CI fails: the failed job's log cut to the lines that explain it |
| `ghelper config show \| set \| clear` | Manage per-repo defaults at `~/.ghelper.json` |
| `ghelper config edit-log-filter` | Edit the per-repo failed-CI log-extraction filter in `$EDITOR` |
| `ghelper config export \| import` | Back up / restore a repo's full config (requirements + log filter) |
| `ghelper mcp` | Run an MCP server (stdio) exposing tracked PRs/CI status as AI-facing tools |

`watch` is the dashboard itself. The TUI is just one front-end onto an embedded server — the same tracker model is exposed over HTTP/JSON-RPC and the web UI when `--serve` is set, and you can run it purely as a headless server with `--serve --no-tui`. Auto-rerun is a per-tracker option layered on top of the live view, not the point of the tool.

---

## `ghelper watch`

Opens the dashboard over a set of tracked targets. Each target becomes a row
showing its live CI checks, review/label state, and (on demand) the first
failing job's log; runs against the same repo are grouped, and backport sets are
collapsed together. Add `--serve` for the web UI, or `--serve --no-tui` to run it
as a pure background server.

```
ghelper watch [OPTIONS] [TARGETS]...
```

TARGETS can be any mix of:

| Format | Example |
|---|---|
| Actions run URL | `https://github.com/owner/repo/actions/runs/12345` |
| PR URL | `https://github.com/owner/repo/pull/456` |
| Bare run ID | `12345` (requires `-R owner/repo`) |
| Session ref | `#last`, `#3` — resume a previous invocation |

You can also pipe markdown summaries (e.g. from `ghelper ls` or Backport Tracker) on stdin. Targets can be added live from the TUI with `a`, or via the web UI / JSON-RPC when `--serve` is set.

**Options:**

| Flag | Default | Description |
|---|---|---|
| `-t, --token` | `$GITHUB_TOKEN` | GitHub PAT (required) |
| `-R, --repo OWNER/REPO` | — | Required for bare run IDs |
| `--rerun` / `--no-rerun` | `--no-rerun` | Auto-rerun failed CI for tracked PRs (off by default — dashboard only) |
| `-n, --retries N` | `3` | Maximum rerun attempts per run (only applies with `--rerun`) |
| `-i, --interval SECS` | `30` | Server-side polling interval |
| `--ignore JOB` | — | CI job substring to ignore; repeatable |
| `-a, --assigned` | off | Watch PRs assigned to the current user |
| `--filter REGEX` | — | Regex filter (with `--assigned`) |
| `--include-closed` | off | Include closed PRs (with `--assigned`) |
| `--include-drafts` | off | Include draft PRs (with `--assigned`) |
| `--serve` | off | Expose HTTP/JSON-RPC + web UI |
| `--host HOST` | `127.0.0.1` | HTTP bind host (with `--serve`) |
| `--port PORT` | `53210` | HTTP bind port (with `--serve`) |
| `--no-tui` | off | Skip the Rich dashboard (useful with `--serve`) |
| `--quiet` | off | Suppress streaming event lines (non-TTY mode) |

The embedded server also exposes `GET /auth`. Pass `?code=...` to exchange an
OAuth code for a token, or `?token=...` to set a PAT directly. The OAuth code
exchange requires `GHELPER_GITHUB_CLIENT_ID` and
`GHELPER_GITHUB_CLIENT_SECRET`.

### TUI shortcuts (in `watch`)

| Key | Action |
|---|---|
| `Tab` | Cycle panes (targets → runs → jobs → logs) |
| `j`/`k` or `↑`/`↓` | Move selection / scroll |
| `←`/`→` or `PgUp`/`PgDn` | Page step within the current pane |
| `g`/`G` or `Home`/`End` | Jump to top / bottom |
| `Space` | Expand / collapse the selected aggregate group |
| `a` | Add a tracker via modal prompt |
| `d` | Remove the selected tracker |
| `r` | Force-refresh the selected tracker (all if not on targets) |
| `l` | Toggle the logs pane |
| `o`, `Enter` | Open the selected item in your browser |
| `Ctrl-C` | Exit |

### Headless / server mode

```bash
ghelper watch --serve --no-tui
```

starts the JSON-RPC server (`/rpc`) and web UI on `127.0.0.1:53210` (override with `--host`/`--port`). Trackers added via the web UI or RPC are persisted to `~/.ghelper-trackers.json` and reload across restarts.

---

## `ghelper ls`

Export PRs assigned to the authenticated user, in the same markdown format Backport Tracker emits. Useful as input to `watch`.

```
ghelper ls
```

**Options:**

| Flag | Default | Description |
|---|---|---|
| `-t, --token` | `$GITHUB_TOKEN` | GitHub PAT |
| `-R, --repo OWNER/REPO` | — | Optional repo scope |
| `--include-closed` | off | Include closed PRs |
| `--include-drafts` | off | Include draft PRs |
| `--filter REGEX` | — | Regex filter against branch/title/url/repo |

---

## `ghelper logs`

Print failed workflow jobs and their logs. By default the per-repo
[log filter](#per-repo-log-filter) chooses which failed job to show and how to
grep it; `--grep` overrides that filter for this run, keeping only matching lines
plus adjacent context, with matched text highlighted.

```
ghelper logs --grep 'AssertionError|Traceback' --context 3 \
  https://github.com/owner/repo/actions/runs/12345
```

**Options:**

| Flag | Default | Description |
|---|---|---|
| `-t, --token` | `$GITHUB_TOKEN` | GitHub PAT |
| `-R, --repo OWNER/REPO` | — | Required for bare run IDs |
| `--grep REGEX` | — | Override the saved log filter: print only matching lines (supports trailing `+N`/`-N` context) |
| `--context N` | `2` | Symmetric lines around each `--grep` match (when `--grep` has no `+N`/`-N` tokens) |
| `--all-jobs` | off | Show every failed job, bypassing the log filter's job-name selection |

You can pipe summary text containing GitHub URLs instead of listing TARGETS.

---

## `ghelper status` and `ghelper failures`

Compact, non-interactive views of CI, built for AI agents that run shell commands
(and for scripts). They print results only — no progress output — and cost no
tokens until used, unlike an MCP server whose tool schemas sit in every
conversation. The [MCP tools](#mcp-server) return the same text.

A `PR` is `owner/repo#N`, a PR URL, or a bare number. A bare number takes its
repo from `-R`, else from the tracked PRs, else from the current git checkout's
`upstream`/`origin` remote.

```
$ ghelper status
35 PRs: 1 failed, 8 pending, 22 unknown, 4 passed
failed  Kong/kong-ee#26730 "wake RPC writer after queue push" ← PDK tests / PDK tests, Busted tests / Runner 5 (run 49481965552)
pending Kong/kong-ee#26725 "drop old indexes in full sync update" [→next/3.10.x.x]
...
unknown (22): Kong/kong-ee #20877 #21377 #22204 ...
passed (4): Kong/kong-ee #22461 #26676 #26599 #26600

$ ghelper failures 26730 --out .tmp/pr-26730
failed  Kong/kong-ee#26730 "wake RPC writer after queue push" ← PDK tests / PDK tests, Busted tests / Runner 5 (run 49481965552)
job: Busted tests / Runner 5 (failure) · step: Run Tests
also failed: PDK tests / PDK tests
log: .tmp/pr-26730/Kong__kong-ee__job-152338406499.log (16218 lines)
6186:         FAIL spec-ee/03-plugins/56-datakit/13-consumer-property_spec.lua:147: ...
6187: spec-ee/03-plugins/56-datakit/13-consumer-property_spec.lua:158: Expected objects to be equal.
...
```

**`status` options**

| Flag | Description |
|---|---|
| `--failing` | Only failing PRs |
| `--all` | One line per PR (default folds passed / unknown / merged into counts) |
| `--live` | Ask GitHub now. Without it, tracked PRs come from the tracker data (no network) — flagged when older than 15 minutes. An untracked PR is always looked up live |
| `-R OWNER/REPO` | Repo for bare numbers |
| `--json` | Machine-readable |

**`failures` options** (no PR = every tracked PR that is failing)

| Flag | Default | Description |
|---|---|---|
| `--max-lines N` | `60` | Cap per PR; keeps the first failure and the summary. `0` = no cap |
| `--job REGEX` | — | Only failed jobs whose name matches (default: the first failed job, per the [log filter](#per-repo-log-filter)'s job order) |
| `--grep REGEX` | — | Override the log filter (supports trailing `+N`/`-N` context) |
| `--run ID` | first failing run | Pick another workflow run |
| `--out DIR` | `~/.ghelper-logs` | Where the full cleaned job log is saved. The default directory is pruned after 7 days; a directory you give is never touched |
| `--live`, `-R`, `--json` | | As above |

How the excerpt is chosen: the repo's `log_filter` if it has a grep; otherwise
recognisable failure blocks (test-runner `FAIL`/`Failure →`, tracebacks, panics,
compiler errors), otherwise the tail of the step that ended in
`##[error]Process completed with exit code N`, otherwise the log's tail.
Timestamps and ANSI codes are stripped, blank lines dropped, and repeated lines
fold into `(xN)`. Lines are numbered against the saved full log, so
`sed -n '6180,6240p' <log>` or `rg` on that file goes deeper with no second download.
Job logs are saved once and reused: a finished job's id, and so its log, never changes.

---

## `ghelper config`

Persistent per-repo defaults at `~/.ghelper.json`.

```bash
ghelper config show
ghelper config show -R owner/repo
ghelper config set -R owner/repo --ignore lint --ignore build-docs --required-label release-ready --required-reviews 1
ghelper config clear -R owner/repo
```

Saved fields per repo:

- `ignore_ci`: CI job-name substrings to ignore in rerun decisions
- `required_labels`: label substrings required on PR targets
- `required_reviews`: minimum approvals on PR targets (advisory in `watch`)
- `log_filter`: the failed-CI log-extraction filter (see below)

### Ticket links

The web UI shows a link chip for the ticket a PR points to, and highlights it (with a toast)
once every PR in a backport group is merged, so you know when to update the ticket.

GitHub issues work with no setup: issues GitHub links to the PR, `Fixes #N` / `Closes owner/repo#N`,
issue URLs, and a bare `#N` under an "Issue reference" / "Related issue" heading.
For any other tracker, add rules to `~/.ghelper.json` (top-level `issue_rules`, or
`repos.<owner/repo>.issue_rules` to override per repo):

```json
"issue_rules": [
  {
    "name": "Jira (issue reference section)",
    "pattern": "#+\\s*[Ii]ssue [Rr]eference\\s*\\n+\\s*(?:https://my-org\\.atlassian\\.net/browse/)?([A-Z][A-Z0-9]+-\\d+)",
    "url": "https://my-org.atlassian.net/browse/{1}"
  },
  {
    "name": "Jira (anywhere)",
    "pattern": "(?:browse/|\\b)((?:FEAT|BUG)-\\d+)\\b",
    "url": "https://my-org.atlassian.net/browse/{1}"
  }
]
```

- A rule is a regex (`re.MULTILINE`, run over the PR description with HTML comments removed) and an
  optional `url` / `label` template: `{0}` whole match, `{1}`... capture groups, `{name}` named groups,
  `{repo}` the PR's `owner/name`. Without `url`, the first capture group (or the whole match) must itself be a link.
- Rules are tried in order and **the first rule that matches wins**, so put a section-scoped rule first and a
  looser one after it as the fallback. Order: per-repo rules, global rules, GitHub's linked issues, built-in GitHub rules.
- Only `http(s)` links are produced. Edits to the file apply on the next poll.
- **Per repo:** rules under `repos.<owner/repo>.issue_rules` apply to that repo only. Edit them in the web UI
  (repo **Config…** → **Ticket links**) or through `ghelper config export` / `import`, which carry them as
  `issue_rules` next to the requirements and log filter (a bundle without the key leaves them untouched;
  an empty list removes them). Global `issue_rules` are file-only and are not part of any repo's bundle.

### Backport tracking

A merged PR whose labels ask for backports gets a **backport group** that exists from the
moment of merge, with one target per branch, whether or not any backport PR has been
created. A target is `waiting` (inside the grace period), `created` (a backport PR was
found, and it is tracked like any other PR), `missing` (nothing was created in time) or
`dismissed`. The group is complete once every target is merged or dismissed.

Nothing is specific to one bot or repo. Configure it under `backport` in `~/.ghelper.json`,
globally or per repo (`repos.<owner/repo>.backport`; a per-repo key overrides the global one):

```json
"backport": {
  "label_rules": [{ "pattern": "^backport (.+)$", "branch": "{1}" }],
  "types": ["fix"],
  "grace_minutes": 10,
  "lookback_days": 30,
  "failure_comment": "(?i)(conflict|failed)",
  "find_query": "base:{branch} head:bot/{n}",
  "auto_track": true,
  "auto_discover": false,
  "discover_query": "author:@me"
}
```

| Key | Default | Meaning |
|---|---|---|
| `label_rules` | `^backport (.+)$` → `{1}` | Label regex (case-insensitive) and branch template (`{1}`, `{name}`). Every label is tried against every rule. The first layer (repo, then global) that has a valid rule wins; layers are not merged |
| `types` | any | Only PRs of these conventional-commit types get a group |
| `grace_minutes` | `10` | How long after merge (or after the label was added) to wait before a target is `missing` |
| `lookback_days` | `30` | A PR merged longer ago than this is never given a group, so adopting an old tracker raises no alerts |
| `failure_comment` | — | Regex; a comment on the source PR that matches it and names the branch becomes the reason shown for a `missing` target. A target branch that does not exist is always reported as such |
| `find_query` | — | For bots that never mention the source PR number: a search query (`{n}` source number, `{branch}` target) run only for targets past their grace period, at most every 10 minutes each. Its results are trusted as the backport |
| `auto_track` | `true` | Track a backport PR as soon as it is found |
| `auto_discover` | `false` | Every 10 minutes, search the repo for your recently merged PRs that carry a backport label and track them, so their groups appear on their own. Applies to repos you have `repos.<repo>` config or trackers for |
| `discover_query` | `author:@me` | Extra search terms for that sweep, appended to `repo:<repo> is:pr is:merged merged:>=<lookback date>`. Backport PRs themselves are skipped |

**Where it shows up**

- **Web UI:** each group is a card that exists even with no backport PR yet. Targets with no tracked
  PR are rows of their own (`Not created`, `Waiting for bot`, or the untracked PR with a **Track**
  button); **Dismiss** removes a target you handled by hand and **✕** removes the group. A group with
  a missing target is red, sorts first, and is counted in the **Backports not created** filter chip. A
  sticky toast (and a desktop notification, if enabled) fires once per browser when a target turns up
  missing. The "all merged — update ticket" toast waits until no target is outstanding.
- **`ghelper status` and the MCP `pr_status`:** a `backports:` section after the PRs, e.g.
  `missing Kong/kong#15030 "chore(ci): …" → release/3.9.x (bot: Backport failed for …); waiting: release/3.8.x`.
  Reads `~/.ghelper-backports.json`; `--failing` keeps only groups with a missing target, and `--json`
  includes the groups under `backports`.
- **Event log (TUI):** `backport <group> missing|created|recovered|complete <branch>` lines.

A backport PR is recognised by its base branch equalling the target and its title, body or
head branch pointing at the source PR (`#123`), which covers Mergify, backport-action and most
home-grown bots. State is kept in `~/.ghelper-backports.json`; removing a group (RPC
`backportGroupRemove`) is remembered, so it is not recreated.

### Per-repo log filter

`ghelper logs`, the TUI logs pane, and the web UI all decide *which* failed job
to surface and *how* to grep its log from a per-repo **log filter** — a small DSL
stored under `log_filter` in `~/.ghelper.json`. Edit it in `$EDITOR` (the seeded
template documents the full syntax):

```bash
ghelper config edit-log-filter -R owner/repo
```

The DSL has two keys:

- `grep: <regex> [+N] [-N]` — applied to each failed job's log (empty = whole
  log). Trailing `+N` includes `N` lines after each match, `-N` includes `N`
  before. `^`/`$` are per-line.
- `job: <name-regex> [=> <grep override> [+N] [-N]]` — match failed jobs by name,
  in priority order; the first match is treated as the "first failing CI". `=> …`
  overrides the global grep for that job.

Share or back it up with the dedicated subcommands:

```bash
ghelper config export-log-filter -R owner/repo > filter.conf
ghelper config import-log-filter -R owner/repo filter.conf
```

### Export / import the full config

`config export` / `config import` round-trip a repo's full config — the
requirements (ignore jobs, required reviews/labels, including the backport-specific
variants the server and web UI enforce, stored in `~/.ghelper-repo-configs.json`)
plus the log filter — as a single JSON bundle:

```bash
ghelper config export -R owner/repo > config.json
ghelper config import -R owner/repo config.json
```

---

## MCP server

An [MCP](https://modelcontextprotocol.io) server exposes tracked PRs/CI status
as tools an AI assistant (Claude Code, Claude Desktop, etc.) can call directly,
instead of you copy-pasting CI logs into the chat. There are two ways to run
it:

- **Standalone**, over stdio — `ghelper mcp`. Meant to be launched by the MCP
  client itself (it manages the subprocess's lifecycle). Reads the same
  on-disk cache/tracker files as `watch`/`ls`, so it works whether or not a
  `ghelper watch` process is also running.
- **Embedded in the dashboard**, over HTTP — add `--mcp` to `ghelper watch
  --serve`. Runs in the same process as the web UI on its own port
  (`--mcp-port`, default 53211), sharing that process's live in-memory state
  directly — no extra disk round-trip, and one long-running process serves
  both the dashboard and any AI assistants pointed at it.

Install the extra, then either:

```bash
pip install -e '.[mcp]'
claude mcp add ghelper -- ghelper mcp                 # standalone, stdio
# or, alongside the dashboard:
ghelper watch --serve --no-tui --mcp -a               # http://127.0.0.1:53211/mcp
claude mcp add --transport http ghelper http://127.0.0.1:53211/mcp
```

Three tools, with one-line descriptions — the schemas are the standing cost of
an MCP server, so they are kept small (well under half the size of the previous
five-tool set). Output is the same compact text as `ghelper status` / `ghelper failures`.
Agents that run shell commands can use those instead and skip the MCP server
entirely.

| Tool | Purpose |
|---|---|
| `pr_status(refs?, failing_only?, live?)` | CI status and merge conflicts of PRs, passing ones folded into a line (a PR with conflicts is never folded). No `refs` = every tracked PR. A PR not being tracked is fine: it is looked up live |
| `pr_failures(refs?, max_lines?, job?, live?)` | The first failed job's log cut to the lines that explain it, numbered against a saved full log whose path is given. No `refs` = every tracked failing PR, in one call |
| `my_prs(repo?, include_closed?, include_drafts?)` | PRs assigned to the authenticated user (GitHub search), folded like `pr_status` |

`refs` entries are `owner/repo#N`, a PR URL, or a bare `N` when only one tracked
repo has that number.

> Earlier versions had `list_tracked_prs`, `get_pr_ci_status`,
> `get_failing_job_log`, `list_my_prs` and `refresh_tracker`. `pr_status` replaces
> the first two and (with `live`) the last; `pr_failures` replaces
> `get_failing_job_log`, and also covers every failing PR in one call.

A bundled `triage_ci_failures` prompt walks the assistant through the intended
flow.

The web UI's header shows an **MCP on/off** indicator next to the tracker
summary. Click it any time — if MCP is enabled it shows the live URL and a
ready-to-copy `claude mcp add` command; if it's off, it shows the `--mcp`
restart command instead of leaving you to find this section.

---

## Examples

```bash
# Export assigned PRs in backport-tracker format
ghelper ls

# Pipe to watch (dashboard only)
ghelper ls | ghelper watch

# Watch a single Actions run
ghelper watch https://github.com/owner/repo/actions/runs/12345

# Watch all runs for a PR
ghelper watch https://github.com/owner/repo/pull/456

# Bare run ID — requires -R
ghelper watch -R owner/repo 12345

# Opt into auto-rerun: up to 5 retries, check every minute
ghelper watch --rerun -n 5 -i 60 https://github.com/owner/repo/pull/456

# Ignore two CI jobs
ghelper watch --ignore lint --ignore docs https://github.com/owner/repo/pull/456

# Watch all assigned PRs
ghelper watch -a

# Resume the previous session
ghelper watch #last

# Pipe backport-tracker "Copy summary" output
pbpaste | ghelper watch

# Inspect failed logs
ghelper logs --grep 'AssertionError|Traceback' --context 3 \
  https://github.com/owner/repo/pull/456

# Headless server mode (no TUI, web UI on localhost:53210)
ghelper watch --serve --no-tui
```

### Backport Tracker integration

In the Backport Tracker sidebar panel, click **Copy summary**, then:

```bash
pbpaste | ghelper watch -n 3
```

`ghelper watch` extracts all GitHub URLs from the markdown automatically and reads any `ignore_ci="..."` directive embedded in the comment header.

A pasted summary may also include a leading title line and status rows that have
no PR link yet, e.g.:

```
fix(plugins): oidc compliance of redirect_uri in different grant_types
[MISSING] next/3.10.x.x
[MISSING] next/3.11.x.x
[MERGED] next/3.14.x.x: https://github.com/Kong/kong-ee/pull/18741
[MERGED] ai-master: https://github.com/Kong/kong-ee/pull/18745
```

The title line is captured for display, rows with a PR URL become watch targets,
and `[MISSING]`-style rows (branches without a backport PR yet) are surfaced as
"nothing to track" instead of being treated as targets. The same parsing applies
in the web UI's **Add Targets** import box.

---

## Hosting the dashboard

Run it on a small box so the dashboard is always live and reachable from a
browser, independent of your laptop:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e /path/to/gh-helper
export GITHUB_TOKEN=ghp_...

# Headless: web UI + tracker engine, no TUI
nohup ghelper watch --serve --no-tui --host 0.0.0.0 --port 9999 \
  >> ~/ghelper.log 2>&1 &
```

Trackers persist in `~/.ghelper-trackers.json`, so the server can be restarted without losing state. Open the dashboard at `http://<host>:9999/` or drive it via `POST /rpc`.

---

## Files

ghelper keeps its state in your home directory:

| Path | Contents |
|---|---|
| `~/.ghelper.json` | Saved token (chmod 600) and per-repo defaults (`ignore_ci`, `required_labels`, `required_reviews`, `log_filter`) |
| `~/.ghelper-repo-configs.json` | Per-repo requirements enforced by the server / web UI, including backport-specific variants |
| `~/.ghelper-trackers.json` | Trackers added via the web UI / RPC, reloaded across server restarts |
| `~/.ghelper-sessions.json` | Recent `watch` invocations, resumable with `#last` / `#N` (last 20 kept) |
| `~/.ghelper-cache.json` | Cached PR CI status for `ls` / `--assigned` (1-hour TTL; merged PRs cached indefinitely) |
| `~/.ghelper-logs/` | Cleaned failed-job logs saved by `failures` / the MCP `pr_failures` tool (override with `GHELPER_LOG_DIR` or `--out`; pruned after 7 days) |
