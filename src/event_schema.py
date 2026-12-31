"""Shared event types, typed payloads, and payload helpers.

Emitters and readers must agree on these names; keeping them in one module
prevents schema drift such as the historical `path`/`filepath` mismatch.
"""

import uuid
from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping, Optional


class EventType(str, Enum):
    """Event categories written to the event broadcaster."""

    DETECTION = "detection"
    IMAGE = "image"
    ANALYSIS = "analysis"
    NOTIFICATION = "notification"
    ANALYSIS_SKIPPED = "analysis_skipped"


IMAGE_PATH_FIELD = "path"

# Detection statuses emitted once the vision model confirms a person. The
# Live alert dot treats these as gate-accepted (pre-notification) alerts.
PERSON_CONFIRMED = "person_confirmed"
PERSON_OUTSIDE_ROI = "person_outside_roi"
PERSON_ALERT_STATUSES = frozenset({PERSON_CONFIRMED, PERSON_OUTSIDE_ROI})
# Dot-only animal detections: the YOLO gate accepted an animal; no capture,
# vision-LLM call, or announcement follows. Payload carries subject/method.
ANIMAL_SUBJECT = "animal_subject"
ANIMAL_ALERT_STATUSES = frozenset({ANIMAL_SUBJECT})
SUBJECT_ALERT_STATUSES = PERSON_ALERT_STATUSES | ANIMAL_ALERT_STATUSES

# Recorded as the notification status when Settings mute the announcement.
NOTIFICATION_MUTED = "muted"
# Recorded when the per-camera broadcast schedule suppresses the announcement.
NOTIFICATION_OUTSIDE_SCHEDULE = "outside_schedule"


def new_frame_id() -> str:
    """Return a short correlation id for one capture/analysis cycle."""
    return uuid.uuid4().hex[:12]


def get_image_path(data: Mapping[str, Any]) -> Optional[str]:
    """Return the image path from an event payload.

    `filepath` is accepted for events persisted by older versions.
    """
    value = data.get(IMAGE_PATH_FIELD) or data.get("filepath")
    return str(value) if value else None


@dataclass(frozen=True)
class DetectionEvent:
    """Outcome of the person gate or the vision confirmation."""

    status: str
    method: Optional[str] = None
    description: Optional[str] = None
    reason: Optional[str] = None

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"status": self.status}
        if self.method:
            payload["method"] = self.method
        if self.description:
            payload["description"] = self.description
        if self.reason:
            payload["reason"] = self.reason
        return payload


@dataclass(frozen=True)
class ImageEvent:
    """A captured frame written to disk, or the same frame after renaming."""

    path: str
    status: str

    def to_payload(self) -> dict[str, Any]:
        return {IMAGE_PATH_FIELD: self.path, "status": self.status}


@dataclass(frozen=True)
class AnalysisEvent:
    """Result of a vision-model call, including provider telemetry."""

    status: str
    description: str = ""
    path: Optional[str] = None
    provider: Optional[str] = None
    model: Optional[str] = None
    latency_ms: Optional[float] = None
    fallback_from: Optional[str] = None
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"status": self.status}
        if self.description:
            payload["description"] = self.description
        if self.path:
            payload[IMAGE_PATH_FIELD] = self.path
        for key in ("provider", "model", "latency_ms", "fallback_from",
                    "input_tokens", "output_tokens"):
            value = getattr(self, key)
            if value is not None:
                payload[key] = value
        return payload


@dataclass(frozen=True)
class NotificationEvent:
    """Result of dispatching an announcement, or why none was dispatched."""

    success: bool
    message: str
    target: str
    path: Optional[str] = None
    status: Optional[str] = None

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "success": self.success,
            "message": self.message,
            "target": self.target,
        }
        if self.path:
            payload[IMAGE_PATH_FIELD] = self.path
        if self.status:
            payload["status"] = self.status
        return payload


@dataclass(frozen=True)
class AnalysisSkippedEvent:
    """Why the vision step was skipped, so throttling is visible."""

    reason: str
    cooldown_remaining: Optional[float] = None

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"reason": self.reason}
        if self.cooldown_remaining is not None:
            payload["cooldown_remaining"] = round(
                self.cooldown_remaining, 1)
        return payload
