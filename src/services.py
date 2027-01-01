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

from . import motion, runtime_settings
from .config import Config
from .computer_vision import PERSON_LABEL, LabeledBox, subject_boxes_yolov8_frame
from .event_broadcaster import broadcaster
from .event_schema import (
    ANIMAL_SUBJECT,
    AnalysisEvent,
    AnalysisSkippedEvent,
    DetectionEvent,
    EventType,
    ImageEvent,
    NOTIFICATION_MUTED,
    NOTIFICATION_OUTSIDE_SCHEDULE,
    NotificationEvent,
    new_frame_id,
)
from .image_analysis import AnalysisStatus, analyze_image_async
from .image_capture import cleanup_old_images, save_frame, save_thumbnail
from .notification_dispatcher import NotificationDispatcher, NotificationTarget
from .person_gate import (
    PersonGate,
    bottom_center,
    parse_roi,
    point_in_polygon,
)


def _frame_shape(frame) -> tuple[int, int] | None:
    """Return ``(height, width)`` for an array-like frame, or None."""
    shape = getattr(frame, "shape", None)
    if shape is None or len(shape) < 2:
        return None
    return int(shape[0]), int(shape[1])


def _normalize_subjects(detection) -> list[LabeledBox]:
    """Normalize any detector result into labeled boxes.

    Legacy plain-box fakes and boolean detectors count as persons; labeled
    detectors keep their subject labels.
    """
    if isinstance(detection, bool):
        return [LabeledBox(box=(0, 0, 1, 1))] if detection else []
    subjects: list[LabeledBox] = []
    for item in detection or []:
        if isinstance(item, LabeledBox):
            subjects.append(item)
        elif isinstance(item, (tuple, list)) and len(item) == 2 and \
                isinstance(item[0], (tuple, list)) and isinstance(item[1], str):
            subjects.append(LabeledBox(
                box=tuple(int(v) for v in item[0]), label=item[1].strip().casefold()))
        else:
            subjects.append(LabeledBox(box=tuple(int(v) for v in item)))
    return subjects


def _detection_boxes(detection) -> list[tuple[int, int, int, int]]:
    """Normalize a detector result into plain boxes (motion burst path)."""
    return [subject.box for subject in _normalize_subjects(detection)]


def _feet_in_roi(boxes, frame_shape, roi) -> bool:
    """True when any box's feet fall inside ``roi`` (empty ROI allows all)."""
    if not roi:
        return True
    if not frame_shape or len(frame_shape) < 2:
        return True
    height, width = float(frame_shape[0]), float(frame_shape[1])
    if height <= 0 or width <= 0:
        return True
    for box in boxes:
        x, y = bottom_center(box)
        nx = min(max(x / width, 0.0), 1.0 - 1e-9)
        ny = min(max(y / height, 0.0), 1.0 - 1e-9)
        if point_in_polygon((nx, ny), roi):
            return True
    return False


def _compose_announcement(description: str, motion_sentence: str,
                          limit: int) -> str:
    """Append the motion sentence, trimming the description to fit ``limit``."""
    if not motion_sentence:
        return description
    base = description.strip()
    room = max(0, int(limit) - len(motion_sentence) - 1)
    if room and len(base) > room:
        base = base[:room].rstrip()
        if " " in base:
            base = base.rsplit(" ", 1)[0]
        base = base.rstrip(" ,.;:")
    return f"{base} {motion_sentence}" if base else motion_sentence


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


class TokenBudget:
    """Daily vision-token budget shared by every camera in the process."""

    def __init__(self, limit):
        self._limit_provider = limit if callable(limit) else (lambda: limit)
        self.used_today = 0
        self.day: Optional[date] = None

    @property
    def limit(self) -> int:
        """Current daily limit; 0 disables the budget."""
        try:
            return max(0, int(self._limit_provider()))
        except (TypeError, ValueError):
            return 0

    def _roll(self, today: date) -> None:
        if self.day != today:
            self.day = today
            self.used_today = 0

    def within(self, today: Optional[date] = None) -> bool:
        """Return False once today's budget is exhausted (0 disables it)."""
        if self.limit <= 0:
            return True
        self._roll(today or date.today())
        return self.used_today < self.limit

    def record(self, used: int, today: Optional[date] = None) -> int:
        """Add one analysis' token usage to today's running total."""
        used = int(used or 0)
        if used <= 0:
            return 0
        self._roll(today or date.today())
        self.used_today += used
        return used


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
        frame_source: Optional[Callable[[], Any]] = None,
        camera: Optional[str] = None,
        image_dir: Optional[str] = None,
        token_budget: Optional[TokenBudget] = None,
        close_dispatcher: bool = True,
    ):
        self.config = config or Config
        self.config.validate()
        self.camera = camera
        self.image_dir = image_dir or (
            os.path.join(self.config.IMAGES_DIR, camera)
            if camera else self.config.IMAGES_DIR)
        self.logger = logging.getLogger(__name__)
        self.notification_target = _target_from_name(
            self.config.NOTIFICATION_TARGET)
        self.dispatcher = dispatcher or NotificationDispatcher(
            google_device_ip=self.config.GOOGLE_DEVICE_IP or "",
            google_device_name=self.config.GOOGLE_DEVICE_NAME
        )
        self._event_sink = event_sink or broadcaster
        self._close_dispatcher = close_dispatcher
        self._detector = detector or subject_boxes_yolov8_frame
        self._analyzer = analyzer or analyze_image_async
        # Returns (frame, sequence) from the live stream for the motion burst.
        self._frame_source = frame_source
        self._roi_spec: str | None = None
        self._announce_only = False
        self._announce_roi: tuple = ()
        self._gate = PersonGate()
        # Dot-only animal path: its own persistence window (no person
        # min-height rule) and its own event-throttle timestamps.
        self._animal_gate = PersonGate()
        self._animal_event_at: dict[str, float] = {}
        self._refresh_roi_policy()
        self._door_roi = parse_roi(self.config.MOTION_DOOR_ROI,
                                   "MOTION_DOOR_ROI")
        self._throttle = AnalysisThrottle(
            self.config.ANALYSIS_COOLDOWN_SECONDS,
            self.config.MAX_ANALYSES_PER_HOUR,
        )
        # Announcements run as background tasks so a slow broadcast cannot
        # occupy a frame-processing slot.
        self._notification_tasks: set[asyncio.Task] = set()
        self._budget = token_budget or TokenBudget(
            lambda: self.config.DAILY_TOKEN_BUDGET)

    def _emit(self, event_type: EventType, data: Dict[str, Any],
              frame_id: str | None = None) -> None:
        """Publish one event, tagging it with this service's camera."""
        if self.camera:
            self._event_sink.emit(event_type, data, frame_id, camera=self.camera)
        else:
            self._event_sink.emit(event_type, data, frame_id)

    @property
    def _tokens_used_today(self) -> int:
        return self._budget.used_today

    @_tokens_used_today.setter
    def _tokens_used_today(self, value: int) -> None:
        self._budget.used_today = int(value)

    @property
    def _token_day(self) -> Optional[date]:
        return self._budget.day

    @_token_day.setter
    def _token_day(self, value: Optional[date]) -> None:
        self._budget.day = value

    def cleanup(self):
        """Clean up service resources."""
        if self._close_dispatcher and hasattr(self, 'dispatcher'):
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
        if self._close_dispatcher:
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
        return self._budget.within(today)

    def _record_tokens(self, result: Dict[str, Any],
                       today: Optional[date] = None) -> int:
        """Add one analysis' token usage to today's running total."""
        used = int(result.get("input_tokens") or 0) + int(
            result.get("output_tokens") or 0)
        if used > 0:
            recorded = self._budget.record(used, today)
            if recorded and self._budget.limit > 0:
                self.logger.info(
                    "Token usage today: %d/%d",
                    self._budget.used_today, self._budget.limit)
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

    # One dot-only animal event per camera per interval: safely under
    # the dashboard's 15s hold, so a stationary animal keeps the dot
    # fresh without an event per processed frame. Species are collapsed
    # to generic "animal" (YOLO often mislabels the species entirely);
    # the raw detected label is kept only under raw_subject for debugging.
    ANIMAL_EVENT_INTERVAL_SECONDS = 5.0

    def _maybe_emit_animal(self, subjects, frame_shape, frame_id) -> None:
        """Emit a throttled dot-only event for gate-accepted animals.

        No image is saved, the vision analyzer is never called, and the
        notification dispatcher is never touched.
        """
        animals = [s for s in subjects if s.label != PERSON_LABEL]
        decision = self._animal_gate.observe(
            [s.box for s in animals], frame_shape)
        if not decision.passed:
            return
        now = time.monotonic()
        last = self._animal_event_at.get("animal")
        if last is not None and now - last < self.ANIMAL_EVENT_INTERVAL_SECONDS:
            return
        self._animal_event_at["animal"] = now
        self._emit(
            EventType.DETECTION,
            {
                "status": ANIMAL_SUBJECT,
                "subject": "animal",
                "raw_subject": sorted({s.label for s in animals})[0],
                "method": "yolo",
            },
            frame_id,
        )

    def _refresh_roi_policy(self) -> None:
        """Apply dashboard ROI edits without a restart.

        The per-camera switch and polygon are re-read from runtime settings;
        the gate is rebuilt only when the policy actually changes, and
        announce-only mode keeps the ROI out of the gate so people outside it
        are still captured and analysed.
        """
        spec = runtime_settings.roi(self.camera) or self.config.YOLO_ROI
        announce_only = runtime_settings.announce_roi_only(
            self.config.YOLO_ROI_ANNOUNCE_ONLY, self.camera)
        if spec == self._roi_spec and announce_only == self._announce_only:
            return
        try:
            roi = parse_roi(spec)
        except ValueError as exc:
            self.logger.warning(
                "Ignoring invalid YOLO_ROI %r: %s; using the configured value",
                spec, exc)
            roi = parse_roi(self.config.YOLO_ROI)
        self._roi_spec = spec
        self._announce_only = announce_only
        self._announce_roi = roi if announce_only else ()
        self._gate = PersonGate(
            min_height_ratio=self.config.YOLO_MIN_BOX_HEIGHT,
            roi=() if announce_only else roi,
            min_hits=self.config.YOLO_MIN_HITS,
            window=self.config.YOLO_HIT_WINDOW,
        )
        # Animals keep the ROI test but never the person min-height rule.
        self._animal_gate = PersonGate(
            min_height_ratio=0.0,
            roi=() if announce_only else roi,
            min_hits=self.config.YOLO_MIN_HITS,
            window=self.config.YOLO_HIT_WINDOW,
        )

    async def _observe_motion(self, first_boxes, first_frame) -> motion.MotionReading:
        """Collect a short burst and classify the nearest person's travel."""
        samples = [(_detection_boxes(first_boxes), _frame_shape(first_frame))]
        last_sequence = None
        frames_total = max(2, int(self.config.MOTION_BURST_FRAMES))
        for _ in range(frames_total - 1):
            await asyncio.sleep(max(0.0, float(self.config.MOTION_BURST_INTERVAL)))
            if self._frame_source is None:  # pragma: no cover - defensive
                break
            frame, sequence = self._frame_source()
            if frame is None or frame is first_frame or \
                    sequence == last_sequence:
                continue
            last_sequence = sequence
            detection = await asyncio.to_thread(
                self._detector, frame, self.config.YOLO_MODEL_PATH)
            samples.append(
                (_detection_boxes(detection), _frame_shape(frame)))
        reading = motion.classify(
            samples, self._door_roi, self.config.MOTION_MIN_CHANGE)
        self.logger.debug("Motion burst used %d sample(s)", len(samples))
        return reading

    async def process_frame_async(self, frame) -> bool:
        """Process single frame asynchronously."""
        # Input validation
        if frame is None:
            self.logger.error("Invalid frame provided")
            return False

        frame_id = new_frame_id()
        log = logging.LoggerAdapter(self.logger, {"frame_id": frame_id})

        try:
            self._refresh_roi_policy()
            # Quick detection with YOLOv8 (offloaded so the loop stays free):
            # one pass yields persons plus dot-only animals.
            detection = await asyncio.to_thread(
                self._detector, frame, self.config.YOLO_MODEL_PATH)
            subjects = _normalize_subjects(detection)
            shape = _frame_shape(frame)
            self._maybe_emit_animal(subjects, shape, frame_id)
            person_boxes = [s.box for s in subjects
                            if s.label == PERSON_LABEL]
            if isinstance(detection, bool):
                # A boolean detector reports no geometry, so skip ROI/size tests.
                decision = self._gate.observe(person_boxes, None)
            else:
                decision = self._gate.observe(person_boxes, shape)

            if not decision.passed:
                if person_boxes:
                    log.info("No qualifying person detected (YOLOv8: %s)",
                             decision.reason)
                self._emit(
                    EventType.DETECTION,
                    DetectionEvent(status="no_person", method="YOLO",
                                   reason=decision.reason).to_payload(),
                    frame_id,
                )
                return False

            boxes = list(decision.boxes)
            announces = _feet_in_roi(boxes, _frame_shape(frame),
                                     self._announce_roi)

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

            motion_sentence = ""
            if announces and self._frame_source is not None and \
                    runtime_settings.motion_detection_enabled(self.camera):
                reading = await self._observe_motion(boxes, frame)
                motion_sentence = motion.describe(reading)
                log.info(
                    "Burst motion: %s, door=%s, height=%+.2f, feet=%+.2f",
                    reading.direction, reading.door or "none",
                    reading.change, reading.feet_change)

            # Save frame to disk only when a person is detected and analyzed
            os.makedirs(self.image_dir, exist_ok=True)
            # Retention runs before the write so the new frame is never a victim.
            cleanup_old_images(self.image_dir, self.config.MAX_IMAGES,
                               self.config.MAX_IMAGE_BYTES)
            image_name = f"capture_{time.time_ns()}.jpg"
            image_path = save_frame(
                frame, self.image_dir,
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
                if motion_sentence:
                    announcement = _compose_announcement(
                        str(announcement), motion_sentence,
                        self.config.DESCRIPTION_MAX_CHARS)
                if announces:
                    self._emit(
                        EventType.DETECTION,
                        DetectionEvent(
                            status="person_confirmed",
                            description=announcement).to_payload(),
                        frame_id,
                    )
                    await self._handle_person_detected_async(
                        image_path, result, frame_id,
                        announcement=announcement)
                    return True

                log.info(
                    "Person confirmed outside YOLO_ROI; capture kept without "
                    "an announcement")
                self._emit(
                    EventType.DETECTION,
                    DetectionEvent(
                        status="person_outside_roi",
                        description=announcement).to_payload(),
                    frame_id,
                )
                await self._handle_person_detected_async(
                    image_path, result, frame_id,
                    announcement=announcement, notify=False)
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

    async def _handle_person_detected_async(
            self, image_path: str, result: Dict[str, Any],
            frame_id: str | None = None,
            announcement: str | None = None,
            notify: bool = True) -> None:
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

        if notify:
            self._track_notification(
                self._announce_async(detected_path, result, frame_id,
                                     announcement=announcement))

    async def _announce_async(self, detected_path: str,
                              result: Dict[str, Any],
                              frame_id: str | None = None,
                              announcement: str | None = None) -> None:
        """Send the notification and publish its outcome."""
        if announcement is None:
            announcement = result.get("announcement") or result.get(
                "description", "Person detection unknown")
        template = runtime_settings.message_template(
            self.config.message_template(), self.camera)
        message = template.format(
            desc=announcement, announcement=announcement,
            camera=self.camera or "camera")
        volume = runtime_settings.chromecast_volume(
            self.config.BROADCAST_VOLUME, self.camera)

        if not runtime_settings.notifications_enabled(self.camera):
            self.logger.info(
                "Announcements are disabled for %s; skipping: %s",
                self.camera or "all cameras", message)
            # Record the mute so the dashboard can explain the silence.
            self._emit(
                EventType.NOTIFICATION,
                NotificationEvent(
                    success=False,
                    message=message,
                    target=self.notification_target.value,
                    path=detected_path,
                    status=NOTIFICATION_MUTED,
                ).to_payload(),
                frame_id,
            )
            return

        if not runtime_settings.notifications_allowed_now(self.camera):
            self.logger.info(
                "Outside the broadcast schedule for %s; skipping: %s",
                self.camera or "all cameras", message)
            self._emit(
                EventType.NOTIFICATION,
                NotificationEvent(
                    success=False,
                    message=message,
                    target=self.notification_target.value,
                    path=detected_path,
                    status=NOTIFICATION_OUTSIDE_SCHEDULE,
                ).to_payload(),
                frame_id,
            )
            return

        success = await self.dispatcher.notify(
            message, self.notification_target, volume=volume)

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
