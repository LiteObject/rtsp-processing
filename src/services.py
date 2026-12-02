"""
Service layer for business logic orchestration.
"""
import asyncio
import collections
import logging
import os
import time
from datetime import date
from typing import Any, Callable, Dict, Optional

from . import runtime_settings
from .config import Config
from .computer_vision import person_boxes_yolov8_frame
from .event_broadcaster import broadcaster
from .event_schema import (
    AnalysisEvent,
    AnalysisSkippedEvent,
    DetectionEvent,
    EventType,
    ImageEvent,
    NotificationEvent,
    new_frame_id,
)
from .image_analysis import AnalysisStatus, analyze_image_async
from .image_capture import cleanup_old_images, save_frame, save_thumbnail
from .notification_dispatcher import NotificationDispatcher, NotificationTarget
from .person_gate import PersonGate, parse_roi


def _frame_shape(frame) -> tuple[int, int] | None:
    """Return ``(height, width)`` for an array-like frame, or None."""
    shape = getattr(frame, "shape", None)
    if shape is None or len(shape) < 2:
        return None
    return int(shape[0]), int(shape[1])


def _remove_image(image_path: str) -> None:
    """Best-effort deletion of a capture that no longer needs keeping."""
    try:
        os.remove(image_path)
    except OSError as exc:
        logging.debug("Could not remove image %s: %s", image_path, exc)


def _target_from_name(value: str) -> NotificationTarget:
    """Map a NOTIFICATION_TARGET string to an enum member."""
    try:
        return NotificationTarget((value or "").strip().lower())
    except ValueError:
        logging.warning(
            "Unknown NOTIFICATION_TARGET %r; falling back to both", value)
        return NotificationTarget.BOTH


def _iou(first: tuple[int, int, int, int],
         second: tuple[int, int, int, int]) -> float:
    """Intersection over union for two (x1, y1, x2, y2) boxes."""
    ax1, ay1, ax2, ay2 = first
    bx1, by1, bx2, by2 = second
    inter_width = max(0, min(ax2, bx2) - max(ax1, bx1))
    inter_height = max(0, min(ay2, by2) - max(ay1, by1))
    intersection = inter_width * inter_height
    if intersection <= 0:
        return 0.0
    area_a = max(0, ax2 - ax1) * max(0, ay2 - ay1)
    area_b = max(0, bx2 - bx1) * max(0, by2 - by1)
    union = area_a + area_b - intersection
    return intersection / union if union > 0 else 0.0


class AnalysisThrottle:
    """Per-track cooldown and hourly cap for vision calls (DPS-12).

    A track is identified by box overlap (IoU >= 0.3) because YOLO tracking ids
    are not available here; new boxes are treated as new people.
    """

    TRACK_IOU = 0.3

    def __init__(self, cooldown_seconds: float, max_per_hour: int):
        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self.max_per_hour = max(1, int(max_per_hour))
        self._tracks: list[tuple[tuple[int, int, int, int], float]] = []
        self._calls: collections.deque[float] = collections.deque()

    def check(self, boxes, now: Optional[float] = None) -> tuple[bool, str, float]:
        """Return ``(allowed, reason, cooldown_remaining)`` for this frame."""
        now = time.monotonic() if now is None else now
        self._prune_calls(now)

        if len(self._calls) >= self.max_per_hour:
            return False, "hourly_cap", 0.0

        if self.cooldown_seconds > 0:
            for box in boxes:
                for tracked, last_seen in self._tracks:
                    if _iou(box, tracked) >= self.TRACK_IOU:
                        remaining = self.cooldown_seconds - (now - last_seen)
                        if remaining > 0:
                            return False, "cooldown", remaining
        return True, "", 0.0

    def record(self, boxes, now: Optional[float] = None) -> None:
        """Record that an analysis ran for these boxes."""
        now = time.monotonic() if now is None else now
        self._calls.append(now)
        for box in boxes:
            for index, (tracked, _last_seen) in enumerate(self._tracks):
                if _iou(box, tracked) >= self.TRACK_IOU:
                    self._tracks[index] = (box, now)
                    break
            else:
                self._tracks.append((box, now))
        if len(self._tracks) > 50:
            self._tracks = sorted(
                self._tracks, key=lambda item: item[1])[-50:]

    def _prune_calls(self, now: float) -> None:
        while self._calls and now - self._calls[0] >= 3600:
            self._calls.popleft()


class AsyncRTSPProcessingService:
    """Main service for RTSP processing workflow.

    Dependencies are injectable so the pipeline can be exercised without a
    camera, a real dispatcher, or the process-wide event bus.
    """

    def __init__(
        self,
        config=None,
        dispatcher=None,
        event_sink=None,
        detector: Optional[Callable[..., Any]] = None,
        analyzer: Optional[Callable[..., Any]] = None,
    ):
        self.config = config or Config
        self.config.validate()
        self.logger = logging.getLogger(__name__)
        self.notification_target = _target_from_name(
            self.config.NOTIFICATION_TARGET)
        self.dispatcher = dispatcher or NotificationDispatcher(
            google_device_ip=self.config.GOOGLE_DEVICE_IP or "",
            google_device_name=self.config.GOOGLE_DEVICE_NAME
        )
        self._event_sink = event_sink or broadcaster
        self._emit = self._event_sink.emit
        self._detector = detector or person_boxes_yolov8_frame
        self._analyzer = analyzer or analyze_image_async
        self._gate = PersonGate(
            min_height_ratio=self.config.YOLO_MIN_BOX_HEIGHT,
            roi=parse_roi(self.config.YOLO_ROI),
            min_hits=self.config.YOLO_MIN_HITS,
            window=self.config.YOLO_HIT_WINDOW,
        )
        self._throttle = AnalysisThrottle(
            self.config.ANALYSIS_COOLDOWN_SECONDS,
            self.config.MAX_ANALYSES_PER_HOUR,
        )
        # Announcements run as background tasks so a slow broadcast cannot
        # occupy a frame-processing slot.
        self._notification_tasks: set[asyncio.Task] = set()
        self._tokens_used_today = 0
        self._token_day: Optional[date] = None

    def cleanup(self):
        """Clean up service resources."""
        if hasattr(self, 'dispatcher'):
            self.dispatcher.cleanup()
        cleanup_sink = getattr(self._event_sink, "cleanup", None)
        if cleanup_sink is not None:
            cleanup_sink()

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
        closer = getattr(self.dispatcher, "aclose", None)
        if closer is not None:
            await closer()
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

    def _within_token_budget(self, today: Optional[date] = None) -> bool:
        """Return False once today's token budget is exhausted (DPS-09)."""
        budget = int(self.config.DAILY_TOKEN_BUDGET)
        if budget <= 0:
            return True
        today = today or date.today()
        if self._token_day != today:
            self._token_day = today
            self._tokens_used_today = 0
        return self._tokens_used_today < budget

    def _record_tokens(self, result: Dict[str, Any],
                       today: Optional[date] = None) -> int:
        """Add one analysis' token usage to today's running total."""
        today = today or date.today()
        if self._token_day != today:
            self._token_day = today
            self._tokens_used_today = 0
        used = int(result.get("input_tokens") or 0) + int(
            result.get("output_tokens") or 0)
        if used > 0:
            self._tokens_used_today += used
            if self.config.DAILY_TOKEN_BUDGET > 0:
                self.logger.info(
                    "Token usage today: %d/%d",
                    self._tokens_used_today, self.config.DAILY_TOKEN_BUDGET)
        return used

    def _analysis_event(self, result: Dict[str, Any],
                        image_path: Optional[str],
                        status: str) -> AnalysisEvent:
        """Build the telemetry event for one completed vision call."""
        return AnalysisEvent(
            status=status,
            description=str(result.get("description") or ""),
            path=image_path,
            provider=result.get("provider"),
            model=result.get("model"),
            latency_ms=result.get("latency_ms"),
            fallback_from=result.get("fallback_from"),
            input_tokens=result.get("input_tokens"),
            output_tokens=result.get("output_tokens"),
        )

    async def process_frame_async(self, frame) -> bool:
        """Process single frame asynchronously."""
        # Input validation
        if frame is None:
            self.logger.error("Invalid frame provided")
            return False

        frame_id = new_frame_id()
        log = logging.LoggerAdapter(self.logger, {"frame_id": frame_id})

        try:
            # Quick person detection with YOLOv8 (offloaded so the loop stays free)
            detection = await asyncio.to_thread(
                self._detector, frame, self.config.YOLO_MODEL_PATH)
            if isinstance(detection, bool):
                # A boolean detector reports no geometry, so skip ROI/size tests.
                raw_boxes = [(0, 0, 1, 1)] if detection else []
                decision = self._gate.observe(raw_boxes, None)
            else:
                decision = self._gate.observe(
                    detection or [], _frame_shape(frame))

            if not decision.passed:
                log.info("No person detected (YOLOv8: %s)", decision.reason)
                self._emit(
                    EventType.DETECTION,
                    DetectionEvent(status="no_person", method="YOLO",
                                   reason=decision.reason).to_payload(),
                    frame_id,
                )
                return False

            boxes = list(decision.boxes)

            allowed, reason, remaining = self._throttle.check(boxes)
            if not allowed:
                log.info("Skipping vision analysis (%s)", reason)
                self._emit(
                    EventType.ANALYSIS_SKIPPED,
                    AnalysisSkippedEvent(
                        reason=reason,
                        cooldown_remaining=remaining or None,
                    ).to_payload(),
                    frame_id,
                )
                return False
            if not self._within_token_budget():
                log.info("Skipping vision analysis (daily token budget reached)")
                self._emit(
                    EventType.ANALYSIS_SKIPPED,
                    AnalysisSkippedEvent(reason="token_budget").to_payload(),
                    frame_id,
                )
                return False
            self._throttle.record(boxes)

            # Save frame to disk only when a person is detected and analyzed
            os.makedirs(self.config.IMAGES_DIR, exist_ok=True)
            # Retention runs before the write so the new frame is never a victim.
            cleanup_old_images(self.config.IMAGES_DIR, self.config.MAX_IMAGES,
                               self.config.MAX_IMAGE_BYTES)
            image_name = f"capture_{time.time_ns()}.jpg"
            image_path = save_frame(
                frame, self.config.IMAGES_DIR,
                jpeg_quality=self.config.JPEG_QUALITY,
                max_width=self.config.CAPTURE_MAX_WIDTH,
                name=image_name,
            )
            if image_path is None:
                log.error("Could not write image: %s", image_name)
                self._emit(
                    EventType.ANALYSIS,
                    AnalysisEvent(
                        status=AnalysisStatus.ERROR.value,
                        description="Could not write captured image",
                    ).to_payload(),
                    frame_id,
                )
                return False
            save_thumbnail(image_path)
            log.info("Image saved: %s", image_name)
            self._emit(EventType.IMAGE,
                       ImageEvent(path=image_path, status="saved").to_payload(),
                       frame_id)

            log.debug("Starting vision analysis for: %s", image_name)
            result = await self._analyzer(
                image_path,
                provider=self.config.VISION_PROVIDER,
                temperature=self.config.LLM_TEMPERATURE,
            )
            log.debug("Vision analysis result: %s", result)

            self._record_tokens(result)
            status = result.get("status")
            completed = status in (AnalysisStatus.PERSON.value,
                                   AnalysisStatus.NO_PERSON.value)
            self._emit(
                EventType.ANALYSIS,
                self._analysis_event(
                    result,
                    image_path if status != AnalysisStatus.NO_PERSON.value else None,
                    "completed" if completed else str(
                        status or AnalysisStatus.ERROR.value),
                ).to_payload(),
                frame_id,
            )

            if status == AnalysisStatus.PERSON.value:
                announcement = result.get("announcement") or result.get(
                    "description", "Unknown")
                self._emit(
                    EventType.DETECTION,
                    DetectionEvent(
                        status="person_confirmed", description=announcement
                    ).to_payload(),
                    frame_id,
                )
                await self._handle_person_detected_async(
                    image_path, result, frame_id)
                return True

            if status == AnalysisStatus.NO_PERSON.value:
                log.info("Person not confirmed by the vision model")
                self._emit(
                    EventType.DETECTION,
                    DetectionEvent(
                        status="person_not_confirmed", method="LLM"
                    ).to_payload(),
                    frame_id,
                )
                # Clean up image if no person confirmed
                _remove_image(image_path)
                return False

            # Analysis failed or was inconclusive: keep the image for inspection.
            log.warning("Analysis did not complete: %s",
                        result.get('description'))
            return False

        except (OSError, IOError, ValueError, RuntimeError) as e:
            log.exception("Error processing frame: %s", e)
            return False

    async def _handle_person_detected_async(self, image_path: str,
                                            result: Dict[str, Any],
                                            frame_id: str | None = None) -> None:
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
            self._emit(EventType.IMAGE,
                       ImageEvent(path=detected_path,
                                  status="detected").to_payload(),
                       frame_id)

        self._track_notification(
            self._announce_async(detected_path, result, frame_id))

    async def _announce_async(self, detected_path: str,
                              result: Dict[str, Any],
                              frame_id: str | None = None) -> None:
        """Send the notification and publish its outcome."""
        announcement = result.get("announcement") or result.get(
            "description", "Person detection unknown")
        message = self.config.BROADCAST_MESSAGE_TEMPLATE.format(
            desc=announcement, announcement=announcement)

        if not runtime_settings.notifications_enabled():
            self.logger.info(
                "Announcements are disabled in settings; skipping: %s", message)
            return

        success = await self.dispatcher.notify(message, self.notification_target)

        self._emit(
            EventType.NOTIFICATION,
            NotificationEvent(
                success=success,
                message=message,
                target=self.notification_target.value,
                path=detected_path,
            ).to_payload(),
            frame_id,
        )

        if success:
            self.logger.info("Notification sent: %s", message)
        else:
            self.logger.error("Failed to send notification")
