# ghelper architecture

One aiohttp process (`server.JSONRPCServer` + `create_app`) serves a no-build vanilla JS UI and runs its own
GitHub poller. Entry: `ghelper.cli:main` (`watch --serve` boots server + TUI).

## Module map (`src/ghelper/`)

| File | Owns |
|---|---|
| `server.py` | `JSONRPCServer`: tracker state, poll loops, RPC handlers (`handle_rpc` method table); `create_app` routes; `start_server` |
| `cli.py` | click commands, TUI, user config/`log_filter` DSL, shared PR logic: `_pick_pr_status`, `_pr_has_conflicts`, `_collect_failed_jobs` |
| `graphql.py` | Batched GraphQL: `fetch_pr_snapshots` (10 PRs/request), `fetch_backport_observations` (5/request) |
| `backports.py` | Pure backport rules + state machine: `advance`, `annotate`, `settings_from_config`, `create_group` |
| `backport_store.py` | `BackportStore`: persists groups and a `removed` set (so dismissed sources are not recreated) |
| `issue_refs.py` | `extract_refs`: ticket links from PR body (per-repo rules → global rules → GitHub linked issues → built-in) |
| `agent.py` | Compact status / failure-excerpt views (`collect_statuses`, `collect_failures`, `build_excerpt`, `format_*`) |
| `agent_cli.py` | `status` / `failures` commands, attached via `register(main)` at the bottom of `cli.py` |
| `mcp_server.py` | `create_mcp_server`: FastMCP tools `pr_status`, `pr_failures`, `my_prs` (all read-only), thin wrappers over `agent.py` |
| `web/pages/index.html` | Dashboard; all JS inline. `add-targets.html`, `auth.html` are iframe modals. `web/static/common.{css,js}` shared |

Routes (`create_app`): `POST /rpc`, `/`, `/add-targets`, `/auth`, `/auth/status`, `/auth/logout`, `/health`,
`/mcp/status`, `/debug/state`, `/static` (forced `no-cache`). No SSE/WebSocket: the client only polls.

## State files (all in `~`)
- `.ghelper.json`: token, per-repo config (`log_filter`, `issue_rules`, backport settings); `_user_config` re-reads on mtime change.
- `.ghelper-trackers.json`: trackers (`_load_trackers`/`_save_trackers`). `.ghelper-backports.json`: backport groups (path derived from the trackers path by `trackers`→`backports`).
- `.ghelper-repo-configs.json`: server-side repo settings (ignore_jobs, required_reviews/labels). `.ghelper-cache.jsonl`: PR status cache. `.ghelper-sessions.json`: sessions.
- `.ghelper-logs/`: full cleaned job logs written by `agent.load_job_log` (override `GHELPER_LOG_DIR` or `--out`; pruned).

## Data flow
**Server (`_tracker_loop`, sleeps 3s between ticks):** `_tracker_tick` selects active trackers whose `next_check_ts` has passed
(per-tracker `interval_seconds`, default 60, min 5), prefetches GraphQL snapshots (`_prefetch_snapshots`; REST fallback
for anything unresolved), runs `_update_tracker` in threads (`_TRACKER_UPDATE_CONCURRENCY`=8), then `_save_trackers`.
Then `_backport_tick`.

**Status normalisation:** `_update_tracker` sets `tracker["last_detail"]` from `cli._pick_pr_status`
(`Merged` | `Closed` | `CI failed` | `CI pending` | `CI passed` | `CI unavailable`), then re-derives it with
`_detail_from_cached_jobs` using the effective ignore set (`_effective_ignore_for`: repo + tracker `ignore_jobs`).
`Merged`/`Closed` are never overridden (`_recompute_detail` too). `last_detail` is simply overwritten; the server keeps no previous state.
`has_conflicts` is a separate field from `_pr_has_conflicts`; GitHub computes mergeability lazily, so `None` keeps the old value.

**Client:** `refreshTrackersView` sends `trackerList` every 10s (`setInterval`) and on every mutation, then `renderTrackersTree`
replaces the global `trackerRows` wholesale. Client-only re-normalisation: `classifyTrackerState` (maps `last_detail` +
`has_conflicts` + required reviews/labels to `ready|failed|pending|conflict|review|labels|...`), `statusInfo`,
`trackerStateKeys`. `checkStatusTransitions` diffs against `trackerNotifyState` and calls `notifyStatusChange` (toast, plus
browser `Notification` if `ghelperNotifyEnabled` in localStorage and tracker `notify` is not false).
Tracker groups are derived client-side from titles (`trackerGroupKey`).

## Backport groups
One group per merged source PR, created only by `_maybe_create_backport_group` (called from `_update_tracker`).
`_discover_backport_sources` (sweep every `_BACKPORT_SWEEP_SECONDS`=600, per-repo `auto_discover`) only *tracks* merged
labelled PRs, so that remains the single creation path. `_poll_backport_groups` (every `_BACKPORT_POLL_SECONDS`=60) does one
batched `fetch_backport_observations`, applies `backports.advance`, auto-tracks found PRs. A source that fails to resolve is skipped,
never read as "no backport PRs". `_tracker_list` returns `backport_groups` joined to trackers by `backports.annotate`
(`member_ids`, `source_tracker_id`); the UI (`renderBackportGroup`, `renderBpTarget`) renders members inside the group and
excludes them from title grouping (`checkGroupMerged` too), so a PR is never shown twice. RPCs: `backportGroupDismiss|Remove|Refresh`.

## RPC and MCP

RPC methods live in the table inside `handle_rpc` (`trackerList|Add|AddTargets|Remove|Update|UpdateBranch|Refresh|Reorder|SetActive|AddAttempts`,
`backportGroup*`, `pushStatus`, `getPRStatus`, `getAssignedPRs`, `trackerLogExcerpt`, ...); `trackerUpdate` persists `notify`,
`interval_seconds`, `auto_rerun`, `attempts_total`, `ignore_jobs`.
MCP runs two ways: standalone `ghelper mcp` (stdio, builds its own `JSONRPCServer` reading the same files) or embedded
`watch --serve --mcp` (streamable-http, shares the live in-memory server; `mcp_enabled`/`mcp_url`, exposed at `/mcp/status`).
`agent.py` reads trackers from disk for tracked PRs and looks up untracked ones live.

## Gotchas
- Concurrency: `_tracker_lock` (RLock) guards `_trackers`; `_cache_lock` guards the cache and JSONL append.
- `tests/test_group_merged_notification.py` lifts real `index.html` functions and runs them under `jsc`/`node`.
