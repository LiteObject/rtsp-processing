"""Unit tests for the Google Cast broadcast helpers.

These tests never contact a device: validation and the "running loop" guard
return before any network code runs.
"""

import asyncio
import time
import uuid

import pytest

from src.google_broadcast import (
    _wait_for_playback,
    send_message_to_google_hub,
    send_message_to_google_hub_async,
)


@pytest.mark.anyio
async def test_async_broadcast_rejects_an_empty_message():
    assert await send_message_to_google_hub_async("   ", "192.0.2.10") is False


@pytest.mark.anyio
async def test_async_broadcast_rejects_a_missing_ip():
    assert await send_message_to_google_hub_async("hello", "") is False


@pytest.mark.anyio
async def test_async_broadcast_rejects_an_invalid_volume():
    assert await send_message_to_google_hub_async(
        "hello", "192.0.2.10", volume=2.0) is False


def test_sync_wrapper_refuses_to_block_a_running_loop():
    async def scenario():
        return send_message_to_google_hub("hello", "192.0.2.10")

    assert asyncio.run(scenario()) is False


@pytest.mark.anyio
async def test_wait_for_playback_returns_when_playback_ends():
    class Status:
        player_state = "PLAYING"

    class Controller:
        status = Status()

    async def finish():
        await asyncio.sleep(0.1)
        Status.player_state = "IDLE"

    asyncio.create_task(finish())

    started = time.monotonic()
    await _wait_for_playback(Controller(), timeout=2)
    elapsed = time.monotonic() - started

    assert elapsed < 1.0


@pytest.mark.anyio
async def test_wait_for_playback_respects_the_timeout():
    class Status:
        player_state = "PLAYING"

    class Controller:
        status = Status()

    started = time.monotonic()
    await _wait_for_playback(Controller(), timeout=0.2)
    elapsed = time.monotonic() - started

    assert 0.1 <= elapsed < 1.0


def test_local_audio_server_serves_files(tmp_path):
    import urllib.request

    from src.google_broadcast import LocalAudioServer

    (tmp_path / "clip.wav").write_bytes(b"RIFFfake")
    with LocalAudioServer(str(tmp_path), host="127.0.0.1") as base_url:
        with urllib.request.urlopen(f"{base_url}/clip.wav", timeout=5) as response:
            assert response.read() == b"RIFFfake"


def test_detect_lan_ip_returns_an_address():
    from src.google_broadcast import detect_lan_ip

    assert isinstance(detect_lan_ip(), str)
    assert detect_lan_ip()


@pytest.mark.anyio
async def test_unknown_audio_source_is_rejected():
    assert await send_message_to_google_hub_async(
        "hello", "192.0.2.10", audio_source="carrier-pigeon") is False


class FakeCastAudioController:
    """Minimal media controller; playback waits are patched out."""

    def __init__(self):
        self.played = []
        self.status = type("Status", (), {"player_state": "IDLE"})()

    def play_media(self, url, content_type):
        self.played.append((url, content_type))


class FakeCastDevice:
    """Stand-in pychromecast.Chromecast used by the reuse tests."""

    def __init__(self):
        self.media_controller = FakeCastAudioController()
        self.volume = None
        self.quit_calls = 0
        self.socket_client = type("Client", (), {"is_connected": True})()

    def wait(self, timeout):
        pass

    def set_volume(self, volume):
        self.volume = volume

    def quit_app(self):
        self.quit_calls += 1


class FakeAsyncZeroconf:
    def __init__(self, *args, **kwargs):
        self.zeroconf = object()

    async def async_close(self):
        pass


def test_device_uuid_is_stable_and_prefers_discovery(monkeypatch):
    from src import google_broadcast as gb

    monkeypatch.setattr(gb, "_DEVICE_UUIDS", {})
    assert gb.device_uuid("192.168.1.20") == gb.device_uuid("192.168.1.20")

    real = uuid.uuid4()
    gb.remember_device("192.168.1.20", real)
    assert gb.device_uuid("192.168.1.20") == real


@pytest.mark.anyio
async def test_open_connection_retries_with_jitter(monkeypatch):
    from src import google_broadcast as gb

    calls = {"count": 0}
    sleeps = []

    def flaky(*args, **kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            raise ConnectionError("refused")
        return "cast"

    async def fake_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(gb.pychromecast, "Chromecast", flaky)
    monkeypatch.setattr(gb.asyncio, "sleep", fake_sleep)

    assert await gb._open_connection(
        object(), object(), retries=1, backoff=0.1) == "cast"
    assert calls["count"] == 2
    assert 0.1 <= sleeps[0] <= 0.2


@pytest.mark.anyio
async def test_open_connection_raises_after_the_last_retry(monkeypatch):
    from src import google_broadcast as gb

    def broken(*args, **kwargs):
        raise ConnectionError("still refused")

    async def fake_sleep(delay):
        pass

    monkeypatch.setattr(gb.pychromecast, "Chromecast", broken)
    monkeypatch.setattr(gb.asyncio, "sleep", fake_sleep)

    with pytest.raises(ConnectionError):
        await gb._open_connection(object(), object(), retries=1, backoff=0.01)


@pytest.mark.anyio
async def test_keep_connection_reuses_the_cast_and_closes_once(monkeypatch):
    from src import google_broadcast as gb
    from src.config import Config

    cast = FakeCastDevice()
    opens = {"count": 0}

    def connect(*args, **kwargs):
        opens["count"] += 1
        return cast

    async def fake_wait(controller, timeout):
        pass

    monkeypatch.setattr(gb, "_CONNECTIONS", {})
    monkeypatch.setattr(gb, "AsyncZeroconf", FakeAsyncZeroconf)
    monkeypatch.setattr(gb.pychromecast, "Chromecast", connect)
    monkeypatch.setattr(gb, "_wait_for_playback", fake_wait)
    monkeypatch.setattr(Config, "CAST_KEEP_CONNECTION", True)
    monkeypatch.setattr(Config, "CAST_CONNECTION_TTL", 60)

    assert await send_message_to_google_hub_async(
        "hello", "10.0.0.5", audio_source="google_tts", timeout=5) is True
    assert await send_message_to_google_hub_async(
        "again", "10.0.0.5", audio_source="google_tts", timeout=5) is True

    assert opens["count"] == 1
    assert cast.quit_calls == 0
    assert cast.volume == 1.0
    assert [url for url, _ in cast.media_controller.played][0].startswith(
        "https://translate.google.com/translate_tts")

    await gb.aclose_cast_connections()
    assert cast.quit_calls == 1
    assert not gb._CONNECTIONS
