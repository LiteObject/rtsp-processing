"""Unit tests for the provider-agnostic analysis pipeline."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from src import image_analysis
from src.config import Config
from src.image_analysis import AnalysisStatus, analyze_image_async


class FakeLLM:
    """Minimal stand-in for a LangChain chat model."""

    def __init__(self, content=None, error=None, delay=0.0):
        self.content = content
        self.error = error
        self.delay = delay
        self.calls = 0

    async def ainvoke(self, messages):
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return SimpleNamespace(content=self.content)


@pytest.fixture
def image_file(tmp_path):
    path = tmp_path / "capture.jpg"
    path.write_bytes(b"\xff\xd8\xff")
    return str(path)


def _use_llm(monkeypatch, fake):
    monkeypatch.setattr(image_analysis, "get_llm", lambda *a, **k: fake)
    return fake


@pytest.mark.anyio
async def test_person_response_is_normalized(configured, image_file, monkeypatch):
    _use_llm(monkeypatch, FakeLLM(
        content=json.dumps({"person_present": True,
                            "description": "A person stands by the door."})))

    result = await analyze_image_async(image_file)

    assert result["status"] == AnalysisStatus.PERSON.value
    assert result["person_present"] is True
    assert result["description"] == "A person stands by the door."


@pytest.mark.anyio
async def test_fenced_json_and_string_flags(configured, image_file, monkeypatch):
    _use_llm(monkeypatch, FakeLLM(
        content='```json\n{"person_present": "no", "description": "Empty room"}\n```'))

    result = await analyze_image_async(image_file)

    assert result["status"] == AnalysisStatus.NO_PERSON.value
    assert result["person_present"] is False


@pytest.mark.anyio
async def test_unknown_person_present_is_an_error(configured, image_file, monkeypatch):
    _use_llm(monkeypatch, FakeLLM(
        content=json.dumps({"person_present": None, "description": "Not sure"})))

    result = await analyze_image_async(image_file)

    assert result["status"] == AnalysisStatus.ERROR.value
    assert result["person_present"] is None
    assert result["description"] == "Not sure"


@pytest.mark.anyio
async def test_provider_failure_returns_error_status(configured, image_file, monkeypatch):
    fake = _use_llm(monkeypatch, FakeLLM(
        error=RuntimeError("connection refused")))

    result = await analyze_image_async(image_file)

    assert result["status"] == AnalysisStatus.ERROR.value
    assert "connection refused" in result["description"]
    assert fake.calls == 1


@pytest.mark.anyio
async def test_timeout_returns_error_status(configured, image_file, monkeypatch):
    monkeypatch.setattr(Config, "LLM_TIMEOUT", 1)
    _use_llm(monkeypatch, FakeLLM(content="{}", delay=5))

    result = await analyze_image_async(image_file)

    assert result["status"] == AnalysisStatus.ERROR.value
    assert "timed out" in result["description"]


@pytest.mark.anyio
async def test_malformed_response_returns_error_status(configured, image_file, monkeypatch):
    _use_llm(monkeypatch, FakeLLM(content="I think there might be a person."))

    result = await analyze_image_async(image_file)

    assert result["status"] == AnalysisStatus.ERROR.value
    assert "invalid JSON" in result["description"]


@pytest.mark.anyio
async def test_unsupported_provider_returns_error_status(configured, image_file):
    result = await analyze_image_async(image_file, provider="deepseek")

    assert result["status"] == AnalysisStatus.ERROR.value
    assert "Unsupported LLM provider" in result["description"]


@pytest.mark.anyio
async def test_missing_image_raises(configured):
    with pytest.raises(FileNotFoundError):
        await analyze_image_async("does_not_exist.jpg")
