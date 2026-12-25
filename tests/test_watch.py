"""Unit tests for reachy_mini_mcp._watch — the shared ring-buffer registry.

``_watch`` is pure module-level state (no daemon, no hardware), so it is
fully unit-testable. These tests reset the module globals between cases and
exercise every public function: add_event, set_task/get_task/clear_task,
note_poll, snapshot (limit + since_ts + limit-zero), and info.
"""

import pytest

from reachy_mini_mcp import _watch


class _FakeTask:
    """Minimal stand-in for an asyncio task: info() only calls .done()."""

    def __init__(self, done=False):
        self._done = done

    def done(self):
        return self._done


@pytest.fixture(autouse=True)
def _reset_watch():
    """Reset the _watch module globals before each test (module-level state)."""
    _watch._events.clear()
    _watch._task = None
    _watch._config = {}
    _watch._started_at = None
    _watch._polls = 0
    _watch._last_error = None
    yield


def test_add_event_records_kind_data_and_ts():
    _watch.add_event("head_moved", {"delta_l1": 0.6})
    events = _watch.snapshot(limit=0)
    assert len(events) == 1
    e = events[0]
    assert e["kind"] == "head_moved"
    assert e["data"] == {"delta_l1": 0.6}
    assert isinstance(e["ts"], float)


def test_ring_buffer_is_bounded():
    for i in range(_watch._EVENTS_MAX + 50):
        _watch.add_event("sound_doa", {"i": i})
    assert len(_watch._events) == _watch._EVENTS_MAX
    # Oldest events were dropped; the newest survives at the tail.
    assert _watch.snapshot(limit=0)[-1]["data"]["i"] == _watch._EVENTS_MAX + 49


def test_snapshot_limit_takes_most_recent():
    for i in range(10):
        _watch.add_event("poll_error", {"i": i})
    snap = _watch.snapshot(limit=3)
    assert [e["data"]["i"] for e in snap] == [7, 8, 9]


def test_snapshot_since_ts_filters_deterministically():
    # Seed the ring buffer directly with controlled timestamps so the
    # since_ts filter is tested without relying on clock granularity.
    _watch._events.append({"ts": 100.0, "kind": "old", "data": {"tag": "old"}})
    _watch._events.append({"ts": 200.0, "kind": "new", "data": {"tag": "new"}})
    snap = _watch.snapshot(limit=0, since_ts=150.0)
    assert [e["kind"] for e in snap] == ["new"]


def test_snapshot_limit_zero_returns_all():
    for i in range(5):
        _watch.add_event("x", {"i": i})
    assert len(_watch.snapshot(limit=0)) == 5


def test_set_get_clear_task():
    task = _FakeTask(done=False)
    _watch.set_task(task, {"interval": 1.0})
    assert _watch.get_task() is task
    assert _watch.info()["running"] is True
    _watch.clear_task()
    assert _watch.get_task() is None
    assert _watch.info()["running"] is False


def test_info_running_reflects_done_task():
    _watch.set_task(_FakeTask(done=True), {"interval": 2.0})
    info = _watch.info()
    assert info["running"] is False
    assert info["config"] == {"interval": 2.0}


def test_set_task_resets_counters():
    _watch.note_poll("boom")
    _watch.note_poll()
    assert _watch.info()["polls"] == 2
    _watch.set_task(_FakeTask(), {"interval": 1.0})
    info = _watch.info()
    assert info["polls"] == 0
    assert info["last_error"] is None


def test_note_poll_counts_and_records_error():
    _watch.note_poll()
    _watch.note_poll("daemon down")
    info = _watch.info()
    assert info["polls"] == 2
    assert info["last_error"] == "daemon down"


def test_info_event_count_and_started_at():
    _watch.add_event("a", {})
    _watch.add_event("b", {})
    _watch.set_task(_FakeTask(), {"interval": 1.0})
    info = _watch.info()
    assert info["event_count"] == 2
    assert isinstance(info["started_at"], float)