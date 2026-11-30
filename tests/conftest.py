"""Shared pytest fixtures for the RTSP processing test-suite."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.config import Config  # noqa: E402  (path setup must run first)


@pytest.fixture
def anyio_backend():
    """Run anyio tests on asyncio only; trio is not a dependency."""
    return "asyncio"


@pytest.fixture
def configured(monkeypatch, tmp_path):
    """Provide a valid configuration whose storage lives in tmp_path."""
    values = {
        "RTSP_URL": "rtsp://camera.local/stream",
        "CAPTURE_INTERVAL": 1,
        "NOTIFICATION_TARGET": "local_speaker",
        "GOOGLE_DEVICE_IP": None,
        "GOOGLE_DEVICE_NAME": "Test display",
        "BROADCAST_VOLUME": 0.5,
        "OPENAI_API_KEY": "sk-test",
        "DEFAULT_LLM_PROVIDER": "openai",
        "DEFAULT_LLM_MODEL": None,
        "LLM_TEMPERATURE": 0.1,
        "OLLAMA_HOST": "http://localhost:11434",
        "IMAGES_DIR": str(tmp_path / "images"),
        "MAX_IMAGES": 5,
        "LLM_TIMEOUT": 5,
        "MAX_RETRIES": 1,
        "RETRY_DELAY": 0.0,
    }
    for name, value in values.items():
        monkeypatch.setattr(Config, name, value)
    return Config
