"""Script for the start_watch tool.

Starts the constant sensing stream: a background asyncio task (running on
the MCP server's own event loop) that polls the daemon's full state and
records notable changes as events in the shared ring buffer (see
``reachy_mini_mcp._watch``).

Events recorded:
    head_moved     L1 norm of pitch+yaw+roll change > head_threshold
    antenna_moved  absolute antenna position change > antenna_threshold
    sound_doa      the state's doa field is non-null (direction of arrival)
    poll_error     the daemon poll failed

The polling task closes over the server's ``make_request``, so no second
daemon client is created.
"""

import asyncio
import os

from reachy_mini_mcp import _watch

_POLL_ENDPOINT = "/api/state/full"


def _l1(pose_a: dict, pose_b: dict) -> float:
    total = 0.0
    for key in ("pitch", "yaw", "roll"):
        try:
            total += abs(float(pose_a.get(key, 0.0)) - float(pose_b.get(key, 0.0)))
        except (TypeError, ValueError):
            continue
    return total


def _head_event(pose: dict, prev: dict | None, threshold: float) -> dict | None:
    """Return a head_moved event payload if the pose changed beyond threshold."""
    if prev is None:
        return None
    delta = _l1(pose, prev)
    return {"delta_l1": round(delta, 4)} if delta > threshold else None


def _antenna_event(antennas: list, prev: list | None,
                   threshold: float) -> dict | None:
    """Return an antenna_moved event payload if the max joint change
    exceeds threshold. Empty lists yield no event (max has a default,
    so a both-empty comparison cannot raise)."""
    if prev is None or len(antennas) != len(prev):
        return None
    change = max(
        (abs(float(a) - float(b)) for a, b in zip(antennas, prev)),
        default=0.0,
    )
    return {"max_change": round(change, 4)} if change > threshold else None


async def _poll_once(make_request, prev_pose, prev_antennas,
                     head_threshold: float, antenna_threshold: float):
    """One daemon poll: record any notable-change events, return the
    new previous-state pair. On a failed poll the previous pair is kept
    so the next successful poll still compares against real history."""
    state = await make_request("GET", _POLL_ENDPOINT)
    if not isinstance(state, dict) or state.get("status") == "failed":
        error = (
            str(state.get("error", "unknown"))[:200]
            if isinstance(state, dict)
            else "bad state"
        )
        _watch.note_poll(error)
        _watch.add_event("poll_error", {"error": error})
        return prev_pose, prev_antennas

    _watch.note_poll()
    pose = state.get("head_pose") or {}
    antennas = state.get("antennas_position") or []

    head = _head_event(pose, prev_pose, head_threshold)
    if head is not None:
        _watch.add_event("head_moved", head)
    moved = _antenna_event(antennas, prev_antennas, antenna_threshold)
    if moved is not None:
        _watch.add_event("antenna_moved", moved)
    doa = state.get("doa")
    if doa is not None:
        _watch.add_event("sound_doa", {"doa": doa})
    return pose, antennas


async def _poll_loop(make_request, interval: float, head_threshold: float,
                     antenna_threshold: float) -> None:
    prev_pose, prev_antennas = None, None
    while True:
        prev_pose, prev_antennas = await _poll_once(
            make_request, prev_pose, prev_antennas,
            head_threshold, antenna_threshold,
        )
        await asyncio.sleep(interval)


async def execute(make_request, _create_head_pose, _tts_queue, params):
    """Execute the start_watch tool."""
    existing = _watch.get_task()
    if existing is not None and not existing.done():
        return {
            "status": "error",
            "message": "watch already running — call stop_watch first",
        }
    try:
        interval = float(params.get("interval") or 2.0)
        head_threshold = float(params.get("head_threshold") or 0.15)
        antenna_threshold = float(params.get("antenna_threshold") or 0.2)
    except (TypeError, ValueError):
        return {
            "status": "error",
            "message": "interval/thresholds must be numbers",
        }
    interval = max(0.5, min(interval, 60.0))

    task = asyncio.create_task(
        _poll_loop(make_request, interval, head_threshold, antenna_threshold)
    )
    # Yield once so the new task is scheduled before we answer; the loader
    # awaits every tool, so execute() must itself use an async feature.
    await asyncio.sleep(0)
    _watch.set_task(
        task,
        {
            "interval": interval,
            "head_threshold": head_threshold,
            "antenna_threshold": antenna_threshold,
            "endpoint": _POLL_ENDPOINT,
        },
    )
    return {
        "status": "success",
        "watch": "running",
        "interval": interval,
        "endpoint": _POLL_ENDPOINT,
        "note": "read events with get_events; stop with stop_watch",
    }
