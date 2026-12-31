"""Unit tests for health-check scheduling."""

import threading

import pytest

from src import health_checks
from src.config import Config


@pytest.mark.anyio
async def test_blocking_probes_run_off_the_event_loop(monkeypatch, configured):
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
async def test_probe_exceptions_become_false_results(monkeypatch, configured):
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


@pytest.mark.anyio
async def test_muse_dispatch_uses_muse_probe(monkeypatch, configured):
    called = []

    async def fake_muse():
        called.append("muse")
        return True

    monkeypatch.setattr(Config, "VISION_PROVIDER", "muse")
    monkeypatch.setattr(health_checks, "check_muse_api", fake_muse)
    assert await health_checks.check_llm_api() is True
    assert called == ["muse"]


@pytest.mark.anyio
async def test_muse_probe_without_key_is_false(monkeypatch, configured):
    monkeypatch.setattr(Config, "MUSE_API_KEY", None)
    assert await health_checks.check_muse_api() is False


@pytest.mark.anyio
async def test_each_camera_gets_its_own_stream_probe(monkeypatch, configured):
    probed = []

    def fake_rtsp(url=None):
        probed.append(url)
        return True

    def healthy_cast():
        return True

    async def healthy():
        return True

    monkeypatch.setattr(
        Config, "CAMERAS",
        '[{"name":"front","url":"rtsp://front/stream"},'
        '{"name":"back","url":"rtsp://back/stream"}]')
    monkeypatch.setattr(health_checks, "check_rtsp_stream", fake_rtsp)
    monkeypatch.setattr(health_checks, "check_chromecast_device", healthy_cast)
    monkeypatch.setattr(health_checks, "check_llm_api", healthy)

    results = await health_checks.run_health_checks()

    assert results["rtsp_stream:front"] is True
    assert results["rtsp_stream:back"] is True
    assert "rtsp_stream" not in results
    assert set(probed) == {"rtsp://front/stream", "rtsp://back/stream"}
