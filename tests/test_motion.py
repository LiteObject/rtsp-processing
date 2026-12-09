"""Unit tests for the burst motion classifier."""

from src import motion

DOOR = ((0.5, 0.5), (1.0, 0.5), (1.0, 1.0), (0.5, 1.0))


def test_growing_box_is_approaching():
    reading = motion.classify([
        ([(10, 10, 30, 50)], (100, 100)),   # height 40
        ([(10, 8, 30, 52)], (100, 100)),    # 44
        ([(10, 5, 30, 55)], (100, 100)),    # 50
        ([(10, 2, 30, 58)], (100, 100)),    # 56
    ])

    assert reading.direction == motion.APPROACHING
    assert reading.change >= 0.08
    assert motion.describe(reading) == "The person is approaching the camera."


def test_shrinking_box_is_leaving():
    reading = motion.classify([
        ([(10, 2, 30, 58)], (100, 100)),
        ([(10, 5, 30, 55)], (100, 100)),
        ([(10, 8, 30, 52)], (100, 100)),
        ([(10, 10, 30, 50)], (100, 100)),
    ])

    assert reading.direction == motion.LEAVING
    assert motion.describe(reading) == (
        "The person is moving away from the camera.")


def test_steady_box_is_still_and_silent():
    reading = motion.classify([
        ([(10, 10, 30, 50)], (100, 100)),
        ([(10, 9, 30, 51)], (100, 100)),
        ([(10, 10, 30, 50)], (100, 100)),
        ([(10, 9, 30, 51)], (100, 100)),
    ])

    assert reading.direction == motion.STILL
    assert motion.describe(reading) == ""


def test_feet_moving_down_without_box_growth_is_approaching():
    """A static door camera sees the feet slide down as someone walks toward it."""
    reading = motion.classify([
        ([(20, 40, 60, 80)], (100, 100)),   # height 40, feet y 0.80
        ([(20, 48, 60, 88)], (100, 100)),   # height 40, feet y 0.88
    ])

    assert reading.direction == motion.APPROACHING
    assert reading.feet_change >= 0.08
    assert motion.describe(reading) == "The person is approaching the camera."


def test_contradictory_height_and_feet_signals_stay_unknown():
    reading = motion.classify([
        ([(20, 40, 60, 80)], (100, 100)),   # height 40, feet y 0.80
        ([(20, 10, 60, 60)], (100, 100)),   # height 50, feet y 0.60
    ])

    assert reading.direction == motion.UNKNOWN
    assert motion.describe(reading) == ""


def test_single_sample_is_unknown():
    reading = motion.classify([([(0, 0, 10, 20)], (100, 100))])

    assert reading.direction == motion.UNKNOWN
    assert reading.door == ""
    assert motion.describe(reading) == ""


def test_samples_without_geometry_are_skipped():
    reading = motion.classify([
        ([], (100, 100)),
        ([(0, 0, 10, 20)], None),
        ([(0, 0, 10, 20)], (100, 100)),
    ])

    assert reading.direction == motion.UNKNOWN


def test_feet_inside_the_door_polygon_read_at_door():
    reading = motion.classify(
        [([(60, 50, 80, 90)], (100, 100)),
         ([(60, 50, 80, 90)], (100, 100))],
        door_roi=DOOR)

    assert reading.door == motion.AT_DOOR
    assert motion.describe(reading) == "The person is at the door."


def test_feet_moving_toward_the_door_polygon_read_toward_door():
    reading = motion.classify(
        [([(10, 50, 30, 90)], (100, 100)),   # bottom centre x = 0.20
         ([(35, 50, 55, 90)], (100, 100))],  # bottom centre x = 0.45
        door_roi=DOOR)

    assert reading.door == motion.TOWARD_DOOR
    assert motion.describe(reading) == "The person is approaching the door."


def test_door_wording_wins_over_camera_direction():
    reading = motion.MotionReading(
        direction=motion.APPROACHING, door=motion.TOWARD_DOOR)

    assert motion.describe(reading) == "The person is approaching the door."


def test_nearest_box_selects_the_largest():
    assert motion.nearest_box(
        [(0, 0, 10, 10), (0, 0, 40, 40)]) == (0, 0, 40, 40)
    assert motion.nearest_box([]) is None
