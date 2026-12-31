"""
Health checks for external dependencies.
"""
import asyncio
import functools
import logging
import socket
import cv2
import aiohttp
from typing import Dict

from .config import Config
from .stream_reader import open_rtsp_capture


async def check_openai_api() -> bool:
    """Check if OpenAI API is accessible."""
    if not Config.OPENAI_API_KEY:
        logging.warning("OpenAI API key not configured")
        return False

    try:
        timeout = aiohttp.ClientTimeout(total=5)
        headers = {"Authorization": f"Bearer {Config.OPENAI_API_KEY}"}

        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get("https://api.openai.com/v1/models", headers=headers) as response:
                return response.status == 200
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
        logging.error("OpenAI API health check failed: %s", e)
        return False


async def check_ollama_api() -> bool:
    """Check if the configured Ollama host answers its model list endpoint."""
    host = (Config.OLLAMA_HOST or "").rstrip("/")
    if not host:
        logging.warning("Ollama host not configured")
        return False

    try:
        timeout = aiohttp.ClientTimeout(total=5)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(f"{host}/api/tags") as response:
                return response.status == 200
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
        logging.error("Ollama health check failed: %s", e)
        return False


async def check_deepseek_api() -> bool:
    """Probe the DeepSeek model list endpoint (no tokens are spent)."""
    if not Config.DEEPSEEK_API_KEY:
        logging.warning("DeepSeek API key not configured")
        return False

    try:
        timeout = aiohttp.ClientTimeout(total=5)
        headers = {"Authorization": f"Bearer {Config.DEEPSEEK_API_KEY}"}
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(f"{Config.DEEPSEEK_BASE_URL}/models", headers=headers) as response:
                return response.status == 200
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
        logging.error("DeepSeek API health check failed: %s", e)
        return False


async def check_muse_api() -> bool:
    """Probe the Muse model list endpoint (no tokens are spent)."""
    if not Config.MUSE_API_KEY:
        logging.warning("Muse API key not configured")
        return False

    base = (Config.MUSE_BASE_URL or "").rstrip("/")
    if not base:
        logging.warning("Muse base URL not configured")
        return False

    candidates = [f"{base}/models"]
    if not base.endswith("/v1"):
        candidates.append(f"{base}/v1/models")

    try:
        timeout = aiohttp.ClientTimeout(total=5)
        headers = {"Authorization": f"Bearer {Config.MUSE_API_KEY}"}
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for url in candidates:
                try:
                    async with session.get(url, headers=headers) as response:
                        if response.status == 200:
                            return True
                except (aiohttp.ClientError, asyncio.TimeoutError):
                    continue
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
        logging.error("Muse API health check failed: %s", e)
    return False


async def check_llm_api() -> bool:
    """Check the vision provider selected by ``VISION_PROVIDER``."""
    provider = (Config.VISION_PROVIDER or "").strip().lower()
    logging.info("Checking vision provider: %s", provider or "<empty>")
    if provider == "ollama":
        return await check_ollama_api()
    if provider == "deepseek":
        return await check_deepseek_api()
    if provider == "muse":
        return await check_muse_api()
    if provider == "openai":
        return await check_openai_api()
    logging.warning("Unknown vision provider: %s", provider or "<empty>")
    return False


def check_rtsp_stream(url: str | None = None) -> bool:
    """Check if an RTSP stream is accessible (defaults to ``RTSP_URL``)."""
    url = url or Config.RTSP_URL
    if not url:
        logging.warning("RTSP URL not configured")
        return False

    try:
        capture = open_rtsp_capture(url, Config.RTSP_TIMEOUT)
        try:
            return capture.isOpened()
        finally:
            capture.release()
    except (cv2.error, OSError, ValueError) as e:
        logging.error("RTSP stream health check failed: %s", e)
        return False


def check_chromecast_device() -> bool:
    """Check if Chromecast device is reachable."""
    if (Config.NOTIFICATION_TARGET or "").strip().lower() == "local_speaker":
        logging.debug("Chromecast not required for the local_speaker target")
        return True

    if not Config.GOOGLE_DEVICE_IP:
        logging.warning("Google device IP not configured")
        return False

    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(5)
        result = sock.connect_ex((Config.GOOGLE_DEVICE_IP, 8009))  # Chromecast port
        sock.close()
        return result == 0
    except (OSError, socket.error, ValueError) as e:
        logging.error("Chromecast health check failed: %s", e)
        return False


async def run_health_checks() -> Dict[str, bool]:
    """Run all health checks concurrently without blocking the event loop."""
    logging.info("Running health checks...")

    try:
        cameras = Config.camera_sources()
    except ValueError:
        cameras = []

    blocking_checks = {
        "chromecast_device": check_chromecast_device,
    }
    if len(cameras) > 1:
        for camera in cameras:
            blocking_checks[f"rtsp_stream:{camera.name}"] = functools.partial(
                check_rtsp_stream, camera.url)
    else:
        # Keep the historical key for a single camera.
        blocking_checks["rtsp_stream"] = check_rtsp_stream

    tasks = {
        name: asyncio.to_thread(check) for name, check in blocking_checks.items()
    }
    tasks["llm_api"] = check_llm_api()

    outcomes = await asyncio.gather(*tasks.values(), return_exceptions=True)
    results: Dict[str, bool] = {}
    for name, outcome in zip(tasks, outcomes, strict=False):
        if isinstance(outcome, Exception):
            logging.error("%s health check raised: %s", name, outcome)
            results[name] = False
        else:
            results[name] = bool(outcome)

    for service, status in results.items():
        if status:
            logging.info("[OK] %s: healthy", service)
        else:
            logging.warning("[FAIL] %s: unhealthy", service)

    return results
