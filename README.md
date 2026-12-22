# ghelper

A self-hosted dashboard for the GitHub pull requests you're shepherding. Open it in
your browser and see, for every PR you track, its CI checks, reviews, labels, and
the log of the first failing job — without bouncing between GitHub tabs.

- **Web UI** — the main way to use ghelper. Paste PR URLs (or pull in everything
  assigned to you), then watch CI status update live, filter by state, read failed
  logs in place, and get a desktop notification when a PR turns green or red.
- **Backport groups** — a merged PR that asks for backports gets a card showing every
  target branch, so a backport the bot never created doesn't go unnoticed.
- **AI assistants** — the same tracked-PR data is available to AI agents
  and assistants through a [compact CLI](#cli-ghelper-status-and-ghelper-failures) or an
  [MCP server](#mcp-server), so they can read failing CI without you pasting logs.
- **Always on** — it runs as a server, so the board stays current when your laptop
  is off. A terminal UI and an optional [auto-rerun](#auto-rerun-optional) for
  flaky jobs are available too.

Pairs with the **Backport Tracker** userscript: [paste its summary](#importing-from-backport-tracker) into the web UI's **Add PRs** box.

![The ghelper web UI tracking a handful of example PRs: a failing check, a pending run, a merge conflict, and a backport group with a missing branch](docs/web-ui.png)

## Contents

- [Quick start](#quick-start)
- [Web UI](#web-ui)
- [Using ghelper with AI assistants](#using-ghelper-with-ai-assistants)
- [Backport tracking](#backport-tracking)
- [Per-repo configuration](#per-repo-configuration)
- [Hosting the dashboard](#hosting-the-dashboard)
- [Terminal usage](#terminal-usage)
- [Authentication](#authentication)
- [Command overview](#command-overview) · [Files](#files)

## Quick start

Requires Python 3.9+ (3.10+ for the MCP extra) and a GitHub account.

```bash
git clone <this repo> && cd gh-helper
pip install -e .          # installs the `ghelper` command
ghelper auth              # sign in via GitHub's device flow; token saved to ~/.ghelper.json
ghelper watch --serve --no-tui
```

Open <http://127.0.0.1:53210>, click **Add PRs**, and paste PR URLs, markdown links,
or `owner/repo#123` references — or click **Get Assigned PRs**. Trackers are saved to
`~/.ghelper-trackers.json`, so they survive restarts.

To start with your assigned PRs already loaded: `ghelper watch --serve --no-tui -a`.
You can also sign in from the web UI instead of running `ghelper auth`.

## Web UI

Start it with `ghelper watch --serve` (add `--no-tui` to run it as a plain background
server; `--host` / `--port` change the bind address, default `127.0.0.1:53210`).

- **Add PRs** — paste URLs, markdown, or `owner/repo#123` references, or load the PRs assigned
  to you. A pasted [Backport Tracker summary](#importing-from-backport-tracker) works too.
- **Live status** — each PR shows its checks, review and label state, and merge conflicts. The
  server polls GitHub on its own schedule, so the page is current whenever you open it.
- **Failed-job logs** — open a failing PR to read the first failing job's log without leaving the page, cut down by the
  [per-repo log filter](#per-repo-log-filter).
- **Filter chips** — narrow the list by status, "needs action", backport PRs, or backports not created.
- **Backport groups** — one card per merged PR with a target per branch. See [Backport tracking](#backport-tracking).
- **Ticket links** — a chip for the ticket a PR points to, highlighted once every backport is merged.
  See [Ticket links](#ticket-links).
- **Notifications** — toggle desktop notifications for a tracked PR's CI turning green or red.
- **Copy Report** — copy a markdown status report of all tracked PRs.
- **Sync All** — refresh everything now instead of waiting for the next poll.
- **Per-repo Config…** — ignored jobs, required reviews and labels, log filter, ticket rules.
- **MCP indicator** — shows whether the [MCP server](#mcp-server) is on, with its URL and a ready-to-copy
  connect command.

### Importing from Backport Tracker

In the Backport Tracker sidebar panel, click **Copy summary**, then paste it into the web UI's **Add PRs** box (or, from a terminal, `pbpaste | ghelper watch -n 3`). ghelper extracts all GitHub URLs from the markdown automatically and reads any `ignore_ci="..."` directive embedded in the comment header.

A pasted summary may also include a leading title line and status rows that have
no PR link yet, e.g.:

```
fix(plugins): oidc compliance of redirect_uri in different grant_types
[MISSING] next/3.10.x.x
[MISSING] next/3.11.x.x
[MERGED] next/3.14.x.x: https://github.com/Kong/kong-ee/pull/18741
[MERGED] ai-master: https://github.com/Kong/kong-ee/pull/18745
```

The title line is captured for display, rows with a PR URL become tracked PRs,
and `[MISSING]`-style rows (branches without a backport PR yet) are surfaced as
"nothing to track" instead of being treated as targets. The same parsing applies
in the web UI's **Add PRs** box and to `ghelper watch` on stdin.

## Using ghelper with AI assistants

Agents can read the same tracked PRs and failing CI the web UI shows, so you can ask
"why is my PR red?" instead of pasting logs. Two interfaces, same compact output:

| | CLI | MCP server |
|---|---|---|
| How | `ghelper status`, `ghelper failures` | `pr_status`, `pr_failures`, `my_prs` tools |
| Best for | Agents that can run shell commands, scripts | Clients that speak MCP |
| Cost | Nothing until used | Tool schemas sit in every conversation (kept small) |

### CLI: `ghelper status` and `ghelper failures`

Compact, non-interactive views of CI, built for AI agents that run shell commands
(and for scripts). They print results only — no progress output — and cost no
tokens until used, unlike an MCP server whose tool schemas sit in every
conversation. The [MCP tools](#mcp-server) return the same text. Tracked PRs are
read from the same data the web UI maintains, so the agent sees what you see.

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

### MCP server

An [MCP](https://modelcontextprotocol.io) server exposes tracked PRs/CI status
as tools any MCP-capable AI assistant can call directly.
There are two ways to run it:

- **Embedded in the dashboard**, over HTTP — add `--mcp` to `ghelper watch --serve`.
  It runs in the same process as the web UI on its own port (`--mcp-port`, default
  53211) and shares that process's live state, so one process serves both the
  dashboard and your assistants.
- **Standalone**, over stdio — `ghelper mcp`. Meant to be launched by the MCP client
  itself. Reads the same on-disk tracker files as the dashboard, so it works
  whether or not `ghelper watch` is running.

```bash
pip install -e '.[mcp]'

# alongside the dashboard (http://127.0.0.1:53211/mcp)
ghelper watch --serve --no-tui --mcp
# then point your MCP client at it as an HTTP server

# or standalone, stdio: configure your MCP client to launch
#   command: ghelper    args: ["mcp"]
```

| Tool | Purpose |
|---|---|
| `pr_status(refs?, failing_only?, live?)` | CI status and merge conflicts of PRs, passing ones folded into a line (a PR with conflicts is never folded). No `refs` = every tracked PR. A PR not being tracked is fine: it is looked up live |
| `pr_failures(refs?, max_lines?, job?, live?)` | The first failed job's log cut to the lines that explain it, numbered against a saved full log whose path is given. No `refs` = every tracked failing PR, in one call |
| `my_prs(repo?, include_closed?, include_drafts?)` | PRs assigned to the authenticated user (GitHub search), folded like `pr_status` |

`refs` entries are `owner/repo#N`, a PR URL, or a bare `N` when only one tracked
repo has that number. A bundled `triage_ci_failures` prompt walks the assistant
through the intended flow.

---

## Backport tracking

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

---

## Per-repo configuration

Persistent per-repo defaults live in `~/.ghelper.json`. Most of it can be edited from
the web UI (a repo's **Config…**); the CLI does the same:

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

Open `http://<host>:9999/`, or drive it via `POST /rpc`. Trackers persist in
`~/.ghelper-trackers.json`, so the server can be restarted without losing state.

> **The server has no login of its own.** Anyone who can reach the port can see your
> tracked PRs and act with your GitHub token (including re-running workflows). Keep it
> on `127.0.0.1`, or put it behind a VPN, SSH tunnel, or an authenticating reverse proxy
> before binding it to a shared network.

---

## Terminal usage

You can also use ghelper entirely from the terminal.

### `ghelper watch`

The same engine as the web UI, shown as a TUI. Without `--serve` there is no web UI;
with `--serve` both run together.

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

You can also pipe markdown summaries (e.g. from `ghelper ls` or Backport Tracker) on stdin.
Targets can be added live from the TUI with `a`, or from the web UI / JSON-RPC.

**Options:**

| Flag | Default | Description |
|---|---|---|
| `-t, --token` | `$GITHUB_TOKEN` | GitHub token (defaults to the one saved by `ghelper auth`) |
| `-R, --repo OWNER/REPO` | — | Required for bare run IDs |
| `-i, --interval SECS` | `30` | Server-side polling interval |
| `--ignore JOB` | — | CI job substring to ignore; repeatable |
| `-a, --assigned` | off | Watch PRs assigned to the current user |
| `--filter REGEX` | — | Regex filter (with `--assigned`) |
| `--include-closed` | off | Include closed PRs (with `--assigned`) |
| `--include-drafts` | off | Include draft PRs (with `--assigned`) |
| `--serve` | off | Expose the web UI and HTTP/JSON-RPC |
| `--host HOST` | `127.0.0.1` | HTTP bind host (with `--serve`) |
| `--port PORT` | `53210` | HTTP bind port (with `--serve`) |
| `--mcp` | off | Also serve [MCP](#mcp-server) over HTTP (with `--serve`) |
| `--mcp-port PORT` | `53211` | MCP bind port (with `--mcp`) |
| `--no-tui` | off | Skip the terminal dashboard (useful with `--serve`) |
| `--quiet` | off | Suppress streaming event lines (non-TTY mode) |
| `--rerun` / `--no-rerun` | `--no-rerun` | [Auto-rerun](#auto-rerun-optional) failed CI |
| `-n, --retries N` | `3` | Maximum rerun attempts per run (with `--rerun`) |

#### Shortcuts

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

### `ghelper ls`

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

### `ghelper logs`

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

### Examples

```bash
# Web UI on localhost:53210, assigned PRs preloaded
ghelper watch --serve --no-tui -a

# Terminal dashboard for one PR, or one Actions run
ghelper watch https://github.com/owner/repo/pull/456
ghelper watch https://github.com/owner/repo/actions/runs/12345

# Bare run ID — requires -R
ghelper watch -R owner/repo 12345

# Ignore two CI jobs
ghelper watch --ignore lint --ignore docs https://github.com/owner/repo/pull/456

# Resume the previous session
ghelper watch #last

# Export assigned PRs and feed them to watch
ghelper ls | ghelper watch

# Inspect failed logs
ghelper logs --grep 'AssertionError|Traceback' --context 3 \
  https://github.com/owner/repo/pull/456
```

### Auto-rerun (optional)

Off by default. A tracker can re-run its failed CI jobs (up to a retry limit) so a flaky
job doesn't block a PR overnight. Turn it on per PR in the web UI (the retry toggle, or
**Auto-rerun** when adding PRs), or for a whole `watch` with `--rerun`:

```bash
ghelper watch --rerun -n 5 -i 60 https://github.com/owner/repo/pull/456
```

Jobs matching `ignore_ci` are never re-run. This needs a token that can trigger workflow
reruns (see [Authentication](#authentication)).

---

## Authentication

ghelper needs a GitHub token that can read your PRs and Actions runs (and, only if you
use [auto-rerun](#auto-rerun-optional), re-run workflows). Pick one:

**Device flow (default)** — `ghelper auth` prints a URL and a short code. Open the URL
(the browser opens automatically unless `--no-browser`), enter the code, and approve.
The token uses the `repo` scope, works for org-owned repos you can access, is validated
against the GitHub API, and is saved to `~/.ghelper.json` (chmod 600). Later commands pick
it up without `--token` or `GITHUB_TOKEN`.

**Personal access token** — `ghelper auth --pat`, or just `export GITHUB_TOKEN=ghp_...`.

- *Fine-grained:* follow the printed link, select the repository, and under
  **Repository permissions → Actions** choose **Read and write**. Nothing else is needed.
- *Classic:* `ghelper auth --pat --classic` pre-selects the `repo` scope, which is sufficient.

> The `repo` scope grants write access to all repository resources, not just Actions.
> Use a fine-grained PAT for tighter access control.

You can also sign in from the web UI when the server is running with `--serve`.

| `auth` flag | Description |
|---|---|
| `--device` / `--pat` | Device flow (default) or PAT consent-page mode |
| `--classic` | Use the classic-PAT consent page (PAT mode only) |
| `--org ORG_OR_USER` | Pre-select an org/user on the fine-grained PAT page (PAT mode only) |
| `--no-browser` | Don't auto-open the browser; just print the URL |

**Environment variables**

| Variable | Purpose |
|---|---|
| `GITHUB_TOKEN` | Token to use instead of the saved one |
| `GHELPER_GITHUB_CLIENT_ID` | Override the built-in OAuth client ID used by device flow |
| `GHELPER_GITHUB_CLIENT_SECRET` | Only needed for the server's `/auth?code=...` OAuth exchange |

The server's `GET /auth` accepts `?code=...` (OAuth code exchange, needs the client ID and
secret above) or `?token=...` (set a PAT directly).

---

## Command overview

| Command | What it does |
|---|---|
| `ghelper auth` | Sign in (device flow; `--pat` for a PAT) |
| `ghelper watch [TARGETS]...` | The dashboard: `--serve` for the web UI, a TUI in the terminal, optional auto-rerun |
| `ghelper status [PR]...` | CI status in a few lines — for agents and scripts |
| `ghelper failures [PR]...` | Why CI fails: the failed job's log cut to the lines that explain it |
| `ghelper mcp` | Run an MCP server (stdio) exposing tracked PRs/CI status to AI assistants |
| `ghelper ls` | List assigned PRs as Backport-Tracker-compatible markdown |
| `ghelper logs [TARGETS]...` | Print failed-job logs (`--grep` to filter) |
| `ghelper config show \| set \| clear` | Manage per-repo defaults at `~/.ghelper.json` |
| `ghelper config edit-log-filter` | Edit the per-repo failed-CI log-extraction filter in `$EDITOR` |
| `ghelper config export \| import` | Back up / restore a repo's full config (requirements + log filter) |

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
