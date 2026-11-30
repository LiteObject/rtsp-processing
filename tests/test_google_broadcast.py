"""Unit tests for the Google Cast broadcast helpers.

These tests never contact a device: validation and the "running loop" guard
return before any network code runs.
"""

import asyncio
import time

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
