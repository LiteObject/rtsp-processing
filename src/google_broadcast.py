"""
google_broadcast.py

Broadcasts a text-to-speech message to a Google Hub or compatible Chromecast device.
"""

from typing import Optional
import asyncio
import logging
import os
import time
import urllib.parse
from typing import Set, Union
from uuid import uuid4

from dotenv import load_dotenv
import pychromecast
from zeroconf.asyncio import AsyncZeroconf
from pychromecast.discovery import CastBrowser, SimpleCastListener
from pychromecast.models import CastInfo, HostServiceInfo, MDNSServiceInfo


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
        timeout: Optional[float] = None) -> bool:
    """
    Sends a text-to-speech message directly to a Google Hub or compatible Chromecast device.

    Every blocking library call is offloaded with ``asyncio.to_thread`` and the
    whole operation is bounded by ``timeout`` (``CHROMECAST_TIMEOUT`` when not
    given), so a stalled device cannot freeze the caller's event loop.

    Args:
        message (str): The message to broadcast as speech.
        target_device_ip (str): The IP address of the target Google device.
        volume (float): Volume level (0.0 to 1.0). Default is 1.0.
        speech_rate (float): Speech rate multiplier used by the TTS URL.
        port (int): Port number for the Chromecast device. Default is 8009.
        friendly_name (str): Friendly name for the device (for logging).
        timeout (float, optional): Hard limit for the whole broadcast.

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

    if timeout is None:
        from .config import Config
        timeout = Config.CHROMECAST_TIMEOUT
    timeout = max(float(timeout), 1.0)

    logging.info("Broadcasting directly to %s (%s)...",
                 friendly_name, target_device_ip)

    # Create a new async zeroconf instance for the broadcast
    async_zconf = AsyncZeroconf()
    chromecast = None

    try:
        async with asyncio.timeout(timeout):
            # Create CastInfo for the known device
            services: Set[Union[HostServiceInfo, MDNSServiceInfo]] = {
                HostServiceInfo(target_device_ip, port)}
            cast_info = CastInfo(
                services=services,
                uuid=uuid4(),  # Generate a temporary UUID
                model_name="Unknown",
                friendly_name=friendly_name,
                host=target_device_ip,
                port=port,
                cast_type=None,
                manufacturer=None
            )

            logging.info("Connecting to %s (%s:%d)...",
                         friendly_name, target_device_ip, port)
            chromecast = await asyncio.to_thread(
                pychromecast.Chromecast, cast_info, zconf=async_zconf.zeroconf)

            # Wait for the device to be ready
            await asyncio.to_thread(chromecast.wait, timeout)
            logging.info("Connected successfully to %s", friendly_name)

            # Set volume after connection is established
            await asyncio.to_thread(chromecast.set_volume, volume)

            # Use better TTS URL with improved parameters
            tts_url = f"https://translate.google.com/translate_tts?ie=UTF-8&q={urllib.parse.quote(message)}&tl=en&client=tw-ob&ttsspeed={speech_rate}&total=1&idx=0"

            logging.info("Broadcasting message: '%s'", message)
            media_controller = chromecast.media_controller
            await asyncio.to_thread(media_controller.play_media, tts_url, 'audio/mpeg')

            # Wait for playback to complete
            await _wait_for_playback(media_controller, timeout)

        logging.info("Message broadcast successfully!")
        return True

    except TimeoutError:
        logging.error(
            "Google Hub broadcast timed out after %.1fs (%s)", timeout, friendly_name)
        return False
    except (ConnectionError, OSError, pychromecast.error.ChromecastConnectionError) as e:
        logging.error("Failed to broadcast message: %s", e)
        return False
    finally:
        if chromecast is not None:
            await _quit_app_async(chromecast)
        await async_zconf.async_close()


def send_message_to_google_hub(
        message: str,
        target_device_ip: str,
        volume: float = 1.0,
        speech_rate: float = 1.5,
        port: int = 8009,
        friendly_name: str = "Google Hub Device",
        timeout: Optional[float] = None) -> bool:
    """
    Synchronous wrapper for send_message_to_google_hub_async.

    Use this only from non-async code. Async callers must await the async
    version; blocking a running event loop is not supported and returns False.
    """
    coroutine = send_message_to_google_hub_async(
        message, target_device_ip, volume, speech_rate, port, friendly_name, timeout)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coroutine)

    coroutine.close()
    logging.error(
        "send_message_to_google_hub() cannot block inside a running event loop; "
        "await send_message_to_google_hub_async() instead")
    return False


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

    # Use parameters or fall back to .env or defaults
    resolved_device_ip = main_device_ip or os.getenv('GOOGLE_DEVICE_IP', '')
    if not resolved_device_ip:
        logging.error(
            "No Google device IP configured. Pass --ip or set GOOGLE_DEVICE_IP.")
        return

    volume = volume or float(os.getenv('GOOGLE_DEVICE_VOLUME', '1.0'))
    speech_rate = speech_rate or float(os.getenv('GOOGLE_SPEECH_RATE', '2.0'))
    friendly_name = friendly_name or os.getenv(
        'GOOGLE_DEVICE_NAME', 'Google Device')
    message = message or os.getenv(
        'GOOGLE_TEST_MESSAGE', 'Hello! This is a test message.')

    logging.info("Broadcasting to %s (%s)", resolved_device_ip, friendly_name)
    logging.info("Settings - Volume: %s, Speech rate: %sx",
                 volume, speech_rate)

    success = send_message_to_google_hub(
        message,
        resolved_device_ip,
        volume=volume,
        speech_rate=speech_rate,
        friendly_name=friendly_name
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

    # Use parameters or fall back to .env or defaults
    resolved_device_ip = main_device_ip or os.getenv('GOOGLE_DEVICE_IP', '')
    if not resolved_device_ip:
        logging.error(
            "No Google device IP configured. Pass --ip or set GOOGLE_DEVICE_IP.")
        return

    volume = volume or float(os.getenv('GOOGLE_DEVICE_VOLUME', '1.0'))
    speech_rate = speech_rate or float(os.getenv('GOOGLE_SPEECH_RATE', '2.0'))
    friendly_name = friendly_name or os.getenv(
        'GOOGLE_DEVICE_NAME', 'Google Device')
    message = message or os.getenv(
        'GOOGLE_TEST_MESSAGE', 'Hello! This is a test message.')

    logging.info("Broadcasting to %s (%s)", resolved_device_ip, friendly_name)
    logging.info("Settings - Volume: %s, Speech rate: %sx",
                 volume, speech_rate)

    success = await send_message_to_google_hub_async(
        message,
        resolved_device_ip,
        volume=volume,
        speech_rate=speech_rate,
        friendly_name=friendly_name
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

    import argparse
    parser = argparse.ArgumentParser(description='Google Cast TTS Broadcaster')
    parser.add_argument('--ip', help='Google device IP address')
    parser.add_argument('--volume', type=float, help='Volume (0.0-1.0)')
    parser.add_argument('--speed', type=float, help='Speech rate multiplier')
    parser.add_argument('--name', help='Device friendly name')
    parser.add_argument('--message', help='Message to broadcast')

    # Support positional IP argument for backward compatibility
    parser.add_argument('device_ip', nargs='?',
                        help='Google device IP (positional)')

    args = parser.parse_args()

    # Use --ip flag or positional argument
    device_ip = args.ip or args.device_ip

    start_time = time.time()
    main(device_ip, args.volume, args.speed, args.name, args.message)
    print(f"Total execution time: {time.time() - start_time:.2f} seconds")
