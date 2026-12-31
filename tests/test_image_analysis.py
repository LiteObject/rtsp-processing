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

    def __init__(self, content=None, error=None, delay=0.0,
                 finish_reason=None, additional_kwargs=None):
        self.content = content
        self.error = error
        self.delay = delay
        self.finish_reason = finish_reason
        self.additional_kwargs = additional_kwargs or {}
        self.calls = 0
        self.messages = None

    async def ainvoke(self, messages):
        self.calls += 1
        self.messages = messages
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return SimpleNamespace(
            content=self.content,
            response_metadata={"finish_reason": self.finish_reason}
            if self.finish_reason else {},
            additional_kwargs=self.additional_kwargs,
            usage_metadata={"input_tokens": 10, "output_tokens": 20},
        )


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
    result = await analyze_image_async(image_file, provider="magic")

    assert result["status"] == AnalysisStatus.ERROR.value
    assert "Unsupported provider" in result["description"]


@pytest.mark.anyio
async def test_non_vision_model_is_rejected(configured, image_file, monkeypatch):
    monkeypatch.setattr(Config, "VISION_PROVIDER", "deepseek")
    monkeypatch.setattr(Config, "DEEPSEEK_MODEL", "deepseek-v4-pro")
    monkeypatch.setattr(Config, "VISION_FALLBACK_PROVIDER", "none")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")

    result = await analyze_image_async(image_file)

    assert result["status"] == AnalysisStatus.ERROR.value
    assert "vision allowlist" in result["description"]


@pytest.mark.anyio
async def test_fallback_provider_runs_after_primary_failure(configured, image_file, monkeypatch):
    image_analysis._BREAKERS.clear()
    primary = FakeLLM(error=RuntimeError("429 rate limited"))
    backup = FakeLLM(content=json.dumps({
        "person_present": True,
        "announcement": "A person is at the door.",
        "description": "A person stands at the door.",
        "confidence": 0.9,
    }))

    def fake_get_llm(provider, **kwargs):
        return primary if provider == "openai" else backup

    monkeypatch.setattr(image_analysis, "get_llm", fake_get_llm)
    monkeypatch.setattr(Config, "MAX_RETRIES", 1)

    result = await analyze_image_async(
        image_file, provider="openai", fallback_provider="ollama")

    assert result["status"] == AnalysisStatus.PERSON.value
    assert result["provider"] == "ollama"
    assert result["fallback_from"] == "openai"
    assert result["announcement"] == "A person is at the door."
    assert primary.calls == 1


@pytest.mark.anyio
async def test_circuit_breaker_skips_a_failing_provider(configured, image_file, monkeypatch):
    image_analysis._BREAKERS.clear()
    calls = []
    failing = FakeLLM(error=RuntimeError("provider down"))

    def fake_get_llm(provider, **kwargs):
        calls.append(provider)
        return failing

    monkeypatch.setattr(image_analysis, "get_llm", fake_get_llm)
    monkeypatch.setattr(Config, "MAX_RETRIES", 1)
    monkeypatch.setattr(Config, "VISION_FALLBACK_PROVIDER", "none")

    for _ in range(4):
        result = await analyze_image_async(image_file)
        assert result["status"] == AnalysisStatus.ERROR.value

    assert calls == ["openai", "openai", "openai"]
    assert image_analysis._BREAKERS["openai"].allow() is False


@pytest.mark.anyio
async def test_detail_and_token_cap_are_forwarded(configured, image_file, monkeypatch):
    captured = {}
    fake = FakeLLM(content=json.dumps({
        "person_present": True,
        "announcement": "A person.",
        "description": "A person is visible.",
    }))

    def fake_get_llm(provider, **kwargs):
        captured["provider"] = provider
        captured.update(kwargs)
        return fake

    monkeypatch.setattr(image_analysis, "get_llm", fake_get_llm)

    result = await analyze_image_async(
        image_file, provider="openai", detail="high", max_tokens=42)

    assert result["status"] == AnalysisStatus.PERSON.value
    assert captured["provider"] == "openai"
    assert captured["max_tokens"] == 42
    image_url = fake.messages[0].content[1]["image_url"]
    assert image_url["detail"] == "high"


@pytest.mark.anyio
async def test_long_announcement_is_truncated_for_tts(configured, image_file, monkeypatch):
    monkeypatch.setattr(Config, "DESCRIPTION_MAX_CHARS", 20)
    _use_llm(monkeypatch, FakeLLM(content=json.dumps({
        "person_present": True,
        "announcement": "A person in a very dark jacket walks toward the door",
        "description": "A person walks toward the door.",
    })))

    result = await analyze_image_async(image_file)

    assert result["status"] == AnalysisStatus.PERSON.value
    assert len(result["announcement"]) <= 20
    assert "..." not in result["announcement"]


def test_content_text_handles_structured_and_reasoning_parts():
    structured = SimpleNamespace(content=[
        {"type": "reasoning", "text": "hidden chain"},
        {"type": "text", "content": '{"person_present": false}'},
        {"type": "text", "text": "tail"},
    ])
    assert image_analysis._content_text(structured) == (
        '{"person_present": false}\ntail')


def test_effective_max_tokens_muse_floor_and_escalation(configured):
    monkeypatch_floor = Config.MUSE_MIN_MAX_TOKENS
    assert monkeypatch_floor >= 256
    assert image_analysis._effective_max_tokens("muse", 200, 0) == (
        monkeypatch_floor)
    assert image_analysis._effective_max_tokens("muse", 200, 1) == (
        monkeypatch_floor * 2)
    assert image_analysis._effective_max_tokens("openai", 200, 0) == 200
    assert image_analysis._effective_max_tokens("openai", 200, 1) == 400


@pytest.mark.anyio
async def test_muse_empty_then_success_escalates_tokens(
        configured, image_file, monkeypatch):
    budgets: list[int] = []
    good = FakeLLM(content=json.dumps({
        "person_present": False,
        "announcement": "No person is visible.",
        "description": "An empty street.",
    }))
    empty = FakeLLM(content="", finish_reason="length")
    sequence = [empty, good]

    def fake_get_llm(provider, **kwargs):
        budgets.append(int(kwargs.get("max_tokens") or 0))
        return sequence.pop(0) if len(sequence) > 1 else good

    monkeypatch.setattr(image_analysis, "get_llm", fake_get_llm)
    monkeypatch.setattr(Config, "MAX_RETRIES", 3)

    result = await analyze_image_async(
        image_file, provider="muse", max_tokens=200, fallback_provider="none")

    assert result["status"] == AnalysisStatus.NO_PERSON.value
    assert budgets[0] == Config.MUSE_MIN_MAX_TOKENS
    assert budgets[1] == Config.MUSE_MIN_MAX_TOKENS * 2


@pytest.mark.anyio
async def test_length_diagnostics_name_finish_reason(
        configured, image_file, monkeypatch, caplog):
    _use_llm(monkeypatch, FakeLLM(content="", finish_reason="length"))
    monkeypatch.setattr(Config, "MAX_RETRIES", 1)

    result = await analyze_image_async(
        image_file, provider="muse", max_tokens=200, fallback_provider="none")

    assert result["status"] == AnalysisStatus.ERROR.value
    assert "finish_reason=length" in result["description"]
    assert "empty response" not in caplog.text or "length" in caplog.text


@pytest.mark.anyio
async def test_reasoning_content_json_is_last_resort_only(
        configured, image_file, monkeypatch):
    image_analysis._BREAKERS.clear()
    monkeypatch.setattr(Config, "MAX_RETRIES", 1)
    payload = json.dumps({
        "person_present": True,
        "announcement": "A person is visible.",
        "description": "A person stands by the door.",
    })
    _use_llm(monkeypatch, FakeLLM(
        content="", additional_kwargs={"reasoning_content": payload}))
    monkeypatch.setattr(Config, "MAX_RETRIES", 1)

    result = await analyze_image_async(
        image_file, provider="muse", fallback_provider="none")

    assert result["status"] == AnalysisStatus.PERSON.value


@pytest.mark.anyio
async def test_missing_image_raises(configured):
    with pytest.raises(FileNotFoundError):
        await analyze_image_async("does_not_exist.jpg")
