"""Script for the get_events tool.

Reads the sensing events recorded by start_watch from the shared ring buffer
(see ``reachy_mini_mcp._watch``) plus the watch status.
"""

import asyncio

from reachy_mini_mcp import _watch


async def execute(_make_request, _create_head_pose, _tts_queue, params):
    """Execute the get_events tool."""
    # The loader awaits every tool; this one is pure reads, so yield once
    # to keep the server's event loop responsive under concurrent calls.
    await asyncio.sleep(0)
    try:
        limit = int(params.get("limit") if params.get("limit") is not None else 20)
    except (TypeError, ValueError):
        return {
            "status": "error",
            "message": "limit must be a whole number",
        }
    limit = max(0, min(limit, 200))

    since_ts = params.get("since_ts")
    if since_ts is not None:
        try:
            since_ts = float(since_ts)
        except (TypeError, ValueError):
            return {
                "status": "error",
                "message": "since_ts must be a number",
            }

    events = _watch.snapshot(limit=limit, since_ts=since_ts)
    info = _watch.info()
    return {
        "status": "success",
        "watch": info,
        "events": events,
        "next_since_ts": events[-1]["ts"] if events else since_ts,
    }
