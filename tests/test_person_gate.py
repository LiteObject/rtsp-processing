"""Unit tests for the person-gate precision policy."""

import pytest

from src.person_gate import (
    NO_PERSON,
    OUTSIDE_ROI,
    PERSISTENCE,
    TOO_SMALL,
    PersonGate,
    parse_roi,
    point_in_polygon,
)

BOTTOM_THIRD = "0.0,0.7;1.0,0.7;1.0,1.0;0.0,1.0"


def test_parse_roi_accepts_a_normalized_polygon():
    assert parse_roi("0.1,0.4;0.9,0.4;0.9,1.0") == (
        (0.1, 0.4), (0.9, 0.4), (0.9, 1.0))


def test_parse_roi_treats_blank_as_whole_frame():
    assert parse_roi("") == ()
    assert parse_roi("   ") == ()


@pytest.mark.parametrize("spec, message", [
    ("0.1,0.1;0.9,0.9", "at least three points"),
    ("0.1,2;0.9,0.4;0.9,1.0", "within 0..1"),
    ("0.1;0.5,0.5;0.9,0.9", "must be 'x,y'"),
    ("a,b;0.5,0.5;0.9,0.9", "must be numeric"),
])
def test_parse_roi_reports_bad_input(spec, message):
    with pytest.raises(ValueError, match=message):
        parse_roi(spec)


def test_point_in_polygon():
    square = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))

    assert point_in_polygon((0.5, 0.5), square) is True
    assert point_in_polygon((1.5, 0.5), square) is False


def test_box_shorter_than_minimum_is_rejected():
    gate = PersonGate(min_height_ratio=0.1)  # 10 px of a 100 px frame

    decision = gate.observe([(0, 0, 20, 9)], (100, 100))

    assert decision.passed is False
    assert decision.reason == TOO_SMALL


def test_roi_uses_the_ground_contact_point():
    gate = PersonGate(min_height_ratio=0.0, roi=parse_roi(BOTTOM_THIRD))

    high_in_frame = gate.observe([(10, 10, 30, 40)], (100, 100))
    assert high_in_frame.passed is False
    assert high_in_frame.reason == OUTSIDE_ROI

    in_region = gate.observe([(10, 70, 30, 95)], (100, 100))
    assert in_region.passed is True


def test_roi_separates_the_yard_from_the_street():
    """Boxes from a real capture: 640x360 camera looking across a sidewalk."""
    gate = PersonGate(
        min_height_ratio=0.03,
        roi=parse_roi("0.0,0.45;1.0,0.45;1.0,1.0;0.0,1.0"),
    )

    # Pedestrian across the street, 18 px tall, bottom at 22% of the frame.
    distant = gate.observe([(214, 62, 230, 80)], (360, 640))
    assert distant.passed is False
    assert distant.reason == OUTSIDE_ROI

    # Woman with a stroller close to the camera, clipped by the bottom border.
    foreground = gate.observe([(256, 282, 356, 359)], (360, 640))
    assert foreground.passed is True


def test_persistence_requires_the_configured_number_of_hits():
    gate = PersonGate(min_height_ratio=0.0, min_hits=2, window=3)
    box = [(10, 10, 30, 95)]

    first = gate.observe(box, (100, 100))
    assert first.passed is False
    assert first.reason == PERSISTENCE
    assert (first.hits, first.required) == (1, 2)

    assert gate.observe(box, (100, 100)).passed is True


def test_missed_frames_age_out_of_the_window():
    gate = PersonGate(min_height_ratio=0.0, min_hits=3, window=3)
    box = [(10, 10, 30, 95)]

    assert gate.observe(box, (100, 100)).passed is False   # [hit]
    assert gate.observe(box, (100, 100)).passed is False   # [hit, hit]
    assert gate.observe([], (100, 100)).reason == NO_PERSON  # [hit, hit, miss]
    assert gate.observe(box, (100, 100)).passed is False   # [hit, miss, hit]
    assert gate.observe(box, (100, 100)).passed is False   # [miss, hit, hit]
    assert gate.observe(box, (100, 100)).passed is True    # [hit, hit, hit]


def test_boolean_detector_results_skip_geometry_but_not_persistence():
    gate = PersonGate(min_height_ratio=0.9, min_hits=2, window=2)

    # No frame shape: the 1x1 placeholder box is not measured against the frame.
    assert gate.observe([(0, 0, 1, 1)], None).reason == PERSISTENCE
    assert gate.observe([(0, 0, 1, 1)], None).passed is True


def test_reset_clears_the_persistence_history():
    gate = PersonGate(min_height_ratio=0.0, min_hits=2, window=2)
    box = [(10, 10, 30, 95)]

    gate.observe(box, (100, 100))
    gate.reset()

    assert gate.observe(box, (100, 100)).reason == PERSISTENCE


def test_rejects_malformed_boxes():
    gate = PersonGate()

    with pytest.raises(ValueError, match="x1, y1, x2, y2"):
        gate.observe([(1, 2, 3)], (100, 100))
