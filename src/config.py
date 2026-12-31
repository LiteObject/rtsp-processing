"""
config.py

Centralized configuration management for the RTSP processing system.
Loads and validates environment variables and provides a config object.
"""
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

# Environment values that failed to parse; reported by Config.validation_errors().
_PARSE_ERRORS: list[str] = []


def _env_str(name: str, default: str) -> str:
    """Return a stripped environment value, falling back to ``default``."""
    value = (os.getenv(name) or "").strip()
    return value or default


def _env_optional_str(name: str) -> str | None:
    """Return a stripped environment value, or None when unset or blank."""
    value = (os.getenv(name) or "").strip()
    return value or None


def _env_int(name: str, default: int) -> int:
    """Return an integer environment value, recording malformed input."""
    raw = _env_optional_str(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        _PARSE_ERRORS.append(f"{name} must be an integer (got {raw!r})")
        return default


def _env_float(name: str, default: float) -> float:
    """Return a float environment value, recording malformed input."""
    raw = _env_optional_str(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError:
        _PARSE_ERRORS.append(f"{name} must be a number (got {raw!r})")
        return default


def _env_flag(name: str, default: bool) -> bool:
    """Return a boolean environment flag; blank or unknown values use default."""
    raw = _env_optional_str(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


_STREAM_SCHEMES = ("rtsp://", "http://", "https://")
_CAMERA_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
DEFAULT_SINGLE_CAMERA_NAME = "default"
DEFAULT_MESSAGE_TEMPLATE = "Person detected: {desc}"
# Only applied when the template is still the built-in default.
MULTI_CAMERA_MESSAGE_TEMPLATE = "Person detected at {camera}: {desc}"
# COCO animal classes the single YOLO pass may report for the dot-only
# Live alert (class id -> name). Persons (0) are always included.
YOLO_ANIMAL_CLASS_IDS = {
    14: "bird",
    15: "cat",
    16: "dog",
    17: "horse",
    18: "sheep",
    19: "cow",
    20: "elephant",
    21: "bear",
    22: "zebra",
    23: "giraffe",
}
YOLO_ANIMAL_NAMES = frozenset(YOLO_ANIMAL_CLASS_IDS.values())
YOLO_DEFAULT_ANIMAL_CLASSES = ",".join(YOLO_ANIMAL_CLASS_IDS.values())


def parse_yolo_animal_classes(
    raw: str | None,
) -> tuple[tuple[str, ...], list[str]]:
    """Parse YOLO_ANIMAL_CLASSES into validated animal names.

    ``None`` (unset) yields the default set; a blank string disables
    animals. Unknown names are reported as errors and excluded.
    """
    if raw is None:
        return tuple(YOLO_ANIMAL_CLASS_IDS.values()), []
    names: list[str] = []
    errors: list[str] = []
    for chunk in raw.split(","):
        name = chunk.strip().casefold()
        if not name:
            continue
        if name == "person":
            continue
        if name not in YOLO_ANIMAL_NAMES:
            errors.append(
                f"YOLO_ANIMAL_CLASSES contains unknown animal {name!r}")
            continue
        if name not in names:
            names.append(name)
    return tuple(names), errors


@dataclass(frozen=True)
class CameraSource:
    """One configured stream: a folder-safe name and its URL.

    ``preview_url`` optionally points the dashboard's Live page at a sharper
    stream (usually the main stream) while detection keeps the lighter one.
    """

    name: str
    url: str
    preview_url: str | None = None


def parse_camera_sources(
    raw: str | None, fallback_url: str | None = None
) -> tuple[list[CameraSource], list[str]]:
    """Parse the ``CAMERAS`` JSON, falling back to a single ``RTSP_URL``.

    Returns ``(sources, errors)``; sources is empty whenever errors is non-empty.
    """
    if not raw:
        if not fallback_url:
            return [], []
        if not fallback_url.startswith(_STREAM_SCHEMES):
            return [], [
                "RTSP_URL must start with rtsp://, http://, or https://"]
        return [CameraSource(DEFAULT_SINGLE_CAMERA_NAME, fallback_url)], []

    try:
        entries = json.loads(raw)
    except json.JSONDecodeError as exc:
        return [], [f"CAMERAS must be valid JSON ({exc.msg})"]
    if not isinstance(entries, list):
        return [], ['CAMERAS must be a JSON list of {"name", "url"} objects']
    if not entries:
        return [], ["CAMERAS must contain at least one camera"]

    sources: list[CameraSource] = []
    errors: list[str] = []
    seen: set[str] = set()
    for index, entry in enumerate(entries):
        label = f"CAMERAS[{index}]"
        if not isinstance(entry, dict):
            errors.append(f'{label} must be an object with "name" and "url"')
            continue
        name = entry.get("name")
        url = entry.get("url")
        if not isinstance(name, str) or not name.strip():
            errors.append(f"{label}.name is required")
            continue
        name = name.strip()
        if not _CAMERA_NAME_PATTERN.match(name):
            errors.append(
                f"{label}.name {name!r} must use letters, digits, '.', '_' or '-'")
            continue
        if name.casefold() in seen:
            errors.append(f"{label}.name {name!r} is duplicated")
            continue
        if not isinstance(url, str) or not url.strip():
            errors.append(f"{label}.url is required")
            continue
        url = url.strip()
        if not url.startswith(_STREAM_SCHEMES):
            errors.append(
                f"{label}.url must start with rtsp://, http://, or https://")
            continue
        preview_url = entry.get("preview_url")
        if preview_url is not None:
            if not isinstance(preview_url, str) or not preview_url.strip():
                errors.append(
                    f"{label}.preview_url must be a non-empty string")
                continue
            preview_url = preview_url.strip()
            if not preview_url.startswith(_STREAM_SCHEMES):
                errors.append(
                    f"{label}.preview_url must start with rtsp://, "
                    "http://, or https://")
                continue
        seen.add(name.casefold())
        sources.append(CameraSource(name, url, preview_url))

    if errors:
        return [], errors
    return sources, []


class Config:
    """
    Configuration object for the RTSP processing system.
    Loads values from environment variables and provides defaults/validation.
    """
    # RTSP Settings
    # CAMERAS is a JSON list of {"name", "url"} objects; an optional
    # "preview_url" feeds the dashboard's Live page while "url" keeps feeding
    # detection. RTSP_URL remains the single-camera fallback.
    CAMERAS = _env_optional_str("CAMERAS")
    RTSP_URL = _env_optional_str("RTSP_URL")
    CAPTURE_INTERVAL = _env_int("CAPTURE_INTERVAL", 10)

    # Notification Settings
    NOTIFICATION_TARGET = _env_str("NOTIFICATION_TARGET", "both").lower()
    # Mutable switches the dashboard writes; see runtime_settings.py.
    RUNTIME_SETTINGS_PATH = _env_str(
        "RUNTIME_SETTINGS_PATH",
        str(Path(__file__).resolve().parents[1] / "runtime_settings.json"))
    GOOGLE_DEVICE_IP = _env_optional_str("GOOGLE_DEVICE_IP")
    GOOGLE_DEVICE_NAME = _env_str("GOOGLE_DEVICE_NAME", "Kitchen display")
    BROADCAST_VOLUME = _env_float("BROADCAST_VOLUME", 1.0)
    SPEECH_RATE = _env_float("SPEECH_RATE", 2.0)
    # google_tts (default) or local (synthesize here and serve over the LAN)
    CAST_AUDIO_SOURCE = _env_str("CAST_AUDIO_SOURCE", "google_tts").lower()
    CAST_AUDIO_HOST = _env_optional_str("CAST_AUDIO_HOST")
    # Reuse the Cast socket between announcements instead of exiting each time.
    CAST_KEEP_CONNECTION = _env_flag("CAST_KEEP_CONNECTION", False)
    CAST_CONNECTION_TTL = _env_int("CAST_CONNECTION_TTL", 300)
    CAST_CONNECT_RETRIES = _env_int("CAST_CONNECT_RETRIES", 1)

    # LLM Settings
    OPENAI_API_KEY = _env_optional_str("OPENAI_API_KEY")
    # Legacy alias; VISION_PROVIDER is authoritative (DPS-14).
    _LLM_PROVIDER_ALIAS = _env_optional_str("LLM_PROVIDER")
    _VISION_PROVIDER_ENV = _env_optional_str("VISION_PROVIDER")
    DEFAULT_LLM_PROVIDER = (
        _VISION_PROVIDER_ENV or _LLM_PROVIDER_ALIAS or "openai").lower()
    VISION_PROVIDER = DEFAULT_LLM_PROVIDER
    _VISION_FALLBACK_ENV = _env_optional_str("VISION_FALLBACK_PROVIDER")
    VISION_FALLBACK_PROVIDER = (
        _VISION_FALLBACK_ENV.lower() if _VISION_FALLBACK_ENV else "none")
    # None means "use the provider default" from llm_factory (LLM-11).
    _LLM_MODEL_ALIAS = _env_optional_str("LLM_MODEL")
    DEFAULT_LLM_MODEL = _LLM_MODEL_ALIAS
    OPENAI_MODEL = _env_str(
        "OPENAI_MODEL", _LLM_MODEL_ALIAS or "gpt-4o-mini")
    LLM_TEMPERATURE = _env_float("LLM_TEMPERATURE", 0.1)
    OLLAMA_HOST = _env_str(
        "OLLAMA_HOST", "http://localhost:11434").rstrip("/")
    OLLAMA_MODEL = _env_str("OLLAMA_MODEL", "llama3.2-vision")

    # DeepSeek vision settings (DPS-01..03)
    DEEPSEEK_API_KEY = _env_optional_str("DEEPSEEK_API_KEY")
    DEEPSEEK_MODEL = _env_str("DEEPSEEK_MODEL", "deepseek-flash")
    DEEPSEEK_BASE_URL = _env_str(
        "DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
    DEEPSEEK_THINKING = _env_str("DEEPSEEK_THINKING", "disabled").lower()
    DEEPSEEK_REASONING_EFFORT = _env_str(
        "DEEPSEEK_REASONING_EFFORT", "low").lower()
    DEEPSEEK_IMAGE_DETAIL = _env_str("DEEPSEEK_IMAGE_DETAIL", "low").lower()

    # Muse (Meta) vision settings; OpenAI-compatible chat completions.
    MUSE_API_KEY = _env_optional_str("MUSE_API_KEY")
    MUSE_MODEL = _env_str("MUSE_MODEL", "muse-ember-1.1")
    MUSE_BASE_URL = _env_str(
        "MUSE_BASE_URL", "https://api.meta.ai").rstrip("/")
    MUSE_IMAGE_DETAIL = _env_str("MUSE_IMAGE_DETAIL", "low").lower()
    # Muse Ember budgets reasoning tokens inside max_tokens: a 200-token
    # cap is spent entirely on reasoning and returns empty content
    # (finish_reason=length). The floor below guarantees room to reason
    # AND answer; retries escalate further before giving up.
    MUSE_MIN_MAX_TOKENS = _env_int("MUSE_MIN_MAX_TOKENS", 1500)
    VISION_MAX_TOKENS = _env_int("VISION_MAX_TOKENS", 200)
    DESCRIPTION_MAX_CHARS = _env_int("DESCRIPTION_MAX_CHARS", 120)

    # Cost and spam controls (DPS-12)
    ANALYSIS_COOLDOWN_SECONDS = _env_float("ANALYSIS_COOLDOWN_SECONDS", 60.0)
    MAX_ANALYSES_PER_HOUR = _env_int("MAX_ANALYSES_PER_HOUR", 60)
    # 0 disables the budget; prices are optional and used for cost estimates.
    DAILY_TOKEN_BUDGET = _env_int("DAILY_TOKEN_BUDGET", 0)
    VISION_INPUT_PRICE_PER_M = _env_float("VISION_INPUT_PRICE_PER_M", 0.0)
    VISION_OUTPUT_PRICE_PER_M = _env_float("VISION_OUTPUT_PRICE_PER_M", 0.0)

    # Storage Settings
    IMAGES_DIR = _env_str("IMAGES_DIR", "images")
    MAX_IMAGES = _env_int("MAX_IMAGES", 100)
    MAX_CONCURRENT_TASKS = _env_int("MAX_CONCURRENT_TASKS", 5)
    MAX_IMAGE_BYTES = _env_int("MAX_IMAGE_BYTES", 500 * 1024 * 1024)
    JPEG_QUALITY = _env_int("JPEG_QUALITY", 90)
    CAPTURE_MAX_WIDTH = _env_int("CAPTURE_MAX_WIDTH", 1280)
    # True when the template is the built-in default, so multi-camera defaults
    # can add the camera name without overriding an explicit setting.
    _BROADCAST_TEMPLATE_ENV = _env_optional_str("BROADCAST_MESSAGE_TEMPLATE")
    BROADCAST_MESSAGE_TEMPLATE = (
        _BROADCAST_TEMPLATE_ENV or DEFAULT_MESSAGE_TEMPLATE)
    YOLO_MODEL_PATH = _env_str("YOLO_MODEL_PATH", "yolov8n.pt")

    # Person gate. YOLO is the recall stage: the vision model confirms people
    # afterwards, and frames from real captures show the nearest subject score
    # as low as 0.28, so the confidence stays at the Ultralytics default.
    # Precision comes from geometry (YOLO_MIN_BOX_HEIGHT, YOLO_ROI) instead.
    YOLO_CONF = _env_float("YOLO_CONF", 0.25)
    YOLO_IOU = _env_float("YOLO_IOU", 0.5)
    YOLO_IMGSZ = _env_int("YOLO_IMGSZ", 640)
    YOLO_MAX_DET = _env_int("YOLO_MAX_DET", 20)
    # Minimum person box height as a fraction of the frame height; this is a
    # noise floor, not a distance filter.
    YOLO_MIN_BOX_HEIGHT = _env_float("YOLO_MIN_BOX_HEIGHT", 0.03)
    # Normalized polygon "x1,y1;x2,y2;..."; empty means the whole frame.
    YOLO_ROI = _env_str("YOLO_ROI", "")
    # When true, YOLO_ROI only decides whether to announce: people outside it
    # are still captured and analysed, but stay silent.
    YOLO_ROI_ANNOUNCE_ONLY = _env_flag("YOLO_ROI_ANNOUNCE_ONLY", False)
    # Require a hit in N of the last M frames; 1 announces the first hit.
    YOLO_MIN_HITS = _env_int("YOLO_MIN_HITS", 1)
    YOLO_HIT_WINDOW = _env_int("YOLO_HIT_WINDOW", 3)
    # COCO animal classes detected in the same single YOLO pass for the
    # dot-only Live alert. Comma-separated names; blank disables animals.
    # Unset uses the default (all COCO animals). ``_env_optional_str`` maps
    # both unset and blank to None, so blank-vs-unset is resolved by also
    # checking the raw environment: an explicitly present blank disables.
    _YOLO_ANIMAL_ENV_PRESENT = "YOLO_ANIMAL_CLASSES" in os.environ
    YOLO_ANIMAL_CLASSES_RAW: str | None = (
        (os.getenv("YOLO_ANIMAL_CLASSES") or "").strip()
        if _YOLO_ANIMAL_ENV_PRESENT else None
    )
    YOLO_ANIMAL_CLASSES = YOLO_ANIMAL_CLASSES_RAW or ""

    # Burst motion. CAPTURE_INTERVAL is too sparse to see walking direction, so
    # a detection can trigger this sub-second burst of extra YOLO passes. The
    # runtime settings switch (Settings page) decides whether it runs.
    MOTION_BURST_FRAMES = _env_int("MOTION_BURST_FRAMES", 4)
    MOTION_BURST_INTERVAL = _env_float("MOTION_BURST_INTERVAL", 0.4)
    # Relative box-height change across the burst that counts as movement.
    MOTION_MIN_CHANGE = _env_float("MOTION_MIN_CHANGE", 0.08)
    # Normalized polygon "x1,y1;x2,y2;..."; empty disables door wording.
    MOTION_DOOR_ROI = _env_str("MOTION_DOOR_ROI", "")

    # Event store settings (UIM-01/UIM-17)
    EVENT_STORE_PATH = _env_str("EVENT_STORE_PATH", "events.db")
    EVENTS_RETENTION_DAYS = _env_int("EVENTS_RETENTION_DAYS", 30)
    EVENTS_MAX_ROWS = _env_int("EVENTS_MAX_ROWS", 100000)

    # Dashboard settings
    DASHBOARD_ACCESS_TOKEN = _env_optional_str("DASHBOARD_ACCESS_TOKEN")

    # Timeout and Retry Settings
    RTSP_TIMEOUT = _env_int("RTSP_TIMEOUT", 10)
    LLM_TIMEOUT = _env_int("LLM_TIMEOUT", 30)
    CHROMECAST_TIMEOUT = _env_int("CHROMECAST_TIMEOUT", 15)
    MAX_RETRIES = _env_int("MAX_RETRIES", 3)
    RETRY_DELAY = _env_float("RETRY_DELAY", 1.0)

    # Magic Numbers
    CV_BUFFER_SIZE = 1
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
    def vision_model_for(cls, provider: str) -> str | None:
        """Return the configured model for a provider role."""
        if provider == "deepseek":
            return cls.DEEPSEEK_MODEL
        if provider == "muse":
            return cls.MUSE_MODEL
        if provider == "ollama":
            return cls.OLLAMA_MODEL
        return cls.OPENAI_MODEL

    @classmethod
    def camera_sources(cls) -> list[CameraSource]:
        """Return the configured cameras, or raise on a malformed CAMERAS."""
        sources, errors = parse_camera_sources(cls.CAMERAS, cls.RTSP_URL)
        if errors:
            raise ValueError("; ".join(errors))
        return sources

    @classmethod
    def message_template(cls) -> str:
        """Return the broadcast template, adding the camera name when useful."""
        template = cls.BROADCAST_MESSAGE_TEMPLATE
        if cls._BROADCAST_TEMPLATE_ENV or template != DEFAULT_MESSAGE_TEMPLATE:
            # Explicit templates are never rewritten, even when the configured
            # text happens to match the built-in default.
            return template
        try:
            cameras = cls.camera_sources()
        except ValueError:
            return template
        if len(cameras) > 1:
            return MULTI_CAMERA_MESSAGE_TEMPLATE
        return template

    @staticmethod
    def _is_writable(path: str) -> bool:
        """True when the directory exists (or can be created) and is writable."""
        candidate = os.path.abspath(path)
        while candidate and not os.path.exists(candidate):
            parent = os.path.dirname(candidate)
            if parent == candidate:
                break
            candidate = parent
        return os.path.isdir(candidate) and os.access(candidate, os.W_OK)

    @classmethod
    def validation_errors(cls) -> list[str]:
        """Return every configuration problem as a list of messages."""
        errors: list[str] = list(_PARSE_ERRORS)

        sources, camera_errors = parse_camera_sources(
            cls.CAMERAS, cls.RTSP_URL)
        errors.extend(camera_errors)
        if not sources and not camera_errors:
            errors.append("RTSP_URL is required when CAMERAS is not set")

        target = (cls.NOTIFICATION_TARGET or "").strip().lower()
        if target not in {"local_speaker", "google_hub", "both"}:
            errors.append(
                "NOTIFICATION_TARGET must be one of: local_speaker, google_hub, both")
        elif target in {"google_hub", "both"} and not cls.GOOGLE_DEVICE_IP:
            errors.append(
                "GOOGLE_DEVICE_IP is required when NOTIFICATION_TARGET is google_hub or both")

        if (cls._LLM_PROVIDER_ALIAS and cls._VISION_PROVIDER_ENV
                and cls._LLM_PROVIDER_ALIAS != cls._VISION_PROVIDER_ENV):
            errors.append(
                "LLM_PROVIDER and VISION_PROVIDER disagree; VISION_PROVIDER is authoritative, remove LLM_PROVIDER")

        valid_providers = {"openai", "ollama", "deepseek", "muse"}
        roles = [("VISION_PROVIDER", cls.VISION_PROVIDER)]
        if cls.VISION_FALLBACK_PROVIDER not in {"none", ""}:
            roles.append(
                ("VISION_FALLBACK_PROVIDER", cls.VISION_FALLBACK_PROVIDER))
        for role, provider in roles:
            provider = (provider or "").strip().lower()
            if provider not in valid_providers:
                errors.append(
                    f"{role} must be one of: openai, ollama, deepseek, muse")
                continue
            if provider == "openai" and not cls.OPENAI_API_KEY:
                errors.append(f"OPENAI_API_KEY is required when {role}=openai")
            elif provider == "deepseek" and not cls.DEEPSEEK_API_KEY:
                errors.append(
                    f"DEEPSEEK_API_KEY is required when {role}=deepseek")
            elif provider == "muse" and not cls.MUSE_API_KEY:
                errors.append(
                    f"MUSE_API_KEY is required when {role}=muse")
            elif provider == "ollama" and not cls.OLLAMA_HOST:
                errors.append(f"OLLAMA_HOST must be set when {role}=ollama")

            try:
                from .llm_factory import is_vision_capable
            except ImportError:  # pragma: no cover - optional dependency
                continue
            model = cls.vision_model_for(provider)
            if not is_vision_capable(provider, model):
                errors.append(
                    f"{role}={provider} uses model {model or 'default'!r}, which is not configured for vision")

        if cls.VISION_FALLBACK_PROVIDER not in {"none", "openai", "ollama", "deepseek", "muse"}:
            errors.append(
                "VISION_FALLBACK_PROVIDER must be one of: openai, ollama, deepseek, muse, none")

        if cls.DEEPSEEK_THINKING not in {"disabled", "enabled"}:
            errors.append("DEEPSEEK_THINKING must be disabled or enabled")
        if cls.DEEPSEEK_IMAGE_DETAIL not in {"low", "high", "original", "auto"}:
            errors.append(
                "DEEPSEEK_IMAGE_DETAIL must be low, high, original, or auto")
        if cls.MUSE_IMAGE_DETAIL not in {"low", "high", "original", "auto"}:
            errors.append(
                "MUSE_IMAGE_DETAIL must be low, high, original, or auto")
        if not 16 <= cls.DESCRIPTION_MAX_CHARS <= 500:
            errors.append("DESCRIPTION_MAX_CHARS must be between 16 and 500")
        if cls.VISION_MAX_TOKENS <= 0:
            errors.append("VISION_MAX_TOKENS must be positive")
        if cls.MUSE_MIN_MAX_TOKENS < 256:
            errors.append("MUSE_MIN_MAX_TOKENS must be at least 256")
        if cls.ANALYSIS_COOLDOWN_SECONDS < 0:
            errors.append("ANALYSIS_COOLDOWN_SECONDS must be non-negative")
        if cls.MAX_ANALYSES_PER_HOUR < 1:
            errors.append("MAX_ANALYSES_PER_HOUR must be at least 1")
        if not 1 <= cls.JPEG_QUALITY <= 100:
            errors.append("JPEG_QUALITY must be between 1 and 100")
        if cls.CAPTURE_MAX_WIDTH <= 0:
            errors.append("CAPTURE_MAX_WIDTH must be positive")
        if cls.MAX_IMAGE_BYTES <= 0:
            errors.append("MAX_IMAGE_BYTES must be positive")
        if cls.EVENTS_RETENTION_DAYS < 1:
            errors.append("EVENTS_RETENTION_DAYS must be at least 1")
        if cls.EVENTS_MAX_ROWS < 100:
            errors.append("EVENTS_MAX_ROWS must be at least 100")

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

        if cls.CAST_AUDIO_SOURCE not in {"google_tts", "local"}:
            errors.append("CAST_AUDIO_SOURCE must be google_tts or local")

        if cls.CAST_CONNECTION_TTL < 0:
            errors.append("CAST_CONNECTION_TTL must be non-negative")

        if cls.CAST_CONNECT_RETRIES < 0:
            errors.append("CAST_CONNECT_RETRIES must be non-negative")

        if cls.DAILY_TOKEN_BUDGET < 0:
            errors.append("DAILY_TOKEN_BUDGET must be non-negative")

        if not 0.0 <= cls.YOLO_CONF <= 1.0:
            errors.append("YOLO_CONF must be between 0.0 and 1.0")
        if not 0.0 <= cls.YOLO_IOU <= 1.0:
            errors.append("YOLO_IOU must be between 0.0 and 1.0")
        if cls.YOLO_IMGSZ < 32 or cls.YOLO_IMGSZ % 32:
            errors.append("YOLO_IMGSZ must be a multiple of 32, at least 32")
        if cls.YOLO_MAX_DET < 1:
            errors.append("YOLO_MAX_DET must be at least 1")
        if not 0.0 <= cls.YOLO_MIN_BOX_HEIGHT <= 1.0:
            errors.append("YOLO_MIN_BOX_HEIGHT must be between 0.0 and 1.0")
        if cls.YOLO_MIN_HITS < 1:
            errors.append("YOLO_MIN_HITS must be at least 1")
        if cls.YOLO_HIT_WINDOW < cls.YOLO_MIN_HITS:
            errors.append("YOLO_HIT_WINDOW must be >= YOLO_MIN_HITS")
        _animal_names, animal_errors = parse_yolo_animal_classes(
            getattr(cls, "YOLO_ANIMAL_CLASSES_RAW", None))
        errors.extend(animal_errors)

        if not 2 <= cls.MOTION_BURST_FRAMES <= 10:
            errors.append("MOTION_BURST_FRAMES must be between 2 and 10")
        if not 0.0 < cls.MOTION_BURST_INTERVAL <= 5.0:
            errors.append("MOTION_BURST_INTERVAL must be between 0.0 and 5.0")
        if not 0.0 < cls.MOTION_MIN_CHANGE <= 1.0:
            errors.append("MOTION_MIN_CHANGE must be between 0.0 and 1.0")

        try:
            from .person_gate import parse_roi
        except ImportError:  # pragma: no cover - optional dependency
            pass
        else:
            for name in ("YOLO_ROI", "MOTION_DOOR_ROI"):
                try:
                    parse_roi(getattr(cls, name), name)
                except ValueError as exc:
                    errors.append(str(exc))

        for name in ("VISION_INPUT_PRICE_PER_M", "VISION_OUTPUT_PRICE_PER_M"):
            if getattr(cls, name) < 0:
                errors.append(f"{name} must be non-negative")

        for name, path in (("IMAGES_DIR", cls.IMAGES_DIR),
                           ("LOG_DIR", cls.LOG_DIR)):
            if not cls._is_writable(path):
                errors.append(f"{name} is not writable: {path}")

        # YOLO weights are not validated here: Ultralytics downloads known model
        # names on first use, and a bad path is reported by the loader.
        return errors

    @classmethod
    def yolo_animal_classes(cls) -> tuple[str, ...]:
        """Enabled COCO animal names for the dot-only Live alert."""
        names, _errors = parse_yolo_animal_classes(
            getattr(cls, "YOLO_ANIMAL_CLASSES_RAW", None))
        return names

    @classmethod
    def yolo_subject_classes(cls) -> list[int]:
        """COCO class ids for one YOLO pass: person plus enabled animals."""
        enabled = set(cls.yolo_animal_classes())
        return [0] + [
            class_id for class_id, name in YOLO_ANIMAL_CLASS_IDS.items()
            if name in enabled
        ]

    @classmethod
    def validate(cls) -> None:
        """Raise ValueError with a single-line summary of all problems."""
        errors = cls.validation_errors()
        if errors:
            raise ValueError("; ".join(errors))
