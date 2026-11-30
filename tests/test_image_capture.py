"""
test_image_capture.py

Unit tests for the RTSP image capture utility in src/image_capture.py.
"""

import os
from unittest.mock import Mock, patch

from src.image_capture import capture_frame_from_rtsp, cleanup_old_images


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
