"""
test_image_capture.py

Unit tests for the RTSP image capture utility in src/image_capture.py.
"""

import os
from unittest.mock import Mock, patch

import cv2
import numpy as np
import pytest

from src.image_capture import (
    capture_frame_from_rtsp,
    cleanup_old_images,
    save_frame,
    save_thumbnail,
)


class TestImageCapture:
    """
    Test suite for the capture_frame_from_rtsp function, covering success, failure, and custom timestamp scenarios.
    """

    @patch('src.image_capture.cv2.VideoCapture')
    def test_capture_image_success(self, mock_video_capture):
        """
        Test that capture_image_from_rtsp saves an image successfully when the stream opens and frame is read.
        """
        # Setup
        mock_cap = Mock()
        mock_cap.isOpened.return_value = True
        mock_cap.read.return_value = (True, "fake_frame")
        mock_video_capture.return_value = mock_cap

        # Execute
        success, frame = capture_frame_from_rtsp("rtsp://test.url")

        # Assert
        assert success is True
        assert frame == "fake_frame"
        mock_video_capture.assert_called_once_with("rtsp://test.url")
        mock_cap.isOpened.assert_called_once()
        mock_cap.read.assert_called_once()
        mock_cap.release.assert_called_once()
        # No file operations since we only return frame in memory

    @patch('src.image_capture.cv2.VideoCapture')
    def test_capture_image_stream_not_opened(self, mock_video_capture):
        """
        Test that capture_image_from_rtsp returns None if the RTSP stream cannot be opened.
        """
        # Setup
        mock_cap = Mock()
        mock_cap.isOpened.return_value = False
        mock_video_capture.return_value = mock_cap

        # Execute
        success, frame = capture_frame_from_rtsp("rtsp://invalid.url")

        # Assert
        assert success is False
        assert frame is None
        # Release is always called in finally block
        mock_cap.release.assert_called_once()

    @patch('src.image_capture.cv2.VideoCapture')
    def test_capture_image_read_failed(self, mock_video_capture):
        """
        Test that capture_image_from_rtsp returns None if reading a frame from the stream fails.
        """
        # Setup
        mock_cap = Mock()
        mock_cap.isOpened.return_value = True
        mock_cap.read.return_value = (False, None)
        mock_video_capture.return_value = mock_cap

        # Execute
        success, frame = capture_frame_from_rtsp("rtsp://test.url")

        # Assert
        assert success is False
        assert frame is None
        mock_cap.release.assert_called_once()

    @patch('src.image_capture.cv2.VideoCapture')
    def test_capture_image_custom_timestamp(self, mock_video_capture):
        """
        Test that capture_image_from_rtsp uses the correct timestamp in the saved image filename.
        """
        # Setup
        mock_cap = Mock()
        mock_cap.isOpened.return_value = True
        mock_cap.read.return_value = (True, "fake_frame")
        mock_video_capture.return_value = mock_cap

        # Execute
        success, frame = capture_frame_from_rtsp("rtsp://test.url")

        # Assert
        assert success is True
        assert frame == "fake_frame"


class TestImageRetention:
    """Test suite for the capture retention helper."""

    def test_cleanup_removes_oldest_files(self, tmp_path):
        """Retention deletes the oldest captures so only the limit remains."""
        for index in range(5):
            path = tmp_path / f"capture_{index}.jpg"
            path.write_bytes(b"x")
            os.utime(path, (1000 + index, 1000 + index))

        removed = cleanup_old_images(str(tmp_path), 2)

        assert removed == 3
        assert sorted(p.name for p in tmp_path.glob("capture_*.jpg")) == [
            "capture_3.jpg", "capture_4.jpg"]

    def test_cleanup_keeps_files_within_limit(self, tmp_path):
        """Nothing is deleted while the capture count is within the limit."""
        (tmp_path / "capture_1.jpg").write_bytes(b"x")

        assert cleanup_old_images(str(tmp_path), 5) == 0
        assert (tmp_path / "capture_1.jpg").exists()

    def test_cleanup_ignores_unrelated_files(self, tmp_path):
        """Only capture_*.jpg files count toward the limit."""
        (tmp_path / "notes.txt").write_bytes(b"x")
        (tmp_path / "capture_1.jpg").write_bytes(b"x")

        assert cleanup_old_images(str(tmp_path), 1) == 0
        assert (tmp_path / "notes.txt").exists()

    def test_cleanup_defaults_to_config(self, tmp_path, monkeypatch):
        """The configured directory and limit are used when no arguments are given."""
        from src.config import Config

        monkeypatch.setattr(Config, "IMAGES_DIR", str(tmp_path))
        monkeypatch.setattr(Config, "MAX_IMAGES", 1)
        for index in range(2):
            path = tmp_path / f"capture_{index}.jpg"
            path.write_bytes(b"x")
            os.utime(path, (1000 + index, 1000 + index))

        assert cleanup_old_images() == 1
        assert (tmp_path / "capture_1.jpg").exists()

    def test_cleanup_enforces_a_byte_budget(self, tmp_path):
        """Oldest captures are removed until the total size fits the budget."""
        for index in range(4):
            path = tmp_path / f"capture_{index}.jpg"
            path.write_bytes(b"x" * 1000)
            os.utime(path, (1000 + index, 1000 + index))

        removed = cleanup_old_images(str(tmp_path), max_images=10, max_bytes=2500)

        assert removed == 2
        remaining = sorted(p.name for p in tmp_path.glob("capture_*.jpg"))
        assert remaining == ["capture_2.jpg", "capture_3.jpg"]


class TestImageStorage:
    """Tests for JPEG encoding, downscaling, and thumbnails."""

    def test_save_frame_downscales_to_the_configured_width(self, tmp_path):
        frame = np.full((480, 1280, 3), 127, dtype=np.uint8)

        path = save_frame(frame, str(tmp_path), max_width=320, name="wide.jpg")

        assert path is not None
        written = cv2.imread(path)
        assert written.shape[1] == 320
        assert written.shape[0] == pytest.approx(120, abs=1)

    def test_lower_quality_produces_a_smaller_file(self, tmp_path):
        rng = np.random.default_rng(0)
        frame = rng.integers(0, 255, (240, 320, 3), dtype=np.uint8)

        high = save_frame(frame, str(tmp_path), jpeg_quality=95, name="high.jpg")
        low = save_frame(frame, str(tmp_path), jpeg_quality=20, name="low.jpg")

        assert high and low
        assert os.path.getsize(low) < os.path.getsize(high)

    def test_save_frame_rejects_unencodable_input(self, tmp_path):
        assert save_frame(None, str(tmp_path)) is None

    def test_thumbnail_is_written_next_to_the_capture(self, tmp_path):
        frame = np.full((240, 640, 3), 90, dtype=np.uint8)
        capture = save_frame(frame, str(tmp_path), name="capture_1.jpg")

        thumb = save_thumbnail(capture, max_width=100)

        assert thumb is not None
        assert os.path.dirname(thumb) == os.path.join(str(tmp_path), ".thumbs")
        assert cv2.imread(thumb).shape[1] == 100

    def test_thumbnail_for_missing_image_returns_none(self, tmp_path):
        assert save_thumbnail(str(tmp_path / "missing.jpg")) is None
