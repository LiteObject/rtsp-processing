"""Precision filtering for the YOLO person gate.

Ultralytics' defaults (``conf=0.25`` over all 80 COCO classes) are tuned for
benchmark recall, not for deciding whether to wake a household. This module
turns raw boxes into an alert decision: a box must be person-sized and inside
the configured region of interest, and it may additionally be required to
persist across frames.

Nothing here touches CUDA, a camera, or configuration, so the policy is cheap
to unit test.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Iterable, Sequence

Box = tuple[int, int, int, int]
Point = tuple[float, float]

# Reason codes reported for a rejected frame.
NO_PERSON = "no_person"
TOO_SMALL = "too_small"
OUTSIDE_ROI = "outside_roi"
PERSISTENCE = "persistence"


def parse_roi(spec: str, field: str = "YOLO_ROI") -> tuple[Point, ...]:
    """Parse a normalized polygon such as ``"0.1,0.4;0.9,0.4;0.9,1.0"``.

    Points are fractions of the frame width and height, so one region works at
    any capture resolution. An empty value means "whole frame" and returns ().
    ``field`` names the setting in error messages.
    """
    text = (spec or "").strip()
    if not text:
        return ()

    points: list[Point] = []
    for chunk in text.split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        parts = [part.strip() for part in chunk.split(",")]
        if len(parts) != 2:
            raise ValueError(f"{field} point {chunk!r} must be 'x,y'")
        try:
            x, y = (float(part) for part in parts)
        except ValueError as exc:
            raise ValueError(
                f"{field} point {chunk!r} must be numeric") from exc
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            raise ValueError(f"{field} point {chunk!r} must be within 0..1")
        points.append((x, y))

    if len(points) < 3:
        raise ValueError(f"{field} needs at least three points")
    return tuple(points)


def point_in_polygon(point: Point, polygon: Sequence[Point]) -> bool:
    """Return True when ``point`` falls inside ``polygon`` (ray casting)."""
    x, y = point
    inside = False
    for index, (x1, y1) in enumerate(polygon):
        x2, y2 = polygon[(index + 1) % len(polygon)]
        if (y1 > y) != (y2 > y):
            crossing_x = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < crossing_x:
                inside = not inside
    return inside


def bottom_center(box: Box) -> Point:
    """Ground contact point of a person box; the box centre floats mid-body."""
    x1, _y1, x2, y2 = box
    return ((x1 + x2) / 2.0, float(y2))


def box_height(box: Box) -> int:
    """Height of a box in pixels."""
    return max(0, box[3] - box[1])


@dataclass(frozen=True)
class GateDecision:
    """Outcome of the gate for one frame."""

    passed: bool
    reason: str
    boxes: tuple[Box, ...]
    hits: int
    required: int


class PersonGate:
    """Turn raw YOLO boxes into a notification decision."""

    def __init__(
        self,
        min_height_ratio: float = 0.0,
        roi: Sequence[Point] = (),
        min_hits: int = 1,
        window: int = 3,
    ):
        if not 0.0 <= min_height_ratio <= 1.0:
            raise ValueError("min_height_ratio must be between 0 and 1")
        if min_hits < 1:
            raise ValueError("min_hits must be at least 1")
        if window < min_hits:
            raise ValueError("window must be >= min_hits")
        self.min_height_ratio = float(min_height_ratio)
        self.roi = tuple(roi)
        self.min_hits = int(min_hits)
        self.window = int(window)
        self._hits: deque[bool] = deque(maxlen=self.window)

    def reset(self) -> None:
        """Forget the persistence history, for example after a stream restart."""
        self._hits.clear()

    def observe(self, boxes: Iterable[Box],
                frame_shape: Sequence[int] | None = None) -> GateDecision:
        """Filter ``boxes`` and apply the N-of-M persistence rule.

        ``frame_shape`` is ``(height, width)``. When it is None the boxes carry
        no usable geometry (a boolean detector result) and only persistence is
        applied.
        """
        candidates: list[Box] = []
        for box in boxes:
            values = tuple(int(value) for value in box)
            if len(values) != 4:
                raise ValueError(f"box {box!r} must be (x1, y1, x2, y2)")
            x1, y1, x2, y2 = values
            candidates.append((x1, y1, x2, y2))

        filtered: list[Box] = []
        rejection = ""
        for box in candidates:
            reason = self._geometry_rejection(box, frame_shape)
            if reason:
                rejection = rejection or reason
                continue
            filtered.append(box)

        self._hits.append(bool(filtered))
        hits = sum(self._hits)

        if not candidates:
            return GateDecision(False, NO_PERSON, (), hits, self.min_hits)
        if not filtered:
            return GateDecision(
                False, rejection or NO_PERSON, (), hits, self.min_hits)
        if hits < self.min_hits:
            return GateDecision(
                False, PERSISTENCE, tuple(filtered), hits, self.min_hits)
        return GateDecision(True, "", tuple(filtered), hits, self.min_hits)

    def _geometry_rejection(
        self, box: Box, frame_shape: Sequence[int] | None
    ) -> str:
        """Return a reason code, or "" when the box passes the geometry test."""
        if frame_shape is None or len(frame_shape) < 2:
            return ""

        height = float(frame_shape[0])
        width = float(frame_shape[1])
        if height <= 0 or width <= 0:
            return ""

        if self.min_height_ratio > 0 and \
                box_height(box) < self.min_height_ratio * height:
            return TOO_SMALL

        if self.roi:
            x, y = bottom_center(box)
            # A subject clipped by a frame border sits exactly on the ROI
            # boundary; nudge it inside so the nearest person is not dropped.
            nx = min(max(x / width, 0.0), 1.0 - 1e-9)
            ny = min(max(y / height, 0.0), 1.0 - 1e-9)
            if not point_in_polygon((nx, ny), self.roi):
                return OUTSIDE_ROI
        return ""
