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


@pytest.fixture(autouse=True)
def reset_vision_breakers():
    """Keep module-level circuit breakers from leaking between tests."""
    from src import image_analysis

    image_analysis._BREAKERS.clear()
    yield
    image_analysis._BREAKERS.clear()


@pytest.fixture
def configured(monkeypatch, tmp_path):
    """Provide a valid configuration whose storage lives in tmp_path."""
    values = {
        "CAMERAS": None,
        "RTSP_URL": "rtsp://camera.local/stream",
        "_BROADCAST_TEMPLATE_ENV": None,
        "CAPTURE_INTERVAL": 1,
        "NOTIFICATION_TARGET": "local_speaker",
        "RUNTIME_SETTINGS_PATH": str(tmp_path / "runtime_settings.json"),
        "GOOGLE_DEVICE_IP": None,
        "GOOGLE_DEVICE_NAME": "Test display",
        "BROADCAST_VOLUME": 0.5,
        "SPEECH_RATE": 2.0,
        "CAST_AUDIO_SOURCE": "google_tts",
        "CAST_AUDIO_HOST": None,
        "OPENAI_API_KEY": "sk-test",
        "DEEPSEEK_API_KEY": None,
        "DEFAULT_LLM_PROVIDER": "openai",
        "VISION_PROVIDER": "openai",
        "VISION_FALLBACK_PROVIDER": "none",
        "OPENAI_MODEL": "gpt-4o-mini",
        "OLLAMA_MODEL": "llama3.2-vision",
        "MUSE_API_KEY": None,
        "MUSE_MODEL": "muse-ember-1.1",
        "MUSE_BASE_URL": "https://api.meta.ai",
        "MUSE_IMAGE_DETAIL": "low",
        "DEEPSEEK_MODEL": "deepseek-flash",
        "DEEPSEEK_THINKING": "disabled",
        "DEEPSEEK_IMAGE_DETAIL": "low",
        "DEFAULT_LLM_MODEL": None,
        "LLM_TEMPERATURE": 0.1,
        "OLLAMA_HOST": "http://localhost:11434",
        "IMAGES_DIR": str(tmp_path / "images"),
        "MAX_IMAGES": 5,
        "MAX_CONCURRENT_TASKS": 3,
        "MAX_IMAGE_BYTES": 2 * 1024 * 1024,
        "JPEG_QUALITY": 85,
        "CAPTURE_MAX_WIDTH": 640,
        "YOLO_MODEL_PATH": "yolov8n.pt",
        "YOLO_CONF": 0.25,
        "YOLO_IOU": 0.5,
        "YOLO_IMGSZ": 640,
        "YOLO_MAX_DET": 20,
        "YOLO_MIN_BOX_HEIGHT": 0.03,
        "YOLO_ROI": "",
        "YOLO_ROI_ANNOUNCE_ONLY": False,
        "YOLO_MIN_HITS": 1,
        "YOLO_HIT_WINDOW": 3,
        "MOTION_BURST_FRAMES": 4,
        "MOTION_BURST_INTERVAL": 0.4,
        "MOTION_MIN_CHANGE": 0.08,
        "MOTION_DOOR_ROI": "",
        "YOLO_ANIMAL_CLASSES_RAW": None,
        "LLM_TIMEOUT": 5,
        "MAX_RETRIES": 1,
        "RETRY_DELAY": 0.0,
        "DESCRIPTION_MAX_CHARS": 120,
        "VISION_MAX_TOKENS": 200,
        "ANALYSIS_COOLDOWN_SECONDS": 0.0,
        "MAX_ANALYSES_PER_HOUR": 60,
        "EVENTS_RETENTION_DAYS": 30,
        "EVENTS_MAX_ROWS": 1000,
        "DASHBOARD_ACCESS_TOKEN": None,
    }
    for name, value in values.items():
        monkeypatch.setattr(Config, name, value)
    return Config
