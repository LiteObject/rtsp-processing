"""Single-instance lock: conflict refusal, release, and app entry behavior."""

import sys

import pytest

from src import app as app_module
from src.instance_lock import AlreadyRunningError, SingleInstanceLock


def _unique_name() -> str:
    import uuid

    return f"RTSPTestLock{uuid.uuid4().hex[:12]}"


def test_second_acquire_same_name_is_refused():
    name = _unique_name()
    first = SingleInstanceLock(name).acquire()
    try:
        with pytest.raises(AlreadyRunningError):
            SingleInstanceLock(name).acquire()
    finally:
        first.release()


def test_reacquire_after_release_succeeds():
    name = _unique_name()
    SingleInstanceLock(name).acquire().release()
    lock = SingleInstanceLock(name).acquire()
    try:
        assert lock.pid
    finally:
        lock.release()


def test_context_manager_releases_on_exit():
    name = _unique_name()
    with SingleInstanceLock(name):
        with pytest.raises(AlreadyRunningError):
            SingleInstanceLock(name).acquire()
    with SingleInstanceLock(name):
        pass


def test_different_names_do_not_conflict():
    first = SingleInstanceLock(_unique_name()).acquire()
    second = SingleInstanceLock(_unique_name()).acquire()
    try:
        assert first.pid and second.pid
    finally:
        first.release()
        second.release()


def test_main_exits_2_before_launch_when_lock_held(monkeypatch):
    calls = {"dashboard": 0, "pipeline": 0}

    monkeypatch.setattr(
        app_module, "launch_dashboard",
        lambda: calls.__setitem__("dashboard", calls["dashboard"] + 1))
    monkeypatch.setattr(
        app_module, "run_with_dashboard",
        lambda: calls.__setitem__("pipeline", calls["pipeline"] + 1))
    monkeypatch.setattr(sys, "argv", ["app", "--with-ui"])

    class HeldLock:
        def acquire(self):
            raise AlreadyRunningError(4242)

        def release(self):  # pragma: no cover - must not be reached
            raise AssertionError("release called without acquire")

    monkeypatch.setattr(app_module, "SingleInstanceLock", lambda: HeldLock())

    with pytest.raises(SystemExit) as excinfo:
        app_module.main()

    assert excinfo.value.code == 2
    assert calls == {"dashboard": 0, "pipeline": 0}


def test_import_does_not_take_lock():
    # Importing the module (as tests do) must not hold the named mutex:
    # a fresh acquire with the default name succeeds immediately.
    with SingleInstanceLock():
        pass
