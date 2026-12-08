"""Unit tests for the async, dedup-aware notification dispatcher."""

import asyncio
import platform
import sys
import time
import types

import pytest

from src import google_broadcast, runtime_settings
from src.config import Config
from src.notification_dispatcher import (
    GoogleHubProvider,
    LocalSpeakerProvider,
    NotificationDispatcher,
    NotificationTarget,
    target_from_config,
)


class FakeProvider:
    """Provider double that records calls and can delay or fail."""

    def __init__(self, result: bool = True, delay: float = 0.0, error=None):
        self.result = result
        self.delay = delay
        self.error = error
        self.calls = []

    async def send_notification_async(self, message: str,
                                      volume=None) -> bool:
        self.calls.append(message)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return self.result


def make_dispatcher(local=None, hub=None, **kwargs):
    """Build a dispatcher with fake providers and a local-speaker default."""
    providers = {NotificationTarget.LOCAL_SPEAKER: local or FakeProvider()}
    if hub is not None:
        providers[NotificationTarget.GOOGLE_HUB] = hub
    return NotificationDispatcher(
        providers=providers,
        default_target=NotificationTarget.LOCAL_SPEAKER,
        **kwargs,
    )


def test_target_from_config_accepts_known_values():
    assert target_from_config("google_hub") is NotificationTarget.GOOGLE_HUB
    assert target_from_config(" BOTH ") is NotificationTarget.BOTH


def test_target_from_config_falls_back_for_unknown_values():
    assert target_from_config("fax") is NotificationTarget.BOTH
    assert target_from_config("") is NotificationTarget.BOTH


@pytest.mark.anyio
async def test_notify_uses_the_default_target():
    provider = FakeProvider()
    dispatcher = make_dispatcher(local=provider)

    assert await dispatcher.notify("hello") is True
    assert provider.calls == ["hello"]


@pytest.mark.anyio
async def test_repeated_message_is_suppressed_per_target():
    provider = FakeProvider()
    dispatcher = make_dispatcher(local=provider, dedup_window=60)

    assert await dispatcher.notify("Same message") is True
    assert await dispatcher.notify("same   MESSAGE") is True

    assert provider.calls == ["Same message"]

    # A different target is a different dedup key.
    assert await dispatcher.notify(
        "Same message", NotificationTarget.BOTH) is True
    assert provider.calls == ["Same message", "Same message"]


@pytest.mark.anyio
async def test_duplicate_is_resent_after_the_window():
    provider = FakeProvider()
    dispatcher = make_dispatcher(local=provider, dedup_window=0.05)

    await dispatcher.notify("repeat")
    await asyncio.sleep(0.1)
    await dispatcher.notify("repeat")

    assert provider.calls == ["repeat", "repeat"]


@pytest.mark.anyio
async def test_both_targets_run_concurrently():
    local = FakeProvider(delay=0.2)
    hub = FakeProvider(delay=0.2)
    dispatcher = make_dispatcher(local=local, hub=hub)

    started = time.monotonic()
    assert await dispatcher.notify(
        "hello", NotificationTarget.BOTH) is True
    elapsed = time.monotonic() - started

    assert elapsed < 0.35, f"targets ran sequentially ({elapsed:.2f}s)"
    assert local.calls == ["hello"]
    assert hub.calls == ["hello"]


@pytest.mark.anyio
async def test_provider_failure_is_reported_not_raised():
    dispatcher = make_dispatcher(
        local=FakeProvider(error=RuntimeError("boom")))

    assert await dispatcher.notify("hello") is False


@pytest.mark.anyio
async def test_one_target_failing_does_not_skip_the_other():
    hub = FakeProvider()
    dispatcher = make_dispatcher(
        local=FakeProvider(result=False), hub=hub)

    assert await dispatcher.notify("hello", NotificationTarget.BOTH) is False
    assert hub.calls == ["hello"]


@pytest.mark.anyio
async def test_notify_accepts_a_target_name():
    provider = FakeProvider()
    dispatcher = make_dispatcher(local=provider)

    assert await dispatcher.notify("hello", "local_speaker") is True
    assert provider.calls == ["hello"]


@pytest.mark.anyio
async def test_empty_message_is_rejected():
    provider = FakeProvider()
    dispatcher = make_dispatcher(local=provider)

    assert await dispatcher.notify("   ") is False
    assert provider.calls == []


@pytest.mark.anyio
async def test_unconfigured_target_is_rejected():
    dispatcher = make_dispatcher(local=FakeProvider())

    assert await dispatcher.notify(
        "hello", NotificationTarget.GOOGLE_HUB) is False


def test_dispatch_blocks_for_sync_callers():
    provider = FakeProvider()
    dispatcher = make_dispatcher(local=provider)

    assert dispatcher.dispatch("hello") is True
    assert provider.calls == ["hello"]


@pytest.mark.anyio
async def test_dispatch_refuses_to_block_a_running_loop():
    dispatcher = make_dispatcher(local=FakeProvider())

    assert dispatcher.dispatch("hello") is False


class FakeTTS:
    """TTS double that returns a pre-created audio file."""

    def __init__(self, audio_file):
        self.audio_file = str(audio_file)

    def generate(self, *args, **kwargs):
        return self.audio_file


def test_windows_wav_playback_uses_winsound(monkeypatch, tmp_path):
    """WAV playback must not launch a media player window via os.startfile."""
    audio_file = tmp_path / "alert.wav"
    audio_file.write_bytes(b"RIFF")

    calls = {}
    fake_winsound = types.SimpleNamespace(
        SND_FILENAME=1,
        PlaySound=lambda path, flags: calls.update(path=path, flags=flags),
    )
    monkeypatch.setitem(sys.modules, "winsound", fake_winsound)
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(
        "src.notification_dispatcher.os.startfile",
        lambda path: pytest.fail("os.startfile opened a media player"),
        raising=False,
    )

    provider = LocalSpeakerProvider(tts_service=FakeTTS(audio_file))

    assert provider._play_audio_file(str(audio_file)) is True
    assert calls == {"path": str(audio_file), "flags": 1}


def test_windows_playback_failure_is_reported(monkeypatch, tmp_path):
    """winsound errors are logged and reported as a failed notification."""
    audio_file = tmp_path / "alert.wav"
    audio_file.write_bytes(b"RIFF")

    def boom(path, flags):
        raise RuntimeError("no audio device")

    monkeypatch.setitem(
        sys.modules, "winsound",
        types.SimpleNamespace(SND_FILENAME=1, PlaySound=boom))
    monkeypatch.setattr(platform, "system", lambda: "Windows")

    provider = LocalSpeakerProvider(tts_service=FakeTTS(audio_file))

    assert provider._play_audio_file(str(audio_file)) is False


@pytest.mark.anyio
async def test_google_hub_uses_the_runtime_volume_override(monkeypatch, tmp_path):
    """The dashboard volume applies to the next announcement, not at startup."""
    monkeypatch.setattr(Config, "RUNTIME_SETTINGS_PATH",
                        str(tmp_path / "runtime_settings.json"))
    runtime_settings.set_chromecast_volume(0.3)

    captured = {}

    async def fake_broadcast(message, ip, volume=1.0, **kwargs):
        captured.update(message=message, ip=ip, volume=volume)
        return True

    monkeypatch.setattr(
        google_broadcast, "send_message_to_google_hub_async", fake_broadcast)
    provider = GoogleHubProvider("192.0.2.10", "Test hub", volume=1.0,
                                 speech_rate=2.0)

    assert await provider.send_notification_async("hello") is True
    assert captured == {"message": "hello", "ip": "192.0.2.10", "volume": 0.3}
