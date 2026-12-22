"""Persistent backport groups: the state behind the server's backport tracking.

No GitHub access here. The server fetches observations and hands them to
:meth:`BackportStore.apply`; this class owns the state, its file, and the rule that a
group the user removed is never quietly recreated.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from . import backports as bp

logger = logging.getLogger(__name__)

SettingsFor = Callable[[str], bp.Settings]


class BackportStore:
    def __init__(self, path: Path, settings_for: SettingsFor) -> None:
        self.path = Path(path)
        self.settings_for = settings_for
        self._lock = threading.RLock()
        self._groups: dict[str, dict[str, Any]] = {}
        self._removed: set[str] = set()
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except Exception as exc:
            logger.error("Failed to load backport groups: %s", exc)
            return
        groups = data.get("groups") if isinstance(data, dict) else None
        for gid, group in (groups.items() if isinstance(groups, dict) else ()):
            if isinstance(group, dict) and isinstance(group.get("targets"), dict) and group.get("source_number"):
                self._groups[str(gid)] = group
        removed = data.get("removed") if isinstance(data, dict) else None
        self._removed = {str(x) for x in removed} if isinstance(removed, list) else set()

    def _save(self) -> None:
        try:
            payload = {"groups": self._groups, "removed": sorted(self._removed)}
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception as exc:
            logger.error("Failed to save backport groups: %s", exc)

    def known(self, repo: str, number: int) -> bool:
        """True when a group exists for the PR, or the user removed it."""
        gid = bp.group_id(repo, number)
        with self._lock:
            return gid in self._groups or gid in self._removed

    def ensure_group(
        self,
        repo: str,
        number: int,
        *,
        url: str,
        title: str,
        pr_type: str,
        labels: list[str],
        merged_at: float,
        now: Optional[float] = None,
    ) -> Optional[dict[str, Any]]:
        """Create the group for a merged PR if it qualifies and has none; return a copy of
        the new group, or None when nothing was created."""
        with self._lock:
            if self.known(repo, number):
                return None
            group = bp.create_group(
                repo, number, url=url, title=title, pr_type=pr_type, labels=labels,
                merged_at=merged_at, settings=self.settings_for(repo), now=now,
            )
            if group is None:
                return None
            self._groups[group["id"]] = group
            self._save()
            return copy.deepcopy(group)

    def pending(self) -> list[dict[str, Any]]:
        """Copies of every group that can still change."""
        with self._lock:
            return [copy.deepcopy(g) for g in self._groups.values() if bp.needs_polling(g)]

    def apply(self, gid: str, obs: dict[str, Any], now: Optional[float] = None) -> list[dict[str, Any]]:
        with self._lock:
            group = self._groups.get(gid)
            if group is None:
                return []
            events = bp.advance(group, obs, self.settings_for(group["repo"]), now)
            self._save()
            return events

    def mark_searched(self, gid: str, branches: list[str], now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        with self._lock:
            group = self._groups.get(gid)
            if group is None:
                return
            for b in branches:
                if b in group["targets"]:
                    group["targets"][b]["searched_at"] = now
            self._save()

    def dismiss(self, gid: str, branch: str) -> bool:
        with self._lock:
            group = self._groups.get(gid)
            if group is None or not bp.dismiss_target(group, branch):
                return False
            bp.refresh_complete(group)
            self._save()
            return True

    def remove(self, gid: str) -> bool:
        with self._lock:
            if self._groups.pop(gid, None) is None:
                return False
            self._removed.add(gid)
            self._save()
            return True

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return [copy.deepcopy(g) for g in self._groups.values()]
