"""Script for the stop_watch tool.

Cancels the background polling task registered by start_watch
(see ``reachy_mini_mcp._watch``).
"""

import asyncio

from reachy_mini_mcp import _watch


async def execute(_make_request, _create_head_pose, _tts_queue, _params):
    """Execute the stop_watch tool."""
    task = _watch.get_task()
    if task is None or task.done():
        _watch.clear_task()
        return {
            "status": "success",
            "watch": "not running",
            "event_count": _watch.info()["event_count"],
        }
    task.cancel()
    try:
        await task
    except (asyncio.CancelledError, Exception):  # noqa: BLE001
        pass
    _watch.clear_task()
    return {
        "status": "success",
        "watch": "stopped",
        "event_count": _watch.info()["event_count"],
    }
