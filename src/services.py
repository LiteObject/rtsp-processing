"""
Service layer for business logic orchestration.
"""
import asyncio
import cv2
import logging
import os
import time
from typing import Dict, Any

from .config import Config
from .computer_vision import person_detected_yolov8_frame
from .event_broadcaster import broadcaster
from .event_schema import IMAGE_PATH_FIELD, EventType
from .image_analysis import AnalysisStatus, analyze_image_async
from .image_capture import cleanup_old_images
from .notification_dispatcher import NotificationDispatcher, NotificationTarget


def _remove_image(image_path: str) -> None:
    """Best-effort deletion of a capture that no longer needs keeping."""
    try:
        os.remove(image_path)
    except OSError as exc:
        logging.debug("Could not remove image %s: %s", image_path, exc)


class AsyncRTSPProcessingService:
    """Main service for RTSP processing workflow."""

    def __init__(self):
        Config.validate()
        self.logger = logging.getLogger(__name__)
        self.config = Config

        # Initialize notification dispatcher
        target_map = {
            "local_speaker": NotificationTarget.LOCAL_SPEAKER,
            "google_hub": NotificationTarget.GOOGLE_HUB,
            "both": NotificationTarget.BOTH
        }
        self.notification_target = target_map.get(
            self.config.NOTIFICATION_TARGET, NotificationTarget.BOTH)
        self.dispatcher = NotificationDispatcher(
            google_device_ip=self.config.GOOGLE_DEVICE_IP,
            google_device_name=self.config.GOOGLE_DEVICE_NAME
        )
        # Announcements run as background tasks so a slow broadcast cannot
        # occupy a frame-processing slot.
        self._notification_tasks: set[asyncio.Task] = set()

    def cleanup(self):
        """Clean up service resources."""
        if hasattr(self, 'dispatcher'):
            self.dispatcher.cleanup()
        # Clean up event broadcaster timers
        broadcaster.cleanup()

    async def drain_notifications(self) -> None:
        """Wait for in-flight announcements to finish."""
        pending = list(self._notification_tasks)
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    async def aclose(self) -> None:
        """Cancel in-flight announcements, then release resources."""
        pending = list(self._notification_tasks)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self.cleanup()

    def _track_notification(self, coroutine) -> None:
        """Run an announcement in the background and surface its failures."""
        task = asyncio.create_task(coroutine)
        self._notification_tasks.add(task)
        task.add_done_callback(self._notification_tasks.discard)
        task.add_done_callback(self._log_notification_result)

    def _log_notification_result(self, task: "asyncio.Task") -> None:
        if task.cancelled():
            return
        exception = task.exception()
        if exception is not None:
            self.logger.error(
                "Notification task failed: %s", exception, exc_info=exception)

    async def process_frame_async(self, frame) -> bool:
        """Process single frame asynchronously."""
        # Input validation
        if frame is None:
            self.logger.error("Invalid frame provided")
            return False

        try:
            # Quick person detection with YOLOv8 (offloaded so the loop stays free)
            detected = await asyncio.to_thread(
                person_detected_yolov8_frame, frame, self.config.YOLO_MODEL_PATH)
            if not detected:
                self.logger.info("No person detected (YOLOv8)")
                broadcaster.emit(EventType.DETECTION, {
                    'status': 'no_person', 'method': 'YOLO'})
                return False

            # Save frame to disk only when person detected
            os.makedirs(self.config.IMAGES_DIR, exist_ok=True)
            # Retention runs before the write so the new frame is never a victim.
            cleanup_old_images(self.config.IMAGES_DIR, self.config.MAX_IMAGES)
            image_name = f"capture_{time.time_ns()}.jpg"
            image_path = os.path.join(self.config.IMAGES_DIR, image_name)
            if not cv2.imwrite(image_path, frame):
                self.logger.error("Could not write image: %s", image_name)
                broadcaster.emit(EventType.ANALYSIS, {
                    'status': AnalysisStatus.ERROR.value,
                    'description': 'Could not write captured image',
                })
                return False
            logging.info("Image saved: %s", image_name)
            broadcaster.emit(EventType.IMAGE, {
                IMAGE_PATH_FIELD: image_path, 'status': 'saved'})

            # Async LLM analysis
            logging.debug("Starting LLM analysis for: %s", image_name)
            result = await analyze_image_async(
                image_path,
                provider=self.config.DEFAULT_LLM_PROVIDER,
                model=self.config.DEFAULT_LLM_MODEL,
                temperature=self.config.LLM_TEMPERATURE,
            )
            logging.debug("LLM analysis result: %s", result)

            status = result.get("status")
            if status == AnalysisStatus.PERSON.value:
                broadcaster.emit(EventType.DETECTION, {
                    'status': 'person_confirmed',
                    'description': result.get('description', 'Unknown')
                })
                await self._handle_person_detected_async(image_path, result)
                return True

            if status == AnalysisStatus.NO_PERSON.value:
                self.logger.info("Person not confirmed by LLM")
                broadcaster.emit(EventType.DETECTION, {
                    'status': 'person_not_confirmed', 'method': 'LLM'})
                # Clean up image if no person confirmed
                _remove_image(image_path)
                return False

            # Analysis failed or was inconclusive: keep the image for inspection.
            self.logger.warning("Analysis did not complete: %s",
                                result.get('description'))
            broadcaster.emit(EventType.ANALYSIS, {
                'status': AnalysisStatus.ERROR.value,
                IMAGE_PATH_FIELD: image_path,
                'description': result.get('description', 'Analysis failed'),
            })
            return False

        except (OSError, IOError, ValueError, RuntimeError) as e:
            self.logger.exception("Error processing frame: %s", e)
            return False

    async def _handle_person_detected_async(self, image_path: str, result: Dict[str, Any]) -> None:
        """Mark the capture and start the announcement without blocking the frame slot."""
        # Rename image file
        base, ext = os.path.splitext(image_path)
        detected_path = f"{base}_Detected{ext}"
        try:
            os.replace(image_path, detected_path)
        except OSError as exc:
            self.logger.warning("Could not rename %s: %s", image_path, exc)
            detected_path = image_path
        else:
            # The rename invalidates the earlier path, so publish the new one.
            broadcaster.emit(EventType.IMAGE, {
                IMAGE_PATH_FIELD: detected_path, 'status': 'detected'})

        self._track_notification(self._announce_async(detected_path, result))

    async def _announce_async(self, detected_path: str, result: Dict[str, Any]) -> None:
        """Send the notification and publish its outcome."""
        description = result.get("description", "Person detection unknown")
        message = self.config.BROADCAST_MESSAGE_TEMPLATE.format(
            desc=description)

        success = await self.dispatcher.notify(message, self.notification_target)

        broadcaster.emit(EventType.NOTIFICATION, {
            'success': success,
            'message': message,
            'target': self.notification_target.value,
            IMAGE_PATH_FIELD: detected_path,
        })

        if success:
            self.logger.info("Notification sent: %s", message)
        else:
            self.logger.error("Failed to send notification")
