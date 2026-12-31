"""Unit tests for TTSService engine selection and fallback behavior.

These tests use fake engines, so they never touch audio devices or the network.
"""

import sys
import threading
import types
from pathlib import Path
from unittest.mock import patch

from src.tts_service import PyttsxEngine, TTSMethod, TTSService, unique_temp_path


class FakeEngine:
    """Minimal stand-in for a TTSEngine."""

    def __init__(self, available: bool = True, output: str | None = "/tmp/fake.wav"):
        self._available = available
        self._output = output

    def is_available(self) -> bool:
        return self._available

    def generate_audio(self, text: str, speed: float = 1.0, **kwargs):
        return self._output if self._available else None


def make_service(engines):
    """Build a TTSService without initializing real engines."""
    service = object.__new__(TTSService)
    service.engines = engines
    return service


def test_unknown_method_returns_none():
    service = make_service({})
    assert service.generate("hello", method="not-a-method") is None


def test_auto_without_available_engines_returns_none():
    service = make_service({TTSMethod.PYTTSX3: FakeEngine(available=False)})
    assert service.generate("hello", method=TTSMethod.AUTO) is None


def test_generate_uses_selected_engine():
    service = make_service({TTSMethod.PYTTSX3: FakeEngine(output="/tmp/out.wav")})
    assert service.generate("hello", method=TTSMethod.PYTTSX3, speed=2.0) == "/tmp/out.wav"


def test_get_available_methods_filters_unavailable_engines():
    service = make_service({
        TTSMethod.PYTTSX3: FakeEngine(available=True),
        TTSMethod.GTTS: FakeEngine(available=False),
    })
    assert service.get_available_methods() == [TTSMethod.PYTTSX3]


def test_best_method_prefers_pyttsx3_on_windows():
    service = make_service({
        TTSMethod.PYTTSX3: FakeEngine(available=True),
        TTSMethod.GTTS: FakeEngine(available=True),
    })
    with patch("src.tts_service.platform.system", return_value="Windows"):
        assert service.get_best_method() is TTSMethod.PYTTSX3


def test_best_method_prefers_gtts_on_linux():
    service = make_service({
        TTSMethod.PYTTSX3: FakeEngine(available=True),
        TTSMethod.GTTS: FakeEngine(available=True),
    })
    with patch("src.tts_service.platform.system", return_value="Linux"):
        assert service.get_best_method() is TTSMethod.GTTS


def test_unique_temp_path_reserves_distinct_files():
    first = unique_temp_path(".wav")
    second = unique_temp_path(".wav")
    try:
        assert first != second
        assert Path(first).exists()
        assert Path(first).stat().st_size == 0
    finally:
        for path in (first, second):
            Path(path).unlink(missing_ok=True)


def test_pyttsx_engine_uses_one_engine_per_thread(monkeypatch):
    created = []
    outputs = []
    errors = []

    class FakePyttsxEngine:
        def __init__(self):
            created.append(self)

        def setProperty(self, *_args):
            pass

        def getProperty(self, _name):
            return []

        def save_to_file(self, _text, path):
            Path(path).write_bytes(b"audio")

        def runAndWait(self):
            pass

    fake_module = types.SimpleNamespace(init=lambda: FakePyttsxEngine())
    monkeypatch.setitem(sys.modules, "pyttsx3", fake_module)

    engine = PyttsxEngine()

    def work():
        try:
            outputs.append(engine.generate_audio("hello"))
        except Exception as exc:  # pragma: no cover - failure diagnostics
            errors.append(exc)

    workers = [threading.Thread(target=work) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=10)

    try:
        assert errors == []
        assert engine.is_available() is True
        # One engine for the availability probe, then one per worker thread.
        assert len(created) == 3
        assert all(path and Path(path).exists() for path in outputs)
    finally:
        for path in outputs:
            if path:
                Path(path).unlink(missing_ok=True)
