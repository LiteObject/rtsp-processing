"""
google_broadcast.py

Broadcasts a text-to-speech message to a Google Hub or compatible Chromecast device.
"""

from typing import Any, Optional
import asyncio
import contextlib
import functools
import logging
import os
import random
import shutil
import socket
import tempfile
import threading
import time
import urllib.parse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from typing import Set, Union
from uuid import NAMESPACE_DNS, UUID, uuid5

from dotenv import load_dotenv
import pychromecast
from zeroconf.asyncio import AsyncZeroconf
from pychromecast.discovery import CastBrowser, SimpleCastListener
from pychromecast.models import CastInfo, HostServiceInfo, MDNSServiceInfo


_DEVICE_UUIDS: dict[str, UUID] = {}
_CONNECTIONS: dict[str, tuple[Any, float]] = {}


def remember_device(host: str, cast_uuid: Optional[UUID],
                    model_name: Optional[str] = None) -> None:
    """Cache the real Cast UUID discovered on the network (NOT-09)."""
    if host and cast_uuid:
        _DEVICE_UUIDS[host] = cast_uuid
        logging.debug("Remembered cast %s as %s (%s)",
                      host, cast_uuid, model_name or "unknown model")


def device_uuid(host: str, port: int = 8009) -> UUID:
    """Return the discovered UUID, or a stable one derived from the address."""
    return _DEVICE_UUIDS.get(host) or uuid5(NAMESPACE_DNS, f"{host}:{port}")


def _connection_alive(chromecast: Any) -> bool:
    """Return False only when the cached socket reports it is disconnected."""
    client = getattr(chromecast, "socket_client", None)
    connected = getattr(client, "is_connected", None)
    return True if connected is None else bool(connected)


def _cached_connection(key: str) -> Optional[Any]:
    """Return a live cached connection that has not exceeded its TTL."""
    entry = _CONNECTIONS.get(key)
    if entry is None:
        return None
    chromecast, expires_at = entry
    if time.monotonic() >= expires_at or not _connection_alive(chromecast):
        _CONNECTIONS.pop(key, None)
        return None
    logging.info("Reusing the existing Cast connection for %s", key)
    return chromecast


def _cache_connection(key: str, chromecast: Any, ttl: float) -> None:
    if ttl <= 0:
        return
    _CONNECTIONS[key] = (chromecast, time.monotonic() + ttl)


async def _open_connection(cast_info: CastInfo, zconf,
                           retries: int = 0,
                           backoff: float = 0.5) -> Any:
    """Connect to a Cast device, retrying transient failures with jitter."""
    last_error: Optional[BaseException] = None
    for attempt in range(retries + 1):
        try:
            return await asyncio.to_thread(
                pychromecast.Chromecast, cast_info, zconf=zconf)
        except (ConnectionError, OSError,
                pychromecast.error.ChromecastConnectionError) as exc:
            last_error = exc
            if attempt >= retries:
                break
            delay = backoff * (2 ** attempt) + random.uniform(0, backoff)
            logging.warning(
                "Cast connection attempt %d failed (%s); retrying in %.2fs",
                attempt + 1, exc, delay)
            await asyncio.sleep(delay)
    raise last_error  # type: ignore[misc]


async def aclose_cast_connections() -> None:
    """Close connections kept open by ``CAST_KEEP_CONNECTION``."""
    connections = [entry[0] for entry in _CONNECTIONS.values()]
    _CONNECTIONS.clear()
    for chromecast in connections:
        await _quit_app_async(chromecast)


class CollectingCastListener(SimpleCastListener):
    """
    Custom listener for collecting Chromecast devices during discovery.

    Extends SimpleCastListener to track discovered devices and provide
    access to device information through the browser's device registry.
    """

    def __init__(self):
        """Initialize the listener with empty device list and service tracking."""
        super().__init__()
        self.devices = []
        self.seen_services = set()
        self.browser: CastBrowser | None = None  # Will be set by the discover function

    def add_service(self, _zconf, _type_, name):
        """
        Called when a new mDNS service is discovered.

        Args:
            _zconf: Zeroconf instance (unused)
            _type_: Service type (unused)
            name (str): Service name
        """
        logging.debug("add_service called: %s", name)
        self.seen_services.add(name)

    def add_cast(self, uuid, service):
        """
        Called when a new Chromecast device is discovered and resolved.

        Creates a MockCast object for the discovered device and adds it
        to the devices list if not already present.

        Args:
            uuid (str): Unique identifier for the device
            service: Service information (unused)
        """
        super().add_cast(uuid, service)
        # Get the cast info from the browser's devices dictionary
        if self.browser and uuid in self.browser.devices:
            cast_info = self.browser.devices[uuid]
            # Create a mock cast object with cast_info

            class MockCast:
                """
                Mock Chromecast object that holds cast_info and uuid.

                Provides a lightweight representation of a discovered device
                without establishing a full connection.
                """

                def __init__(self, cast_info):
                    """
                    Initialize mock cast with device information.

                    Args:
                        cast_info: CastInfo object containing device details
                    """
                    self.cast_info = cast_info
                    self.uuid = uuid

            cast = MockCast(cast_info)
            if cast not in self.devices:
                logging.debug("Device resolved and added: %s (%s)",
                              cast_info.friendly_name, cast_info.host)
                self.devices.append(cast)
        else:
            logging.debug(
                "add_cast called but cast not found in browser.devices for uuid: %s, service: %s", uuid, service)

    def remove_service(self, _zconf, _type_, name):
        """
        Called when an mDNS service is removed from the network.

        Args:
            _zconf: Zeroconf instance (unused)
            _type_: Service type (unused)
            name (str): Service name
        """
        logging.debug("remove_service called: %s", name)

    def update_service(self, _zconf, _type_, name):
        """
        Called when an mDNS service is updated.

        Args:
            _zconf: Zeroconf instance (unused)
            _type_: Service type (unused)
            name (str): Service name
        """
        logging.debug("update_service called: %s", name)


class MediaStatusListener:
    """
    Listener for media status updates from the Chromecast device.
    Tracks when the message starts and finishes playing.
    """

    def __init__(self) -> None:
        """Initializes the MediaStatusListener."""
        self.message_played = False

    def new_media_status(self, status) -> None:
        """
        Callback for new media status events.

        Args:
            status: The media status object from pychromecast.
        """
        if status.player_state == "PLAYING":
            logging.info("Message is now playing.")
        elif status.player_state == "IDLE":
            logging.info("Message playback has finished.")
            self.message_played = True


async def discover_all_chromecasts_async():
    """
    Discover and list all available Chromecast devices on the network using async zeroconf.

    Uses CastBrowser with a custom listener to discover Google Cast devices.
    Waits 15 seconds for comprehensive device discovery, which is optimized
    for Windows environments where mDNS discovery can be slower.

    Returns:
        dict: Dictionary mapping device IP addresses to MockCast objects.
              Format: {ip_address: MockCast_object}

    Note:
        If no devices are found, provides troubleshooting tips for common
        network configuration issues, especially on Windows systems.
    """
    logging.info("Starting device discovery with CastBrowser...")

    listener = CollectingCastListener()
    async_zconf = AsyncZeroconf()
    browser = CastBrowser(listener, async_zconf.zeroconf)

    # Set the browser reference so the listener can access devices
    listener.browser = browser

    try:
        browser.start_discovery()
        # Increase timeout for more robust discovery, especially on Windows
        discovery_timeout = 15
        logging.info("Waiting %d seconds for device discovery...",
                     discovery_timeout)
        await asyncio.sleep(discovery_timeout)
    finally:
        browser.stop_discovery()
        await async_zconf.async_close()

    chromecasts = listener.devices

    if chromecasts:
        logging.info("Found %d device(s):", len(chromecasts))
        for cast in chromecasts:
            remember_device(cast.cast_info.host, cast.cast_info.uuid,
                            cast.cast_info.model_name)
            logging.info("  - %s: %s (%s)",
                         cast.cast_info.host,
                         cast.cast_info.friendly_name,
                         cast.cast_info.model_name)
    else:
        logging.warning("No Chromecast devices found on the network.\n"
                        "Troubleshooting tips:\n"
                        "- Ensure your computer and Google devices are on the same WiFi network.\n"
                        "- Disable VPNs and check firewall settings.\n"
                        "- On Windows, mDNS/zeroconf may be blocked by network configuration.\n"
                        "- Try running as administrator or on a different OS if possible.\n"
                        "- Use 'python -m pip show pychromecast zeroconf' to verify package versions.")

    return {cast.cast_info.host: cast for cast in chromecasts}


class _QuietAudioHandler(SimpleHTTPRequestHandler):
    """Serve audio files without writing access logs to stderr."""

    def log_message(self, fmt, *args):  # noqa: A003 - stdlib signature
        logging.debug("Cast audio request: " + fmt, *args)


class LocalAudioServer:
    """Serve a temporary audio directory to the LAN for a Cast device.

    Chromecast fetches media over HTTP, so locally generated speech is exposed
    on the LAN for the duration of the announcement instead of being fetched
    from a third-party TTS endpoint.
    """

    def __init__(self, directory: str, host: Optional[str] = None):
        self.directory = directory
        self.host = host
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    def __enter__(self) -> str:
        handler = functools.partial(
            _QuietAudioHandler, directory=self.directory)
        self._server = ThreadingHTTPServer(("0.0.0.0", 0), handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever, name="cast-audio", daemon=True)
        self._thread.start()
        host = self.host or detect_lan_ip()
        port = self._server.server_address[1]
        logging.info("Serving cast audio from http://%s:%d/", host, port)
        return f"http://{host}:{port}"

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None


def detect_lan_ip() -> str:
    """Return the host's LAN address, or loopback when it cannot be resolved."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))  # no packets are sent for UDP
            return str(sock.getsockname()[0])
    except OSError:
        return "127.0.0.1"


def _generate_local_audio(message: str, directory: str) -> Optional[str]:
    """Render speech locally and move it into the served directory."""
    try:
        from .tts_service import TTSService

        generated = TTSService().generate(
            message, method="pyttsx3", speed=1.0)
        if not generated:
            logging.error(
                "Local audio source is configured but pyttsx3 could not generate audio")
            return None
        target = os.path.join(directory, os.path.basename(generated))
        shutil.move(generated, target)
        return target
    except (OSError, RuntimeError, ImportError) as exc:
        logging.error("Local audio generation failed: %s", exc)
        return None


async def _quit_app_async(chromecast, timeout: float = 5.0) -> None:
    """Disconnect from the device without blocking the event loop."""
    try:
        async with asyncio.timeout(timeout):
            await asyncio.to_thread(chromecast.quit_app)
    except (TimeoutError, AttributeError, ConnectionError, OSError):
        pass


async def _wait_for_playback(controller, timeout: float) -> None:
    """Poll media status until playback ends or the timeout expires.

    ``MediaController.block_until_active`` blocks the calling thread, so the
    poll runs on the event loop with ``asyncio.sleep`` between checks.
    """
    deadline = time.monotonic() + timeout
    started = False
    while time.monotonic() < deadline:
        try:
            state = controller.status.player_state
        except (AttributeError, ConnectionError):
            return
        if state in ("BUFFERING", "PLAYING"):
            started = True
        elif started:
            return
        await asyncio.sleep(0.25)

    if not started:
        logging.warning("Media did not start playing within %.1fs", timeout)


async def send_message_to_google_hub_async(
        message: str,
        target_device_ip: str,
        volume: float = 1.0,
        speech_rate: float = 1.5,
        port: int = 8009,
        friendly_name: str = "Google Hub Device",
        timeout: Optional[float] = None,
        audio_source: Optional[str] = None) -> bool:
    """
    Sends a text-to-speech message directly to a Google Hub or compatible Chromecast device.

    Every blocking library call is offloaded with ``asyncio.to_thread`` and the
    whole operation is bounded by ``timeout`` (``CHROMECAST_TIMEOUT`` when not
    given), so a stalled device cannot freeze the caller's event loop.

    Args:
        message (str): The message to broadcast as speech.
        target_device_ip (str): The IP address of the target Google device.
        volume (float): Volume level (0.0 to 1.0). Default is 1.0.
        speech_rate (float): Speech rate multiplier used by the Google TTS URL.
        port (int): Port number for the Chromecast device. Default is 8009.
        friendly_name (str): Friendly name for the device (for logging).
        timeout (float, optional): Hard limit for the whole broadcast.
        audio_source (str, optional): ``google_tts`` (default) or ``local`` to
            synthesize speech locally and serve it to the device over the LAN.

    Returns:
        bool: True if message was broadcast successfully, False otherwise.
    """
    # Input validation
    if not isinstance(message, str) or not message.strip():
        logging.error("Invalid message provided")
        return False

    if not isinstance(target_device_ip, str) or not target_device_ip.strip():
        logging.error("Invalid device IP provided")
        return False

    if not isinstance(volume, (int, float)) or not 0.0 <= volume <= 1.0:
        logging.error("Volume must be between 0.0 and 1.0")
        return False

    from .config import Config

    if timeout is None:
        timeout = Config.CHROMECAST_TIMEOUT
    timeout = max(float(timeout), 1.0)

    source = (audio_source or Config.CAST_AUDIO_SOURCE).strip().lower()
    if source not in {"google_tts", "local"}:
        logging.error("Unknown CAST_AUDIO_SOURCE %r; use google_tts or local",
                      source)
        return False

    audio_directory = None
    audio_context = contextlib.ExitStack()
    try:
        if source == "local":
            audio_directory = tempfile.mkdtemp(prefix="cast-audio-")
            audio_path = _generate_local_audio(message, audio_directory)
            if audio_path is None:
                return False
            base_url = audio_context.enter_context(
                LocalAudioServer(audio_directory, Config.CAST_AUDIO_HOST))
            audio_url = f"{base_url}/{urllib.parse.quote(os.path.basename(audio_path))}"
            content_type = "audio/wav"
        else:
            audio_url = (
                "https://translate.google.com/translate_tts?ie=UTF-8"
                f"&q={urllib.parse.quote(message)}&tl=en&client=tw-ob"
                f"&ttsspeed={speech_rate}&total=1&idx=0")
            content_type = "audio/mpeg"

        logging.info("Broadcasting directly to %s (%s)...",
                     friendly_name, target_device_ip)

        # Create a new async zeroconf instance for the broadcast
        async_zconf = AsyncZeroconf()
        chromecast = None
        keep_connection = bool(Config.CAST_KEEP_CONNECTION)
        connection_key = f"{target_device_ip}:{port}"
        retained = False

        try:
            if keep_connection:
                chromecast = _cached_connection(connection_key)

            async with asyncio.timeout(timeout):
                if chromecast is None:
                    # Create CastInfo for the known device
                    services: Set[Union[HostServiceInfo, MDNSServiceInfo]] = {
                        HostServiceInfo(target_device_ip, port)}
                    cast_info = CastInfo(
                        services=services,
                        uuid=device_uuid(target_device_ip, port),
                        model_name="Unknown",
                        friendly_name=friendly_name,
                        host=target_device_ip,
                        port=port,
                        cast_type=None,
                        manufacturer=None
                    )

                    logging.info("Connecting to %s (%s:%d)...",
                                 friendly_name, target_device_ip, port)
                    chromecast = await _open_connection(
                        cast_info, async_zconf.zeroconf,
                        retries=Config.CAST_CONNECT_RETRIES)

                    # Wait for the device to be ready
                    await asyncio.to_thread(chromecast.wait, timeout)
                    logging.info("Connected successfully to %s", friendly_name)

                # Set volume after connection is established
                await asyncio.to_thread(chromecast.set_volume, volume)

                logging.info("Broadcasting message: '%s'", message)
                media_controller = chromecast.media_controller
                await asyncio.to_thread(
                    media_controller.play_media, audio_url, content_type)

                # Wait for playback to complete
                await _wait_for_playback(media_controller, timeout)

            logging.info("Message broadcast successfully!")
            if keep_connection and chromecast is not None:
                _cache_connection(
                    connection_key, chromecast, Config.CAST_CONNECTION_TTL)
                retained = True
            return True

        except TimeoutError:
            logging.error(
                "Google Hub broadcast timed out after %.1fs (%s)", timeout, friendly_name)
            return False
        except (ConnectionError, OSError, pychromecast.error.ChromecastConnectionError) as e:
            logging.error("Failed to broadcast message: %s", e)
            return False
        finally:
            if chromecast is not None and not retained:
                _CONNECTIONS.pop(connection_key, None)
                await _quit_app_async(chromecast)
            await async_zconf.async_close()
    finally:
        audio_context.close()
        if audio_directory:
            shutil.rmtree(audio_directory, ignore_errors=True)


def send_message_to_google_hub(
        message: str,
        target_device_ip: str,
        volume: float = 1.0,
        speech_rate: float = 1.5,
        port: int = 8009,
        friendly_name: str = "Google Hub Device",
        timeout: Optional[float] = None,
        audio_source: Optional[str] = None) -> bool:
    """
    Synchronous wrapper for send_message_to_google_hub_async.

    Use this only from non-async code. Async callers must await the async
    version; blocking a running event loop is not supported and returns False.
    """
    coroutine = send_message_to_google_hub_async(
        message, target_device_ip, volume, speech_rate, port, friendly_name,
        timeout, audio_source)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coroutine)

    coroutine.close()
    logging.error(
        "send_message_to_google_hub() cannot block inside a running event loop; "
        "await send_message_to_google_hub_async() instead")
    return False


def _resolve_broadcast_settings(
        main_device_ip: Optional[str],
        volume: Optional[float],
        speech_rate: Optional[float],
        friendly_name: Optional[str],
        message: Optional[str]) -> Optional[tuple[str, float, float, str, str]]:
    """Resolve CLI arguments against one config source; None when unusable."""
    from .config import Config

    device_ip = (main_device_ip or Config.GOOGLE_DEVICE_IP or "").strip()
    if not device_ip:
        logging.error(
            "No Google device IP configured. Pass --ip or set GOOGLE_DEVICE_IP.")
        return None

    resolved_volume = Config.BROADCAST_VOLUME if volume is None else volume
    if not 0.0 <= resolved_volume <= 1.0:
        logging.error("Volume must be between 0.0 and 1.0")
        return None

    resolved_rate = Config.SPEECH_RATE if speech_rate is None else speech_rate
    resolved_name = friendly_name or Config.GOOGLE_DEVICE_NAME
    resolved_message = message or os.getenv(
        "GOOGLE_TEST_MESSAGE") or "Hello! This is a test message."
    return device_ip, resolved_volume, resolved_rate, resolved_name, resolved_message


def main(main_device_ip: Optional[str] = None,
         volume: Optional[float] = None,
         speech_rate: Optional[float] = None,
         friendly_name: Optional[str] = None,
         message: Optional[str] = None) -> None:
    """
    Example usage and testing of google_broadcast functionality with full parameter support.
    """
    # Setup logging
    logging.basicConfig(level=logging.INFO,
                        format='%(asctime)s - %(levelname)s - %(message)s')

    # Load environment variables
    load_dotenv()

    settings = _resolve_broadcast_settings(
        main_device_ip, volume, speech_rate, friendly_name, message)
    if settings is None:
        return
    resolved_device_ip, resolved_volume, resolved_rate, resolved_name, resolved_message = settings

    logging.info("Broadcasting to %s (%s)", resolved_device_ip, resolved_name)
    logging.info("Settings - Volume: %s, Speech rate: %sx",
                 resolved_volume, resolved_rate)

    success = send_message_to_google_hub(
        resolved_message,
        resolved_device_ip,
        volume=resolved_volume,
        speech_rate=resolved_rate,
        friendly_name=resolved_name
    )

    if success:
        logging.info("Broadcast completed successfully!")
    else:
        logging.error("Broadcast failed!")


async def main_async(
        main_device_ip: Optional[str] = None,
        volume: Optional[float] = None,
        speech_rate: Optional[float] = None,
        friendly_name: Optional[str] = None,
        message: Optional[str] = None) -> None:
    """
    Async example usage and testing of google_broadcast functionality.
    Use this when calling from async contexts.
    """
    # Setup logging
    logging.basicConfig(level=logging.INFO,
                        format='%(asctime)s - %(levelname)s - %(message)s')

    # Load environment variables
    load_dotenv()

    settings = _resolve_broadcast_settings(
        main_device_ip, volume, speech_rate, friendly_name, message)
    if settings is None:
        return
    resolved_device_ip, resolved_volume, resolved_rate, resolved_name, resolved_message = settings

    logging.info("Broadcasting to %s (%s)", resolved_device_ip, resolved_name)
    logging.info("Settings - Volume: %s, Speech rate: %sx",
                 resolved_volume, resolved_rate)

    success = await send_message_to_google_hub_async(
        resolved_message,
        resolved_device_ip,
        volume=resolved_volume,
        speech_rate=resolved_rate,
        friendly_name=resolved_name
    )

    if success:
        logging.info("Broadcast completed successfully!")
    else:
        logging.error("Broadcast failed!")


if __name__ == "__main__":

    # Basic - uses .env
    # python src\google_broadcast.py

    # Override IP only
    # python src\google_broadcast.py --ip 192.168.1.100

    # Override multiple settings
    # python src\google_broadcast.py --ip 192.168.1.100 --volume 0.8 --speed 2.5

    # Custom message
    # python src\google_broadcast.py --message "Alert: Motion detected!"

    # Positional IP (backward compatible)
    # python src\google_broadcast.py 192.168.1.100

    # List devices (NOT-10)
    # python src\google_broadcast.py --discover

    import argparse
    parser = argparse.ArgumentParser(description='Google Cast TTS Broadcaster')
    parser.add_argument('--ip', help='Google device IP address')
    parser.add_argument('--volume', type=float, help='Volume (0.0-1.0)')
    parser.add_argument('--speed', type=float, help='Speech rate multiplier')
    parser.add_argument('--name', help='Device friendly name')
    parser.add_argument('--message', help='Message to broadcast')
    parser.add_argument('--discover', action='store_true',
                        help='List Chromecast devices on the network and exit')

    # Support positional IP argument for backward compatibility
    parser.add_argument('device_ip', nargs='?',
                        help='Google device IP (positional)')

    args = parser.parse_args()

    if args.discover:
        asyncio.run(discover_all_chromecasts_async())
    else:
        # Use --ip flag or positional argument
        device_ip = args.ip or args.device_ip

        start_time = time.time()
        main(device_ip, args.volume, args.speed, args.name, args.message)
        print(f"Total execution time: {time.time() - start_time:.2f} seconds")
