"""
llm_factory.py

Provider registry for vision-capable chat models.

Each provider declares its API-key environment variable, default model, base
URL, and the model names that may be used for image analysis. A provider-level
flag is not enough: ``ollama`` can point at a text-only model and DeepSeek's
pro models do not accept images.
"""

import fnmatch
import os
from dataclasses import dataclass
from enum import Enum
from typing import Any, Optional

from dotenv import load_dotenv
from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

from .config import Config

load_dotenv()


class LLMProvider(Enum):
    """
    Enum for supported LLM providers.
    """
    OLLAMA = "ollama"
    OPENAI = "openai"
    DEEPSEEK = "deepseek"
    MUSE = "muse"


@dataclass(frozen=True)
class ProviderSpec:
    """Static capability data for one provider."""

    name: str
    key_env: Optional[str]
    default_model: str
    vision_models: tuple[str, ...]
    base_url: Optional[str] = None


PROVIDERS: dict[str, ProviderSpec] = {
    "openai": ProviderSpec(
        name="openai",
        key_env="OPENAI_API_KEY",
        default_model="gpt-4o-mini",
        vision_models=("gpt-4o*", "gpt-4.1*", "gpt-5*", "o1*", "o3*", "o4*"),
    ),
    "deepseek": ProviderSpec(
        name="deepseek",
        key_env="DEEPSEEK_API_KEY",
        default_model="deepseek-flash",
        vision_models=("deepseek-flash*", "deepseek-v4-flash*", "deepseek-vl*"),
        base_url="https://api.deepseek.com",
    ),
    "muse": ProviderSpec(
        name="muse",
        key_env="MUSE_API_KEY",
        default_model="muse-ember-1.1",
        vision_models=("muse-ember*", "muse*"),
        base_url="https://api.meta.ai",
    ),
    "ollama": ProviderSpec(
        name="ollama",
        key_env=None,
        default_model="llama3.2-vision",
        vision_models=(
            "llama3.2-vision*",
            "llava*",
            "minicpm-v*",
            "qwen2.5-vl*",
            "qwen3-vl*",
            "gemma3*",
        ),
    ),
}


def normalize_provider(provider: Any) -> str:
    """Return a lower-case provider name; raise for unsupported values."""
    if isinstance(provider, LLMProvider):
        provider = provider.value
    name = str(provider or "").strip().lower()
    if name not in PROVIDERS:
        raise ValueError(
            f"Unsupported provider {name!r}. Use one of: {', '.join(sorted(PROVIDERS))}.")
    return name


def resolve_model(provider: str, model: Optional[str] = None) -> str:
    """Return the model to use for a provider, applying configured defaults."""
    provider = normalize_provider(provider)
    spec = PROVIDERS[provider]
    if model:
        return model
    if provider == "deepseek":
        return Config.DEEPSEEK_MODEL or spec.default_model
    if provider == "muse":
        return Config.MUSE_MODEL or spec.default_model
    if provider == "ollama":
        return Config.OLLAMA_MODEL or spec.default_model
    return Config.OPENAI_MODEL or spec.default_model


def is_vision_capable(provider: str, model: Optional[str] = None) -> bool:
    """True when ``(provider, model)`` is in the vision allowlist."""
    try:
        provider = normalize_provider(provider)
    except ValueError:
        return False
    resolved = resolve_model(provider, model)
    return any(
        fnmatch.fnmatchcase(resolved, pattern)
        for pattern in PROVIDERS[provider].vision_models
    )


def _resolve_key(spec: ProviderSpec, explicit: Optional[str]) -> Optional[str]:
    if explicit:
        return explicit
    if spec.key_env:
        return os.getenv(spec.key_env)
    return None


def _chat_openai(**kwargs: Any) -> ChatOpenAI:
    """Create a ChatOpenAI client (kwargs are validated by the library)."""
    return ChatOpenAI(**kwargs)


def get_llm(provider: str = "ollama", openai_api_key: str | None = None, **kwargs) -> ChatOllama | ChatOpenAI:
    """
    Factory method to return a LangChain LLM object for image processing.

    Args:
        provider (str or LLMProvider): 'openai', 'deepseek', 'muse', or 'ollama'.
        openai_api_key (str): OpenAI key override; otherwise read from env.
        kwargs: ``model``, ``temperature``, ``max_tokens``, ``deepseek_api_key``,
            ``muse_api_key``, ``api_key``, ``base_url``.

    Returns:
        LangChain LLM object (ChatOllama or ChatOpenAI)

    Raises:
        ValueError: If an unsupported provider is specified or a key is missing.
    """
    provider = normalize_provider(provider)
    spec = PROVIDERS[provider]
    model = resolve_model(provider, kwargs.get("model"))
    temperature = kwargs.get("temperature", 0.1)
    max_tokens = kwargs.get("max_tokens")

    if provider == "ollama":
        return ChatOllama(
            model=model,
            temperature=temperature,
            base_url=(os.getenv("OLLAMA_HOST") or Config.OLLAMA_HOST).rstrip("/"),
        )

    if provider == "deepseek":
        api_key = _resolve_key(
            spec, kwargs.get("deepseek_api_key") or kwargs.get("api_key"))
        if not api_key:
            raise ValueError(
                "DeepSeek API key must be provided for the deepseek provider.")
        extra_body: dict[str, Any] = {"thinking": {"type": "disabled"}}
        if Config.DEEPSEEK_THINKING == "enabled":
            extra_body = {
                "thinking": {"type": "enabled"},
                "reasoning_effort": Config.DEEPSEEK_REASONING_EFFORT,
            }
        if max_tokens:
            return _chat_openai(
                model=model,
                api_key=SecretStr(api_key),
                base_url=kwargs.get("base_url") or Config.DEEPSEEK_BASE_URL,
                max_tokens=max_tokens,
                extra_body=extra_body,
            )
        return _chat_openai(
            model=model,
            api_key=SecretStr(api_key),
            base_url=kwargs.get("base_url") or Config.DEEPSEEK_BASE_URL,
            temperature=temperature if Config.DEEPSEEK_THINKING != "enabled" else None,
            extra_body=extra_body,
        )

    if provider == "muse":
        api_key = _resolve_key(
            spec, kwargs.get("muse_api_key") or kwargs.get("api_key"))
        if not api_key:
            raise ValueError(
                "Muse API key must be provided for the muse provider.")
        # Meta serves OpenAI-compatible routes only under /v1 (probed: unversioned
        # paths 404, /v1/* returns an auth error), so normalize a bare host.
        muse_base = (kwargs.get("base_url") or Config.MUSE_BASE_URL).rstrip("/")
        if not muse_base.endswith("/v1"):
            muse_base = f"{muse_base}/v1"
        if max_tokens:
            return _chat_openai(
                model=model,
                api_key=SecretStr(api_key),
                base_url=muse_base,
                temperature=temperature,
                max_tokens=max_tokens,
            )
        return _chat_openai(
            model=model,
            api_key=SecretStr(api_key),
            base_url=muse_base,
            temperature=temperature,
        )

    api_key = _resolve_key(spec, openai_api_key)
    if not api_key:
        raise ValueError(
            "OpenAI API key must be provided for OpenAI provider.")
    if max_tokens:
        return _chat_openai(
            model=model,
            api_key=SecretStr(api_key),
            temperature=temperature,
            max_tokens=max_tokens,
        )
    return _chat_openai(
        model=model,
        api_key=SecretStr(api_key),
        temperature=temperature,
    )
