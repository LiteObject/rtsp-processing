"""
image_capture.py

This module provides functionality to capture a single
frame from an RTSP stream to memory.
"""

import glob
import logging
import os
import time
from typing import Any, Optional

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
        timeout_property = getattr(cv2, "CAP_PROP_TIMEOUT", None)
        if timeout_property is not None:
            cap.set(timeout_property, Config.RTSP_TIMEOUT *
                    Config.TIMEOUT_MULTIPLIER)

        if not cap.isOpened():
            logging.error("Could not open RTSP stream: [URL REDACTED]")
            return False, None

        ret, frame = cap.read()
        if not ret:
            logging.error("Failed to capture frame from RTSP stream")
            return False, None

        return True, frame


def save_frame(frame, images_dir: str, jpeg_quality: int = 90,
               max_width: int = 1280, name: Optional[str] = None) -> Optional[str]:
    """Write a captured frame as JPEG, optionally downscaling it first.

    Returns the file path, or None when encoding or writing fails.
    """
    if frame is None:
        logging.error("No frame provided to save_frame")
        return None

    os.makedirs(images_dir, exist_ok=True)
    to_write = frame
    height, width = frame.shape[:2]
    if max_width and width > max_width:
        scale = max_width / width
        to_write = cv2.resize(
            frame, (max_width, max(1, int(height * scale))),
            interpolation=cv2.INTER_AREA)

    quality = max(1, min(int(jpeg_quality), 100))
    ok, buffer = cv2.imencode(
        ".jpg", to_write, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        logging.error("Could not encode captured frame")
        return None

    filename = name or f"capture_{time.time_ns()}.jpg"
    path = os.path.join(images_dir, filename)
    try:
        with open(path, "wb") as handle:
            handle.write(buffer.tobytes())
    except OSError as exc:
        logging.error("Could not write %s: %s", path, exc)
        return None
    return path


def save_thumbnail(image_path: str, max_width: int = 320) -> Optional[str]:
    """Write a small JPEG thumbnail next to the capture for gallery grids."""
    if not os.path.exists(image_path):
        logging.warning("Image not found for thumbnail: %s", image_path)
        return None
    image = cv2.imread(image_path)
    if image is None:
        logging.warning("Could not read image for thumbnail: %s", image_path)
        return None

    height, width = image.shape[:2]
    if width > max_width:
        scale = max_width / width
        image = cv2.resize(
            image, (max_width, max(1, int(height * scale))),
            interpolation=cv2.INTER_AREA)

    thumb_dir = os.path.join(os.path.dirname(image_path), ".thumbs")
    os.makedirs(thumb_dir, exist_ok=True)
    thumb_path = os.path.join(thumb_dir, os.path.basename(image_path))
    try:
        with open(thumb_path, "wb") as handle:
            ok, buffer = cv2.imencode(
                ".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
            if not ok:
                return None
            handle.write(buffer.tobytes())
    except OSError as exc:
        logging.warning("Could not write thumbnail %s: %s", thumb_path, exc)
        return None
    return thumb_path


def cleanup_old_images(
    images_dir: Optional[str] = None,
    max_images: Optional[int] = None,
    max_bytes: Optional[int] = None,
) -> int:
    """Delete the oldest captures so the count and byte budget both fit.

    Args:
        images_dir: Directory to scan; defaults to `Config.IMAGES_DIR`.
        max_images: Number of files to keep; defaults to `Config.MAX_IMAGES`.
        max_bytes: Total size budget; defaults to `Config.MAX_IMAGE_BYTES`.

    Returns:
        int: Number of files removed.
    """
    directory = images_dir or Config.IMAGES_DIR
    limit = Config.MAX_IMAGES if max_images is None else max_images
    byte_budget = Config.MAX_IMAGE_BYTES if max_bytes is None else max_bytes
    removed = 0
    try:
        image_files = glob.glob(os.path.join(directory, "capture_*.jpg"))
        logging.debug("Found %d image files", len(image_files))
        image_files.sort(key=os.path.getmtime)

        overflow = len(image_files) - max(limit, 0)
        if overflow > 0:
            for old_file in image_files[:overflow]:
                if _remove_quietly(old_file):
                    removed += 1
            image_files = image_files[overflow:]

        if byte_budget and byte_budget > 0:
            total = sum(_safe_size(path) for path in image_files)
            for old_file in image_files:
                if total <= byte_budget:
                    break
                size = _safe_size(old_file)
                if _remove_quietly(old_file):
                    total -= size
                    removed += 1
    except OSError as e:
        logging.warning("Image cleanup failed: %s", e)

    logging.debug("Removed %d old image files", removed)
    return removed


def _safe_size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _remove_quietly(path: str) -> bool:
    try:
        os.remove(path)
    except OSError as exc:
        logging.warning("Could not remove %s: %s", os.path.basename(path), exc)
        return False
    logging.debug("Removed: %s", os.path.basename(path))
    return True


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
