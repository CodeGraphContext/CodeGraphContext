"""A filesystem burst must not allocate one OS thread per pending path (#744)."""

import threading
from unittest.mock import MagicMock

import pytest

from codegraphcontext.core.watcher import RepositoryEventHandler


@pytest.fixture
def handler(tmp_path):
    value = RepositoryEventHandler(
        MagicMock(), tmp_path, debounce_interval=0.01, perform_initial_scan=False,
    )
    yield value
    value.cancel_timers()


def test_ten_thousand_pending_paths_use_one_worker(handler, monkeypatch):
    handler.debounce_interval = 600
    original_start = threading.Thread.start
    started = []

    def start(thread):
        started.append(thread)
        # Stop a regressed implementation before it exhausts the test host.
        assert len(started) < 5, "watcher allocated a thread per filesystem event"
        original_start(thread)

    monkeypatch.setattr(threading.Thread, "start", start)
    for i in range(10_000):
        handler._debounce(f"{i}.py", lambda: None)
    for _ in range(10_000):
        handler._debounce("0.py", lambda: None)

    assert len(started) == 1
    assert len(handler.timers) == 10_000
    handler.cancel_timers()
    assert not started[0].is_alive()
    assert handler.timers == {}


def test_burst_runs_every_path_on_the_same_thread(handler):
    handler.debounce_interval = 0.05
    seen = []
    threads = set()
    finished = threading.Event()

    def action(i):
        seen.append(i)
        threads.add(threading.get_ident())
        if len(seen) == 1000:
            finished.set()

    for i in range(1000):
        handler._debounce(f"{i}.py", lambda i=i: action(i))
    assert finished.wait(10)
    assert sorted(seen) == list(range(1000))
    assert len(threads) == 1


def test_rescheduled_ready_path_does_not_run_stale_action(handler):
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    seen = []

    def first():
        started.set()
        assert release.wait(5)

    handler._debounce("a.py", first)
    handler._debounce("b.py", lambda: seen.append("stale"))
    try:
        assert started.wait(5)
        handler._debounce("b.py", lambda: (seen.append("latest"), finished.set()))
    finally:
        release.set()
    assert finished.wait(5)
    assert seen == ["latest"]


def test_action_failure_does_not_kill_the_worker(handler):
    finished = threading.Event()

    def broken():
        raise RuntimeError("failed update")

    handler._debounce("bad.py", broken)
    handler._debounce("good.py", finished.set)
    assert finished.wait(5)
