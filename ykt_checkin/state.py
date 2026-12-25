"""Tiny JSON state store: remembers which lessons were already checked in."""

from __future__ import annotations

import copy
import datetime as _dt
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

DEFAULT_RETENTION_DAYS = 14.0


class StateStore:
    """Thread-safe, atomically-written JSON file.

    Layout::

        {
          "accounts": {
            "main": {
              "lessons": {
                "1848...": {
                  "status": "success",
                  "source": 91,
                  "message": "OK",
                  "course": "数字电子技术",
                  "classroom_id": "31503931",
                  "checked_at": 1798171468.0,
                  "checked_at_iso": "2026-12-25T12:04:28+08:00"
                }
              }
            }
          }
        }
    """

    def __init__(self, path: "str | os.PathLike", *, retention_days: float = DEFAULT_RETENTION_DAYS) -> None:
        self.path = Path(path)
        self.retention_days = float(retention_days)
        self._lock = threading.RLock()
        self._data: Dict[str, Any] = {"accounts": {}}
        self._load()

    # -- persistence -------------------------------------------------------

    def _load(self) -> None:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except OSError as exc:
            logger.warning("读不到状态文件 %s：%s", self.path, exc)
            return
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("状态文件 %s 不是合法 JSON，已忽略并重新开始", self.path)
            return
        if isinstance(data, dict) and isinstance(data.get("accounts"), dict):
            self._data = data

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    # -- helpers -----------------------------------------------------------

    def _lessons(self, account: str) -> Dict[str, Dict[str, Any]]:
        accounts = self._data.setdefault("accounts", {})
        acc = accounts.setdefault(account, {})
        if not isinstance(acc, dict):
            acc = accounts[account] = {}
        lessons = acc.setdefault("lessons", {})
        if not isinstance(lessons, dict):
            lessons = acc["lessons"] = {}
        return lessons

    # -- public API --------------------------------------------------------

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._data)

    def lesson(self, account: str, lesson_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._lessons(account).get(str(lesson_id)))

    def is_checked_in(self, account: str, lesson_id: str) -> bool:
        entry = self.lesson(account, lesson_id)
        return bool(entry and entry.get("status") == "success")

    def record(self, account: str, lesson_id: str, **fields: Any) -> Dict[str, Any]:
        now = float(fields.pop("now", None) or time.time())
        entry: Dict[str, Any] = {
            "updated_at": now,
            "updated_at_iso": _iso(now),
        }
        entry.update(fields)
        if "checked_at" in fields:
            entry["checked_at_iso"] = _iso(float(fields["checked_at"]))
        with self._lock:
            self._lessons(account)[str(lesson_id)] = entry
            self._prune_locked(now)
            self._save()
            return copy.deepcopy(entry)

    def prune(self, now: Optional[float] = None) -> int:
        with self._lock:
            removed = self._prune_locked(float(now or time.time()))
            if removed:
                self._save()
            return removed

    def _prune_locked(self, now: float) -> int:
        cutoff = now - self.retention_days * 86400.0
        removed = 0
        for acc in (self._data.get("accounts") or {}).values():
            lessons = (acc or {}).get("lessons")
            if not isinstance(lessons, dict):
                continue
            for lid in list(lessons):
                entry = lessons.get(lid) or {}
                stamp = entry.get("checked_at") or entry.get("updated_at") or 0
                try:
                    old = float(stamp) < cutoff
                except (TypeError, ValueError):
                    old = False
                if old:
                    lessons.pop(lid, None)
                    removed += 1
        return removed


def _iso(stamp: float) -> str:
    try:
        return _dt.datetime.fromtimestamp(stamp).astimezone().isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return ""
