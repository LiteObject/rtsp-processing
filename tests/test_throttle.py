"""Unit tests for the per-track analysis throttle."""

import pytest

from src.services import AnalysisThrottle


def test_cooldown_is_per_track():
    throttle = AnalysisThrottle(cooldown_seconds=60, max_per_hour=60)

    assert throttle.check([(0, 0, 10, 10)], now=100)[0] is True
    throttle.record([(0, 0, 10, 10)], now=100)

    allowed, reason, remaining = throttle.check([(1, 1, 11, 11)], now=110)
    assert allowed is False
    assert reason == "cooldown"
    assert remaining == pytest.approx(50)

    # A different person in the frame is a different track.
    assert throttle.check([(100, 100, 150, 150)], now=110)[0] is True


def test_cooldown_expires():
    throttle = AnalysisThrottle(cooldown_seconds=30, max_per_hour=60)
    throttle.record([(0, 0, 10, 10)], now=100)

    assert throttle.check([(0, 0, 10, 10)], now=129)[0] is False
    assert throttle.check([(0, 0, 10, 10)], now=131)[0] is True


def test_hourly_cap_blocks_new_analyses():
    throttle = AnalysisThrottle(cooldown_seconds=0, max_per_hour=2)

    assert throttle.check([(0, 0, 10, 10)], now=0)[0] is True
    throttle.record([(0, 0, 10, 10)], now=0)
    assert throttle.check([(50, 50, 60, 60)], now=1)[0] is True
    throttle.record([(50, 50, 60, 60)], now=1)

    allowed, reason, _remaining = throttle.check([(90, 90, 99, 99)], now=2)
    assert allowed is False
    assert reason == "hourly_cap"


def test_calls_expire_after_an_hour():
    throttle = AnalysisThrottle(cooldown_seconds=0, max_per_hour=1)
    throttle.record([(0, 0, 10, 10)], now=0)

    assert throttle.check([(50, 50, 60, 60)], now=10)[0] is False
    assert throttle.check([(50, 50, 60, 60)], now=3601)[0] is True


def test_zero_iou_boxes_are_not_treated_as_the_same_track():
    throttle = AnalysisThrottle(cooldown_seconds=60, max_per_hour=60)
    throttle.record([(0, 0, 10, 10)], now=100)

    allowed, reason, _remaining = throttle.check([(500, 500, 510, 510)], now=101)
    assert allowed is True
    assert reason == ""
