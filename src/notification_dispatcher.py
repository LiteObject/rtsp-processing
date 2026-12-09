"""
notification_dispatcher.py

Cross-platform notification dispatcher for local speakers and Google Hub devices.

The pipeline awaits :meth:`NotificationDispatcher.notify`, which never blocks
the event loop: local speech runs in a worker thread and Cast calls use their
async API. :meth:`NotificationDispatcher.dispatch` is a thin blocking adapter
for scripts.
"""

import asyncio
import logging
import os
import platform
import subprocess
import threading
import time
from abc import ABC, abstractmethod
from enum import Enum
from typing import Dict, List, Optional, Tuple

from . import runtime_settings
from .tts_service import TTSService


class NotificationTarget(Enum):
    """Enumeration of possible notification targets."""
    LOCAL_SPEAKER = "local_speaker"
    GOOGLE_HUB = "google_hub"
    BOTH = "both"


def target_from_config(value: str) -> NotificationTarget:
    """Map a ``NOTIFICATION_TARGET`` string to an enum member."""
    try:
        return NotificationTarget((value or "").strip().lower())
    except ValueError:
        logging.warning(
            "Unknown NOTIFICATION_TARGET %r; falling back to both", value)
        return NotificationTarget.BOTH


class NotificationProvider(ABC):
    """Abstract base class for notification providers."""

    @abstractmethod
    async def send_notification_async(
            self, message: str, volume: Optional[float] = None) -> bool:
        """Send a notification without blocking the event loop.

        Args:
            message (str): The message to send.
            volume (float, optional): Per-announcement volume override.
        Returns:
            bool: True if the notification was sent successfully, False otherwise.
        """
        raise NotImplementedError

    def send_notification(self, message: str,
                          volume: Optional[float] = None) -> bool:
        """Blocking adapter for scripts that do not run an event loop."""
        return asyncio.run(self.send_notification_async(message, volume))


class LocalSpeakerProvider(NotificationProvider):
    """Cross-platform local speaker TTS provider."""

    def __init__(self, tts_service: Optional[TTSService] = None):
        """Initialize the local speaker provider and TTS engine."""
        self.tts_service = tts_service or TTSService()
        logging.info("Initialized TTS service for local notifications")

    async def send_notification_async(
            self, message: str, volume: Optional[float] = None) -> bool:
        """Speak the message on a worker thread so the loop keeps running."""
        return await asyncio.to_thread(self._speak, message, volume)

    def _speak(self, message: str,
               volume: Optional[float] = None) -> bool:
        """Generate and play speech; always removes the temporary audio file."""
        audio_file = None
        try:
            # Generate audio with speed=2.0 for faster alerts
            audio_file = self.tts_service.generate(
                message,
                method="pyttsx3",  # Prefer local TTS for speed
                speed=2.0,
                volume=volume if volume is not None else 1.0,
            )
            if not audio_file:
                return False
            if not self._play_audio_file(audio_file):
                return False

            logging.info("Local TTS notification sent: %s", message)
            return True
        except (RuntimeError, AttributeError, ImportError, OSError) as e:
            logging.error("Failed to send local notification: %s", e)
            return False
        finally:
            if audio_file:
                try:
                    os.remove(audio_file)
                except OSError:
                    pass

    def _play_audio_file(self, audio_file: str) -> bool:
        """Play an audio file without opening a media player window."""
        system = platform.system()
        try:
            if system == "Windows":
                # winsound plays WAVs in-process; os.startfile would launch the
                # default audio app (e.g. Windows Media Player) with a window.
                if audio_file.lower().endswith(".wav"):
                    import winsound
                    winsound.PlaySound(audio_file, winsound.SND_FILENAME)
                    return True
                start_file = getattr(os, "startfile", None)
                if start_file is None:
                    raise OSError("os.startfile is unavailable")
                start_file(audio_file)
                return True

            player = "afplay" if system == "Darwin" else "aplay"
            subprocess.run([player, audio_file], check=True)
            return True
        except (OSError, RuntimeError, subprocess.CalledProcessError) as e:
            logging.error("Failed to play audio file: %s", e)
            return False


class GoogleHubProvider(NotificationProvider):
    """Google Hub/Chromecast TTS provider."""

    def __init__(self, device_ip: str, friendly_name: str = "Google Device",
                 volume: float = 1.0, speech_rate: Optional[float] = None):
        """Initialize the Google Hub provider.
        Args:
            device_ip (str): The IP address of the Google Hub device.
            friendly_name (str): The friendly name of the device.
            volume (float): The broadcast volume (0.0 to 1.0).
            speech_rate (float, optional): Speech rate for the Google TTS URL.
        """
        self.device_ip = device_ip
        self.friendly_name = friendly_name
        self.volume = volume
        if speech_rate is None:
            from .config import Config
            speech_rate = Config.SPEECH_RATE
        self.speech_rate = speech_rate

    def _resolve_volume(self, volume: Optional[float]) -> float:
        """Prefer the per-camera volume; fall back to the global switch."""
        if volume is not None:
            return float(volume)
        return runtime_settings.chromecast_volume(self.volume)

    async def send_notification_async(
            self, message: str, volume: Optional[float] = None) -> bool:
        """Broadcast through the asynchronous Cast client."""
        from .google_broadcast import send_message_to_google_hub_async

        try:
            success = await send_message_to_google_hub_async(
                message,
                self.device_ip,
                volume=self._resolve_volume(volume),
                speech_rate=self.speech_rate,
                friendly_name=self.friendly_name,
            )
        except (ImportError, RuntimeError, ValueError, OSError) as e:
            logging.error("Google Hub notification failed: %s", e)
            return False

        if success:
            logging.info("Google Hub notification sent: %s", message)
        return success

    def send_notification(self, message: str,
                          volume: Optional[float] = None) -> bool:
        """Blocking adapter for scripts."""
        from .google_broadcast import send_message_to_google_hub

        return send_message_to_google_hub(
            message,
            self.device_ip,
            volume=self._resolve_volume(volume),
            speech_rate=self.speech_rate,
            friendly_name=self.friendly_name,
        )


class NotificationDispatcher:
    """Main notification dispatcher that routes messages to configured targets.

    ``notify`` is the single code path: it resolves the target, applies
    duplicate filtering keyed by (message, target), and fans out to the
    selected providers concurrently. ``dispatch`` wraps it for sync callers.
    """

    DEDUP_WINDOW_SECONDS = 5.0

    def __init__(
            self,
            google_device_ip: str = "",
            google_device_name: str = "Google Device",
            volume: Optional[float] = None,
            default_target: Optional[NotificationTarget] = None,
            providers: Optional[Dict[NotificationTarget, NotificationProvider]] = None,
            dedup_window: Optional[float] = None):
        """Initialize the notification dispatcher and configure providers.
        Args:
            google_device_ip (str, optional): The IP address of the Google Hub device.
            google_device_name (str, optional): The friendly name of the Google Hub device.
            volume (float, optional): The broadcast volume. If None, uses config.BROADCAST_VOLUME.
            default_target (NotificationTarget, optional): Target used when callers omit one.
            providers (dict, optional): Pre-built providers; overrides the defaults.
            dedup_window (float, optional): Seconds during which repeats are suppressed.
        """
        if providers is None:
            providers = {
                NotificationTarget.LOCAL_SPEAKER: LocalSpeakerProvider()
            }
            if google_device_ip:
                if volume is None:
                    from .config import Config
                    volume = Config.BROADCAST_VOLUME
                providers[NotificationTarget.GOOGLE_HUB] = GoogleHubProvider(
                    google_device_ip, google_device_name, volume,
                    speech_rate=Config.SPEECH_RATE,
                )
        self.providers: Dict[NotificationTarget, NotificationProvider] = dict(
            providers)

        if default_target is None:
            from .config import Config
            default_target = target_from_config(Config.NOTIFICATION_TARGET)
        self.default_target = default_target

        self.dedup_window = (
            self.DEDUP_WINDOW_SECONDS if dedup_window is None else float(dedup_window))
        self._recent: Dict[Tuple[str, str], float] = {}
        self._lock = threading.Lock()

    async def notify(self, message: str,
                     target: Optional[NotificationTarget] = None,
                     volume: Optional[float] = None) -> bool:
        """Announce a message to the target, suppressing recent duplicates.

        Args:
            message (str): The message to send.
            target (NotificationTarget, optional): Defaults to ``default_target``.
            volume (float, optional): Per-announcement volume; providers fall
                back to the runtime/global volume when None.
        Returns:
            bool: True when every selected provider reported success.
        """
        if not isinstance(message, str) or not message.strip():
            logging.error("Empty message provided")
            return False
        message = message.strip()

        if isinstance(target, str):
            target = target_from_config(target)
        target = target or self.default_target

        providers = self._providers_for(target)
        if not providers:
            logging.error("Target %s is not configured", target.value)
            return False

        if self._is_duplicate(message, target):
            logging.info("Skipping duplicate message for %s: %s",
                         target.value, message)
            return True

        results = await asyncio.gather(
            *(provider.send_notification_async(message, volume)
              for provider in providers),
            return_exceptions=True,
        )

        overall_success = True
        for provider, result in zip(providers, results, strict=False):
            if isinstance(result, Exception):
                logging.error("%s notification failed: %s",
                              type(provider).__name__, result)
                overall_success = False
            elif not result:
                logging.error("%s notification reported failure",
                              type(provider).__name__)
                overall_success = False
        return overall_success

    def dispatch(self, message: str,
                 target: Optional[NotificationTarget] = None,
                 volume: Optional[float] = None) -> bool:
        """Blocking adapter for scripts.

        Async callers must ``await notify(...)``; blocking a running loop is not
        supported and returns False.
        """
        coroutine = self.notify(message, target, volume=volume)
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(coroutine)

        coroutine.close()
        logging.error(
            "dispatch() cannot block inside a running event loop; await notify() instead")
        return False

    async def test_all_providers(self, message: str = "Notification system test") -> Dict[NotificationTarget, bool]:
        """Send a test announcement to every configured provider."""
        results: Dict[NotificationTarget, bool] = {}
        for target, provider in self.providers.items():
            logging.info("Testing %s...", target.value)
            results[target] = await provider.send_notification_async(message)
        return results

    def _providers_for(self, target: NotificationTarget) -> List[NotificationProvider]:
        """Resolve a target to the providers that should run concurrently."""
        if target == NotificationTarget.BOTH:
            order = (NotificationTarget.LOCAL_SPEAKER,
                     NotificationTarget.GOOGLE_HUB)
            return [self.providers[item] for item in order if item in self.providers]
        provider = self.providers.get(target)
        return [provider] if provider is not None else []

    def _is_duplicate(self, message: str, target: NotificationTarget) -> bool:
        """Return True if the same message was sent to the same target recently."""
        key = (" ".join(message.split()).casefold(), target.value)
        now = time.monotonic()
        with self._lock:
            for existing, seen_at in list(self._recent.items()):
                if now - seen_at >= self.dedup_window:
                    del self._recent[existing]

            last_seen = self._recent.get(key)
            if last_seen is not None and now - last_seen < self.dedup_window:
                return True

            self._recent[key] = now
            return False

    def cleanup(self) -> None:
        """Release dispatcher resources; providers currently hold none."""
        logging.debug("Notification dispatcher cleaned up")

    async def aclose(self) -> None:
        """Close async resources such as reused Cast connections."""
        from .google_broadcast import aclose_cast_connections

        await aclose_cast_connections()

    def __enter__(self):
        """Context manager entry."""
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit with cleanup."""
        self.cleanup()
