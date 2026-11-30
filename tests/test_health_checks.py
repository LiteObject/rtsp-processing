"""Unit tests for health-check scheduling."""

import threading

import pytest

from src import health_checks


@pytest.mark.anyio
async def test_blocking_probes_run_off_the_event_loop(monkeypatch):
    threads = {}

    def fake_rtsp():
        threads["rtsp"] = threading.current_thread()
        return True

    def fake_cast():
        threads["cast"] = threading.current_thread()
        return True

    async def fake_llm():
        threads["llm"] = threading.current_thread()
        return True

    monkeypatch.setattr(health_checks, "check_rtsp_stream", fake_rtsp)
    monkeypatch.setattr(health_checks, "check_chromecast_device", fake_cast)
    monkeypatch.setattr(health_checks, "check_llm_api", fake_llm)

    results = await health_checks.run_health_checks()

    assert results == {
        "rtsp_stream": True,
        "chromecast_device": True,
        "llm_api": True,
    }
    assert threads["rtsp"] is not threading.main_thread()
    assert threads["cast"] is not threading.main_thread()
    assert threads["llm"] is threading.main_thread()


@pytest.mark.anyio
async def test_probe_exceptions_become_false_results(monkeypatch):
    def explode():
        raise RuntimeError("socket closed")

    async def healthy():
        return True

    monkeypatch.setattr(health_checks, "check_rtsp_stream", explode)
    monkeypatch.setattr(health_checks, "check_chromecast_device", explode)
    monkeypatch.setattr(health_checks, "check_llm_api", healthy)

    results = await health_checks.run_health_checks()

    assert results["rtsp_stream"] is False
    assert results["chromecast_device"] is False
    assert results["llm_api"] is True
