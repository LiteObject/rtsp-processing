"""
config.py

Centralized configuration management for the RTSP processing system.
Loads and validates environment variables and provides a config object.
"""
import os
from dotenv import load_dotenv

load_dotenv()

# Environment values that failed to parse; reported by Config.validation_errors().
_PARSE_ERRORS: list[str] = []


def _env_str(name: str, default: str | None = None) -> str | None:
    """Return a stripped environment value, treating blank as unset."""
    value = (os.getenv(name) or "").strip()
    return value or default


def _env_int(name: str, default: int) -> int:
    """Return an integer environment value, recording malformed input."""
    raw = _env_str(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        _PARSE_ERRORS.append(f"{name} must be an integer (got {raw!r})")
        return default


def _env_float(name: str, default: float) -> float:
    """Return a float environment value, recording malformed input."""
    raw = _env_str(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError:
        _PARSE_ERRORS.append(f"{name} must be a number (got {raw!r})")
        return default


class Config:
    """
    Configuration object for the RTSP processing system.
    Loads values from environment variables and provides defaults/validation.
    """
    # RTSP Settings
    RTSP_URL = _env_str("RTSP_URL")
    CAPTURE_INTERVAL = _env_int("CAPTURE_INTERVAL", 10)

    # Notification Settings
    NOTIFICATION_TARGET = (
        _env_str("NOTIFICATION_TARGET", "both") or "both").strip().lower()
    GOOGLE_DEVICE_IP = _env_str("GOOGLE_DEVICE_IP")
    GOOGLE_DEVICE_NAME = _env_str("GOOGLE_DEVICE_NAME", "Kitchen display")
    BROADCAST_VOLUME = _env_float("BROADCAST_VOLUME", 1.0)

    # LLM Settings
    OPENAI_API_KEY = _env_str("OPENAI_API_KEY")
    DEFAULT_LLM_PROVIDER = (
        _env_str("LLM_PROVIDER", "openai") or "openai").strip().lower()
    # None means "use the provider default" from llm_factory (LLM-11).
    DEFAULT_LLM_MODEL = _env_str("LLM_MODEL")
    LLM_TEMPERATURE = _env_float("LLM_TEMPERATURE", 0.1)
    OLLAMA_HOST = (_env_str("OLLAMA_HOST", "http://localhost:11434")
                   or "").rstrip("/")

    # Storage Settings
    IMAGES_DIR = _env_str("IMAGES_DIR", "images")
    MAX_IMAGES = _env_int("MAX_IMAGES", 100)
    MAX_CONCURRENT_TASKS = _env_int("MAX_CONCURRENT_TASKS", 5)
    BROADCAST_MESSAGE_TEMPLATE = _env_str(
        "BROADCAST_MESSAGE_TEMPLATE", "Person detected: {desc}")
    YOLO_MODEL_PATH = _env_str("YOLO_MODEL_PATH", "yolov8n.pt")

    # Timeout and Retry Settings
    RTSP_TIMEOUT = _env_int("RTSP_TIMEOUT", 10)
    LLM_TIMEOUT = _env_int("LLM_TIMEOUT", 30)
    CHROMECAST_TIMEOUT = _env_int("CHROMECAST_TIMEOUT", 15)
    MAX_RETRIES = _env_int("MAX_RETRIES", 3)
    RETRY_DELAY = _env_float("RETRY_DELAY", 1.0)

    # Magic Numbers
    CV_BUFFER_SIZE = 1
    SLEEP_INTERVAL = 1
    TIMEOUT_MULTIPLIER = 1000

    # Security Settings
    MAX_IMAGE_SIZE = _env_int("MAX_IMAGE_SIZE", 10 * 1024 * 1024)  # 10MB
    ALLOWED_IMAGE_EXTENSIONS = (
        '.jpg', '.jpeg', '.png', '.bmp', '.tiff', '.webp')

    # Logging Settings
    LOG_DIR = _env_str("LOG_DIR", "logs")
    LOG_MAX_BYTES = _env_int("LOG_MAX_BYTES", 10 * 1024 * 1024)  # 10MB
    LOG_BACKUP_COUNT = _env_int("LOG_BACKUP_COUNT", 5)

    @classmethod
    def validation_errors(cls) -> list[str]:
        """Return every configuration problem as a list of messages."""
        errors: list[str] = list(_PARSE_ERRORS)

        if not cls.RTSP_URL:
            errors.append("RTSP_URL is required")
        elif not cls.RTSP_URL.startswith(("rtsp://", "http://", "https://")):
            errors.append(
                "RTSP_URL must start with rtsp://, http://, or https://")

        target = (cls.NOTIFICATION_TARGET or "").strip().lower()
        if target not in {"local_speaker", "google_hub", "both"}:
            errors.append(
                "NOTIFICATION_TARGET must be one of: local_speaker, google_hub, both")
        elif target in {"google_hub", "both"} and not cls.GOOGLE_DEVICE_IP:
            errors.append(
                "GOOGLE_DEVICE_IP is required when NOTIFICATION_TARGET is google_hub or both")

        provider = (cls.DEFAULT_LLM_PROVIDER or "").strip().lower()
        if provider not in {"openai", "ollama"}:
            errors.append("LLM_PROVIDER must be one of: openai, ollama")
        elif provider == "openai" and not cls.OPENAI_API_KEY:
            errors.append(
                "OPENAI_API_KEY is required when LLM_PROVIDER=openai")
        elif provider == "ollama" and not cls.OLLAMA_HOST:
            errors.append("OLLAMA_HOST must be set when LLM_PROVIDER=ollama")

        # Numeric range validation
        if not 0.0 <= cls.BROADCAST_VOLUME <= 1.0:
            errors.append("BROADCAST_VOLUME must be between 0.0 and 1.0")

        if not 0.0 <= cls.LLM_TEMPERATURE <= 2.0:
            errors.append("LLM_TEMPERATURE must be between 0.0 and 2.0")

        if cls.CAPTURE_INTERVAL <= 0:
            errors.append("CAPTURE_INTERVAL must be positive")

        if cls.MAX_IMAGES <= 0:
            errors.append("MAX_IMAGES must be positive")

        if cls.MAX_CONCURRENT_TASKS < 1:
            errors.append("MAX_CONCURRENT_TASKS must be at least 1")

        if cls.LLM_TIMEOUT <= 0:
            errors.append("LLM_TIMEOUT must be positive")

        if cls.MAX_RETRIES < 1:
            errors.append("MAX_RETRIES must be at least 1")

        if cls.RETRY_DELAY < 0:
            errors.append("RETRY_DELAY must be non-negative")

        # YOLO weights are not validated here: Ultralytics downloads known model
        # names on first use, and a bad path is reported by the loader.
        return errors

    @classmethod
    def validate(cls) -> None:
        """Raise ValueError with a single-line summary of all problems."""
        errors = cls.validation_errors()
        if errors:
            raise ValueError("; ".join(errors))
