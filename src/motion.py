"""Direction of travel from a short YOLO burst.

The capture loop samples one frame per ``CAPTURE_INTERVAL``, which is too
sparse to see whether someone walks toward the door. When the person gate
fires, the service compares the nearest person's box across a sub-second
burst: a box that grows is a person walking at the camera, and a bottom-centre
point that moves toward the door polygon is a person approaching the door.

Nothing here touches CUDA, a camera, or configuration, so the policy is cheap
to unit test.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from typing import Iterable, Sequence

from .person_gate import Box, Point, bottom_center, point_in_polygon

APPROACHING = "approaching"
LEAVING = "leaving"
STILL = "still"
UNKNOWN = "unknown"

AT_DOOR = "at_door"
TOWARD_DOOR = "toward_door"


@dataclass(frozen=True)
class MotionReading:
    """Outcome of one burst: camera direction, door state, and change ratios."""

    direction: str = UNKNOWN
    door: str = ""
    change: float = 0.0
    feet_change: float = 0.0


def nearest_box(boxes: Iterable[Box]) -> Box | None:
    """Return the largest box, i.e. the person closest to the camera."""
    largest: Box | None = None
    largest_area = 0
    for box in boxes:
        area = max(0, box[2] - box[0]) * max(0, box[3] - box[1])
        if area > largest_area:
            largest, largest_area = box, area
    return largest


def _relative_change(values: Sequence[float]) -> float:
    """Relative change between the first and second half of ``values``.

    Medians damp single-frame jitter (a box that flickers by a few pixels does
    not read as movement), while a person walking steadily still shifts both
    halves apart.
    """
    mid = len(values) // 2
    first = statistics.median(values[:mid])
    second = statistics.median(values[mid:])
    if first <= 0:
        return 0.0
    return (second - first) / first


def _signed_direction(change: float, min_change: float) -> int:
    """1 for growing, -1 for shrinking, 0 when inside the threshold."""
    if change >= min_change:
        return 1
    if change <= -min_change:
        return -1
    return 0


def _centroid(polygon: Sequence[Point]) -> Point:
    x = sum(point[0] for point in polygon) / len(polygon)
    y = sum(point[1] for point in polygon) / len(polygon)
    return x, y


def _distance(first: Point, second: Point) -> float:
    return math.hypot(first[0] - second[0], first[1] - second[1])


def classify(
    samples: Sequence[tuple[Sequence[Box], Sequence[int] | None]],
    door_roi: Sequence[Point] = (),
    min_change: float = 0.08,
) -> MotionReading:
    """Classify a time-ordered burst of ``(boxes, frame_shape)`` samples.

    ``frame_shape`` is ``(height, width)``. Samples without a person or without
    geometry are skipped; fewer than two usable samples cannot establish
    movement and read as :data:`UNKNOWN`.
    """
    heights: list[float] = []
    feet: list[Point] = []
    for boxes, shape in samples:
        box = nearest_box(boxes)
        if box is None or not shape or len(shape) < 2:
            continue
        height, width = float(shape[0]), float(shape[1])
        if height <= 0 or width <= 0:
            continue
        heights.append(max(0.0, float(box[3] - box[1])))
        x, y = bottom_center(box)
        feet.append((min(max(x / width, 0.0), 1.0 - 1e-9),
                     min(max(y / height, 0.0), 1.0 - 1e-9)))

    if len(heights) < 2:
        return MotionReading()

    change = _relative_change(heights)
    # On a static door camera the feet slide down the frame as someone walks
    # toward it, so the ground contact point corroborates the box height.
    feet_change = _relative_change([point[1] for point in feet])
    height_dir = _signed_direction(change, min_change)
    feet_dir = _signed_direction(feet_change, min_change)
    if height_dir and feet_dir and height_dir != feet_dir:
        # Height and feet disagree (pose change, partial occlusion): stay silent.
        direction = UNKNOWN
    else:
        step = height_dir or feet_dir
        direction = (APPROACHING if step > 0
                     else LEAVING if step < 0
                     else STILL)

    door = ""
    if door_roi and feet:
        if point_in_polygon(feet[-1], door_roi):
            door = AT_DOOR
        else:
            target = _centroid(door_roi)
            start = _distance(feet[0], target)
            end = _distance(feet[-1], target)
            if start > 0 and (start - end) / start >= min_change:
                door = TOWARD_DOOR

    return MotionReading(direction=direction, door=door, change=change,
                         feet_change=feet_change)


def describe(reading: MotionReading) -> str:
    """One short spoken sentence, or "" when there is nothing to report."""
    if reading.door == AT_DOOR:
        return "The person is at the door."
    if reading.door == TOWARD_DOOR:
        return "The person is approaching the door."
    if reading.direction == APPROACHING:
        return "The person is approaching the camera."
    if reading.direction == LEAVING:
        return "The person is moving away from the camera."
    return ""
