"""Shared event types and payload helpers.

Emitters and readers must agree on these names; keeping them in one module
prevents schema drift such as the historical `path`/`filepath` mismatch.
"""

from enum import Enum
from typing import Any, Mapping, Optional


class EventType(str, Enum):
    """Event categories written to the event broadcaster."""

    DETECTION = "detection"
    IMAGE = "image"
    ANALYSIS = "analysis"
    NOTIFICATION = "notification"


IMAGE_PATH_FIELD = "path"


def get_image_path(data: Mapping[str, Any]) -> Optional[str]:
    """Return the image path from an event payload.

    `filepath` is accepted for events persisted by older versions.
    """
    value = data.get(IMAGE_PATH_FIELD) or data.get("filepath")
    return str(value) if value else None
