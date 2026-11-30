"""
image_capture.py

This module provides functionality to capture a single 
frame from an RTSP stream to memory.
"""

import glob
import logging
import os
from typing import Any

import cv2

from .config import Config
from .context_managers import RTSPCapture


def capture_frame_from_rtsp(rtsp_url: str) -> tuple[bool, Any]:
    """
    Captures a single frame from RTSP stream to memory (no disk save).

    Args:
        rtsp_url (str): The RTSP URL of the camera.

    Returns:
        tuple: (success, frame) - frame is cv2 image array or None
    """
    # Input validation
    if not isinstance(rtsp_url, str) or not rtsp_url.strip():
        logging.error("Invalid RTSP URL provided")
        return False, None

    if not rtsp_url.startswith(('rtsp://', 'http://', 'https://')):
        logging.error("RTSP URL must start with rtsp://, http://, or https://")
        return False, None

    with RTSPCapture(rtsp_url) as cap:
        cap.set(cv2.CAP_PROP_BUFFERSIZE, Config.CV_BUFFER_SIZE)
        # Note: CAP_PROP_TIMEOUT not available in all OpenCV versions
        try:
            cap.set(cv2.CAP_PROP_TIMEOUT, Config.RTSP_TIMEOUT *
                    Config.TIMEOUT_MULTIPLIER)
        except AttributeError:
            pass

        if not cap.isOpened():
            logging.error("Could not open RTSP stream: [URL REDACTED]")
            return False, None

        ret, frame = cap.read()
        if not ret:
            logging.error("Failed to capture frame from RTSP stream")
            return False, None

        return True, frame


def cleanup_old_images(
    images_dir: str | None = None,
    max_images: int | None = None,
) -> int:
    """Delete the oldest captures so at most `max_images` remain.

    Args:
        images_dir: Directory to scan; defaults to `Config.IMAGES_DIR`.
        max_images: Number of files to keep; defaults to `Config.MAX_IMAGES`.

    Returns:
        int: Number of files removed.
    """
    directory = images_dir or Config.IMAGES_DIR
    limit = Config.MAX_IMAGES if max_images is None else max_images
    removed = 0
    try:
        image_files = glob.glob(os.path.join(directory, "capture_*.jpg"))
        logging.debug("Found %d image files", len(image_files))
        overflow = len(image_files) - max(limit, 0)
        if overflow <= 0:
            return 0

        # Sort by modification time and remove oldest
        image_files.sort(key=os.path.getmtime)
        for old_file in image_files[:overflow]:
            try:
                os.remove(old_file)
            except OSError as exc:
                logging.warning("Could not remove %s: %s",
                                os.path.basename(old_file), exc)
                continue
            removed += 1
            logging.debug("Removed: %s", os.path.basename(old_file))
    except OSError as e:
        logging.warning("Image cleanup failed: %s", e)

    logging.debug("Removed %d old image files", removed)
    return removed


def main() -> None:
    """Capture one frame using the configured RTSP_URL."""
    rtsp_url = Config.RTSP_URL
    if not rtsp_url:
        logging.error(
            "RTSP_URL is not set. Copy .env.example to .env and configure it.")
        return

    success, frame = capture_frame_from_rtsp(rtsp_url)
    if success and frame is not None:
        logging.info("Frame captured successfully: %dx%d",
                     frame.shape[1], frame.shape[0])


if __name__ == "__main__":
    main()
