# ghelper Architecture

Web UI + backend for tracking GitHub PR/CI status. Single aiohttp process serves a
static, no-build-step frontend and runs an independent background poller against GitHub.

## Contents

1. [Frontend](#1-frontend)
2. [Backend server](#2-backend-server)
3. [Data flow: polling and status normalization](#3-data-flow-polling-and-status-normalization)
4. [Desktop/toast notifications](#4-desktoptoast-notifications)
5. [Settings & preferences UI](#5-settings--preferences-ui)
6. [Embedded MCP server](#6-embedded-mcp-server)
7. [File reference](#7-file-reference)

## 1. Frontend

Vanilla HTML/CSS/JS — no framework, no bundler, no build step. Served as static files
by aiohttp.

- [`src/ghelper/web/pages/index.html`](src/ghelper/web/pages/index.html) — main dashboard: PR tracker tree, all JS inline in one `<script>` tag.
- [`src/ghelper/web/pages/add-targets.html`](src/ghelper/web/pages/add-targets.html), [`auth.html`](src/ghelper/web/pages/auth.html) — modal content loaded in iframes.
- [`src/ghelper/web/static/common.css`](src/ghelper/web/static/common.css), [`common.js`](src/ghelper/web/static/common.js) (~18 lines, shared helpers).
- Routing lives in `web_ui` / `add_targets_ui` / `auth` / static route, all registered around [`server.py:2265`](src/ghelper/server.py#L2265).

Client state is a single in-memory array, `trackerRows` ([index.html:801](src/ghelper/web/pages/index.html#L801)),
fully replaced on every poll — there is no persistent client-side store or virtual DOM.

## 2. Backend server

`JSONRPCServer` ([server.py:244](src/ghelper/server.py#L244)) is a full Python/aiohttp server that:

- Exposes a single JSON-RPC endpoint: `app.router.add_post("/rpc", server.handle_rpc)` ([server.py:2180](src/ghelper/server.py#L2180)).
- Runs an **independent** background asyncio loop that polls GitHub via PyGithub, decoupled from client requests (see §3).
- Persists tracker state to disk: `_load_trackers` / `_save_trackers` ([server.py:653](src/ghelper/server.py#L653) / [server.py:743](src/ghelper/server.py#L743)).
- Keeps an in-memory PR cache: `self._cache["prs"]`.

There is no push channel (no SSE/WebSocket) from server to client — the client only
ever learns about state changes by polling `trackerList` and diffing locally (§4).

## 3. Data flow: polling and status normalization

**Client → server (every 10s):**
`setInterval(refreshTrackersView, 10000)` ([index.html:2911](src/ghelper/web/pages/index.html#L2911)) calls
`refreshTrackersView` ([index.html:2863](src/ghelper/web/pages/index.html#L2863)), which sends the JSON-RPC method
`trackerList` over `POST /rpc` and fully re-renders via
`renderTrackersTree(data.result.trackers)` ([index.html:2235](src/ghelper/web/pages/index.html#L2235)).

**Server, independently (every 3s):**
`_tracker_loop` / `_tracker_tick` ([server.py:815](src/ghelper/server.py#L815) / [server.py:825](src/ghelper/server.py#L825)) fire on a fixed
3s tick (actual per-tracker refresh cadence is gated by each tracker's own
`interval_seconds`). Each tick calls `_update_tracker` ([server.py:855](src/ghelper/server.py#L855)), which derives a
normalized status string via `_pick_pr_status` ([cli.py:942](src/ghelper/cli.py#L942)):

```
"CI passed" | "CI failed" | "CI pending" | "CI unavailable" | "Merged" | "Closed"
```

That string is stored as `tracker["last_detail"]` and persisted via `_save_trackers()`.

Merge conflicts are tracked beside it, not inside it: `_update_tracker` sets
`tracker["has_conflicts"]` from `_pr_has_conflicts` ([cli.py](src/ghelper/cli.py)), fed by GraphQL
`mergeable` or REST `pr.mergeable`. GitHub computes that lazily, so an unknown value keeps the
previous verdict. The web UI (`conflict` state + card chip), the TUI, `ghelper status` and the MCP
`pr_status` all read this one field.

**Where this gets re-normalized for display / diffing (client side):**

- `classifyTrackerState(t)` ([index.html:1700](src/ghelper/web/pages/index.html#L1700)) turns `t.last_detail` into a short state key
  (`ready`, `failed`, `pending`, `merged`, ...).
- `statusInfo(t)` ([index.html:1726](src/ghelper/web/pages/index.html#L1726)) turns that state into `{cls, label}` for rendering.
- `checkStatusTransitions(trackers)` ([index.html:760](src/ghelper/web/pages/index.html#L760)) is the actual diff point: on every
  `renderTrackersTree` call it compares each tracker's new state against
  `trackerNotifyState` (a `Map<id, previous state>`, [index.html:803](src/ghelper/web/pages/index.html#L803)) and fires a notification
  (§4) on a transition into `ready` or `failed`.

Note the diff is purely client-side, against the already-polled `trackerList`
payload — the server has no notion of "previous vs. new" status; `last_detail` is
simply overwritten each tick.

### Backport groups

Unlike tracker groups in the UI (derived client-side from titles), a *backport group* is
server state: one per merged source PR, persisted in `~/.ghelper-backports.json` by
`BackportStore` ([`backport_store.py`](src/ghelper/backport_store.py)), so it exists even when
no backport PR does. The rules (label → branches, matching a backport PR, the
waiting/created/missing/dismissed state machine) are pure functions in
[`backports.py`](src/ghelper/backports.py).

- **Creation:** `_update_tracker` calls `_maybe_create_backport_group` for a merged, non-backport PR.
  `_discover_backport_sources` (every 10 min, `auto_discover`) only adds trackers for merged labelled
  PRs, so that is the single creation path.
- **Polling:** `_backport_tick` (after each tracker tick, every 60s) batches one GraphQL query for all
  incomplete groups (`fetch_backport_observations`: labels, label times, cross-referencing PRs,
  target-branch existence, comments), folds it in with `backports.advance`, auto-tracks found PRs, and
  records events. A source that fails to resolve is skipped, never read as "no backport PRs".
- **Exposure:** `trackerList` returns `backport_groups`, each joined to its trackers by
  `backports.annotate` (`source_tracker_id`, `member_ids`, per-target `tracker_id`), so the client never
  works out membership. RPCs: `backportGroupDismiss`, `backportGroupRemove`, `backportGroupRefresh`.
- **Web UI:** `renderBackportGroup` / `renderBpTarget` ([index.html](src/ghelper/web/pages/index.html)).
  Trackers in `member_ids` are rendered inside their group and excluded from the title-based grouping
  (`checkGroupMerged` does the same), so a PR is never shown or counted twice. `checkBackportMissing`
  alerts once per `(group, branch, missing_since)`, remembered in `localStorage`. These functions are
  unit-tested by running the real source under `jsc`/`node` (`tests/test_group_merged_notification.py`).
- **Agents:** `agent.format_backports` backs the `backports:` section of `ghelper status` and `pr_status`.

## 4. Desktop/toast notifications

Implemented (client-side only, no server involvement beyond persisting the per-PR
`notify` flag):

- **Toast system** (always on): CSS at [common.css:139-155](src/ghelper/web/static/common.css#L139-L155), `showToast()` at
  [index.html:700](src/ghelper/web/pages/index.html#L700). Used throughout for RPC results/errors. `alert()` is used once,
  for an update-branch failure ([index.html:2382](src/ghelper/web/pages/index.html#L2382)).
- **Browser `Notification` API** (opt-in, global toggle): `notifyToggle` button in the
  header ([index.html:396](src/ghelper/web/pages/index.html#L396)) → `toggleNotifications()` ([index.html:722](src/ghelper/web/pages/index.html#L722)) requests
  `Notification.requestPermission()` once and stores the on/off preference in
  `localStorage` (`ghelperNotifyEnabled`).
- **Trigger point:** `checkStatusTransitions` (§3) calls `notifyStatusChange(t, state)`
  ([index.html:747](src/ghelper/web/pages/index.html#L747)), which always shows a toast, and additionally fires a real
  `new Notification(...)` when the global toggle is on **and** the individual
  tracker's `notify` flag is not `false`.
- **Per-PR opt-out:** `notify` checkbox in the settings panel
  (`set-notify-${t.id}`, [index.html:2212](src/ghelper/web/pages/index.html#L2212)), sent to the server as part of `trackerUpdate`
  and persisted on the tracker dict ([server.py:1686](src/ghelper/server.py#L1686), default `True`).

## 5. Settings & preferences UI

- **Per-PR settings panel:** `settings-panel` div ([index.html:2190](src/ghelper/web/pages/index.html#L2190)), opened via a gear icon
  (`trackerToggleSettings`, button at [index.html:2169](src/ghelper/web/pages/index.html#L2169)). Fields: max retries, interval,
  `auto_rerun` checkbox, `notify` checkbox (§4). Saved via the `trackerUpdate` RPC
  (`_tracker_update`, [server.py:1666](src/ghelper/server.py#L1666)).
- **Per-repo config modal:** `openRepoConfigModal(repo)` ([index.html:959](src/ghelper/web/pages/index.html#L959)), backed by
  `_repo_configs` and repo-level RPCs.
- **Global toolbar:** header at [index.html:366-399](src/ghelper/web/pages/index.html#L366-L399) — Add PRs, Sync All, Copy Report,
  Notifications toggle. No other app-wide settings panel exists today.

## 6. Embedded MCP server

`JSONRPCServer` can optionally run an embedded MCP server alongside the web UI
(`mcp_enabled` / `mcp_url`, constructor args at [server.py:266-287](src/ghelper/server.py#L266-L287)). Its status is exposed to the
frontend via `GET /mcp/status` ([server.py:2258](src/ghelper/server.py#L2258)) and surfaced in the header (`mcpStatus`) and an
info modal (`mcpBackdrop`/`mcpModalBody`). Not otherwise integrated with the
tracker polling/notification flow described above.

The MCP tools and the `ghelper status` / `ghelper failures` commands are thin
wrappers over one module, [`agent.py`](src/ghelper/agent.py), so both surfaces
return identical text. It reads tracker data (no network) for tracked PRs, looks
untracked ones up live, and reduces a failed-job log to the lines that explain it
(`build_excerpt`: the repo `log_filter` if it greps, else failure-block / failing-step
heuristics; capped, deduplicated, numbered against the full cleaned log it saves under
`~/.ghelper-logs`). The command definitions are in [`agent_cli.py`](src/ghelper/agent_cli.py),
registered at the bottom of `cli.py`.

## 7. File reference

| File | Role |
|---|---|
| [`src/ghelper/server.py`](src/ghelper/server.py) | aiohttp app, `JSONRPCServer`, background tracker poller, RPC handlers |
| [`src/ghelper/backports.py`](src/ghelper/backports.py) | Backport groups, pure logic: config, label rules, matching, state machine |
| [`src/ghelper/backport_store.py`](src/ghelper/backport_store.py) | Persistence for backport groups; remembers removed ones |
| [`src/ghelper/graphql.py`](src/ghelper/graphql.py) | Batched GraphQL fetch of PR metadata + workflow runs for all due trackers (one request per ~10 PRs); `_update_tracker` falls back to REST for anything it can't resolve |
| [`src/ghelper/cli.py`](src/ghelper/cli.py) | `_pick_pr_status` and other CLI/shared PR-status logic |
| [`src/ghelper/agent.py`](src/ghelper/agent.py) | Compact status / failure-excerpt views shared by the MCP server and `status`/`failures` |
| [`src/ghelper/agent_cli.py`](src/ghelper/agent_cli.py) | `ghelper status` and `ghelper failures` |
| [`src/ghelper/mcp_server.py`](src/ghelper/mcp_server.py) | FastMCP tools (`pr_status`, `pr_failures`, `my_prs`) |
| [`src/ghelper/web/pages/index.html`](src/ghelper/web/pages/index.html) | Main dashboard UI + all client JS |
| [`src/ghelper/web/pages/add-targets.html`](src/ghelper/web/pages/add-targets.html) | "Add PRs" modal content |
| [`src/ghelper/web/pages/auth.html`](src/ghelper/web/pages/auth.html) | Auth modal content |
| [`src/ghelper/web/static/common.css`](src/ghelper/web/static/common.css) | Shared styles (toasts, layout) |
| [`src/ghelper/web/static/common.js`](src/ghelper/web/static/common.js) | Shared JS helpers |

Line numbers above are point-in-time references, not guarantees — re-grep before
relying on them for a precise edit.
