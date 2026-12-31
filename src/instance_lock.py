"""Single-instance guard so two app launches cannot exhaust camera sessions.

Windows uses a named mutex (machine-wide, auto-released on process death);
other platforms use an ``fcntl`` byte lock on a lock file. The guard is
never taken at import time — only the CLI entry path acquires it.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from types import TracebackType
from typing import Optional

DEFAULT_LOCK_NAME = "LiteObjectRTSPProcessingSingleInstance"
_ERROR_ALREADY_EXISTS = 183


class AlreadyRunningError(RuntimeError):
    """Raised when another instance already holds the lock."""

    def __init__(self, pid: Optional[int] = None):
        self.pid = pid
        hint = f" (PID {pid})" if pid else ""
        super().__init__(
            f"RTSP Processing is already running{hint}; "
            "stop the first instance before starting another.")


class SingleInstanceLock:
    """Context manager holding an OS-level single-instance lock."""

    def __init__(self, name: str = DEFAULT_LOCK_NAME):
        self.name = name
        self._handle = None
        self._file = None
        self._mutex = None
        self.pid: Optional[int] = None

    def acquire(self) -> "SingleInstanceLock":
        """Acquire the lock or raise :class:`AlreadyRunningError`."""
        if os.name == "nt":  # pragma: no cover - exercised on Windows host
            self._acquire_windows()
        else:  # pragma: no cover - non-Windows fallback
            self._acquire_posix()
        return self

    def release(self) -> None:
        """Release the lock; safe to call more than once."""
        if self._mutex is not None:  # pragma: no cover - Windows host path
            import ctypes

            ctypes.windll.kernel32.CloseHandle(self._mutex)
            self._mutex = None
        if self._file is not None:
            try:
                path = self._file.name
                self._file.seek(0)
                self._file.truncate(0)
                self._file.flush()
            except (OSError, ValueError):  # pragma: no cover - best effort
                pass
            self._file.close()
            self._file = None
            try:
                Path(path).unlink(missing_ok=True)
            except OSError:  # pragma: no cover - best effort cleanup
                pass
        self.pid = None

    def _acquire_windows(self) -> None:  # pragma: no cover - Windows host path
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.CreateMutexW.argtypes = [
            wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.GetLastError.restype = wintypes.DWORD
        handle = kernel32.CreateMutexW(None, False, f"Global\\{self.name}")
        if not handle:
            raise OSError(ctypes.get_last_error(), "CreateMutexW failed")
        if kernel32.GetLastError() == _ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            raise AlreadyRunningError(self._read_pid_file())
        self._mutex = handle
        self.pid = os.getpid()
        self._write_pid_file()

    def _acquire_posix(self) -> None:  # pragma: no cover - non-Windows fallback
        import fcntl

        path = Path(tempfile.gettempdir()) / f"{self.name}.lock"
        handle = path.open("a+")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            try:
                handle.seek(0)
                pid_text = handle.read().strip()
                pid = int(pid_text) if pid_text.isdigit() else None
            except (OSError, ValueError):
                pid = None
            handle.close()
            raise AlreadyRunningError(pid) from None
        self._file = handle
        self.pid = os.getpid()
        handle.seek(0)
        handle.truncate(0)
        handle.write(str(self.pid))
        handle.flush()

    def _lock_file_path(self) -> Path:
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in self.name)
        return Path(tempfile.gettempdir()) / f"{safe}.pid"

    def _write_pid_file(self) -> None:
        try:
            self._lock_file_path().write_text(str(os.getpid()), encoding="utf-8")
        except OSError:  # pragma: no cover - PID is informational only
            pass

    def _read_pid_file(self) -> Optional[int]:
        try:
            text = self._lock_file_path().read_text(encoding="utf-8").strip()
            return int(text) if text.isdigit() else None
        except (OSError, ValueError):
            return None

    def __enter__(self) -> "SingleInstanceLock":
        return self.acquire()

    def __exit__(self, exc_type: Optional[type[BaseException]],
                 exc: Optional[BaseException],
                 tb: Optional[TracebackType]) -> None:
        self.release()
