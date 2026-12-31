"""
test_llm_factory.py

Unit tests for the LLM factory in src/llm_factory.py,
covering provider selection, API key handling, and error cases.
"""

import pytest
from src.llm_factory import get_llm, LLMProvider


def test_get_llm_ollama():
    """
    Test that get_llm returns a valid LLM instance for the Ollama provider.
    """
    llm = get_llm(provider=LLMProvider.OLLAMA,
                  model="llama3.2-vision", temperature=0.1)
    assert llm is not None
    assert hasattr(llm, "invoke")


def test_get_llm_openai(monkeypatch):
    """
    Test that get_llm returns a valid LLM instance for the OpenAI provider when API key is set.
    """
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    llm = get_llm(provider=LLMProvider.OPENAI, model="gpt-4o", temperature=0.1)
    assert llm is not None
    assert hasattr(llm, "invoke")


def test_get_llm_invalid_provider():
    """
    Test that get_llm raises ValueError for an invalid provider.
    """
    with pytest.raises(ValueError):
        get_llm(provider="invalid")


def test_get_llm_muse(monkeypatch):
    """Muse uses ChatOpenAI with the /v1-normalized base URL (no network)."""
    monkeypatch.setenv("MUSE_API_KEY", "test-muse-key")
    monkeypatch.delenv("MUSE_BASE_URL", raising=False)
    llm = get_llm(provider="muse", max_tokens=200)
    assert llm.model_name == "muse-ember-1.1"
    assert llm.openai_api_base == "https://api.meta.ai/v1"
    assert llm.max_tokens == 200


def test_get_llm_muse_missing_key(monkeypatch):
    monkeypatch.delenv("MUSE_API_KEY", raising=False)
    with pytest.raises(ValueError, match="Muse API key"):
        get_llm(provider=LLMProvider.MUSE)


def test_get_llm_missing_api_key(monkeypatch):
    """
    Test that get_llm raises ValueError if the OpenAI API key is missing.
    """
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(ValueError):
        get_llm(provider=LLMProvider.OPENAI)


def test_openai_defaults_to_supported_model(monkeypatch):
    """
    Test that the OpenAI provider falls back to a vision-capable default model.
    """
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    llm = get_llm(provider="openai")
    assert llm.model_name == "gpt-4o-mini"


def test_openai_forwards_model_and_temperature(monkeypatch):
    """
    Test that explicit model and temperature values reach the client instead of
    being replaced by defaults.
    """
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    llm = get_llm(provider="openai", model="gpt-4.1-mini", temperature=0.7)
    assert llm.model_name == "gpt-4.1-mini"
    assert llm.temperature == 0.7


def test_ollama_defaults_and_host(monkeypatch):
    """
    Test that Ollama uses the vision default model and honours OLLAMA_HOST.
    """
    monkeypatch.setenv("OLLAMA_HOST", "http://ollama.local:11434/")
    llm = get_llm(provider="ollama")
    assert llm.model == "llama3.2-vision"
    assert llm.base_url == "http://ollama.local:11434"


def test_ollama_forwards_model_and_temperature():
    """
    Test that Ollama receives custom model and temperature values.
    """
    llm = get_llm(provider="ollama", model="llava", temperature=0.4)
    assert llm.model == "llava"
    assert llm.temperature == 0.4


def test_deepseek_client_uses_base_url_and_disabled_thinking(monkeypatch):
    """
    Test that DeepSeek gets its base URL, default model, token cap, and that
    thinking is disabled unless explicitly enabled.
    """
    from src.config import Config

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-deepseek")
    monkeypatch.setattr(Config, "DEEPSEEK_THINKING", "disabled")

    llm = get_llm(provider="deepseek", max_tokens=200)

    assert llm.model_name == "deepseek-flash"
    assert llm.openai_api_base == "https://api.deepseek.com"
    assert llm.max_tokens == 200
    extra_body = getattr(llm, "extra_body", None) or llm.model_kwargs.get(
        "extra_body")
    assert extra_body["thinking"] == {"type": "disabled"}


def test_deepseek_requires_its_own_key(monkeypatch):
    """
    Test that a missing DeepSeek key raises instead of borrowing another key.
    """
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(ValueError, match="DeepSeek API key"):
        get_llm(provider="deepseek")


def test_muse_client_uses_base_url_and_default_model(monkeypatch):
    """Muse uses ChatOpenAI with the configured base URL/model (no network)."""
    from src.config import Config

    monkeypatch.setenv("MUSE_API_KEY", "test-muse-key")
    monkeypatch.setattr(Config, "MUSE_MODEL", "muse-ember-1.1")
    monkeypatch.setattr(Config, "MUSE_BASE_URL", "https://api.meta.ai")

    llm = get_llm(provider="muse", max_tokens=200)

    assert llm.model_name == "muse-ember-1.1"
    # Bare api.meta.ai host is normalized to the /v1 OpenAI-compatible base.
    assert llm.openai_api_base == "https://api.meta.ai/v1"
    assert llm.max_tokens == 200


def test_muse_requires_its_own_key(monkeypatch):
    monkeypatch.delenv("MUSE_API_KEY", raising=False)
    with pytest.raises(ValueError, match="Muse API key"):
        get_llm(provider="muse")


def test_muse_provider_enum_resolves():
    from src.llm_factory import normalize_provider, resolve_model

    assert normalize_provider(LLMProvider.MUSE) == "muse"
    assert resolve_model("muse", "muse-ember-1.1") == "muse-ember-1.1"


def test_vision_allowlist_rejects_text_only_models():
    """
    Test that the model-level capability check rejects non-vision models.
    """
    from src.llm_factory import is_vision_capable

    assert is_vision_capable("openai", "gpt-4o-mini")
    assert is_vision_capable("deepseek", "deepseek-flash")
    assert is_vision_capable("muse", "muse-ember-1.1")
    assert is_vision_capable("muse", "muse-ember-2.0")
    assert not is_vision_capable("deepseek", "deepseek-v4-pro")
    assert not is_vision_capable("ollama", "llama3")
    assert not is_vision_capable("unknown", "gpt-4o")
