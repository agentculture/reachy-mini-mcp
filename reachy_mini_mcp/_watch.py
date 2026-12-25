"""Shared registry for the watch tools (start_watch / get_events / stop_watch).

The three tool scripts load as separate modules, so they share the background
watch loop through this module-level registry: the active asyncio task, its
configuration, and a bounded ring buffer of sensing events. ``start_watch``
spawns the polling task as a closure over the server's own ``make_request``
(the server's event loop runs it), so no second daemon client exists.
"""

from __future__ import annotations

import collections
import time

_EVENTS_MAX = 200

_events: collections.deque = collections.deque(maxlen=_EVENTS_MAX)
_task = None
_config: dict = {}
_started_at: float | None = None
_polls = 0
_last_error: str | None = None


def add_event(kind: str, data: dict) -> None:
    """Append one sensing event to the bounded ring buffer."""
    _events.append({"ts": time.time(), "kind": kind, "data": data})


def set_task(task, config: dict) -> None:
    global _task, _config, _started_at, _polls, _last_error
    _task = task
    _config = config
    _started_at = time.time()
    _polls = 0
    _last_error = None


def get_task():
    return _task


def clear_task() -> None:
    global _task
    _task = None


def note_poll(error: str | None = None) -> None:
    global _polls, _last_error
    _polls += 1
    _last_error = error


def snapshot(limit: int = 50, since_ts: float | None = None) -> list:
    items = list(_events)
    if since_ts is not None:
        items = [e for e in items if e["ts"] >= since_ts]
    return items[-limit:] if limit else items


def info() -> dict:
    return {
        "running": _task is not None and not _task.done(),
        "config": dict(_config),
        "started_at": _started_at,
        "polls": _polls,
        "last_error": _last_error,
        "event_count": len(_events),
    }
