"""
llm_factory.py

This module provides a factory function to instantiate language model (LLM) objects 
for image processing tasks. Supported providers include Ollama (local) and OpenAI (API).
"""

import os
from enum import Enum

from dotenv import load_dotenv
from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI

load_dotenv()


class LLMProvider(Enum):
    """
    Enum for supported LLM providers.
    """
    OLLAMA = "ollama"
    OPENAI = "openai"
    MUSE = "muse"


def get_llm(provider: str = "ollama", openai_api_key: str | None = None, **kwargs) -> ChatOllama | ChatOpenAI:
    """
    Factory method to return a LangChain LLM object for image processing.

    Args:
        provider (str or LLMProvider): 'ollama', 'openai', 'muse', or the
            matching LLMProvider enum member.
        openai_api_key (str): Your OpenAI API key if using OpenAI.
        kwargs: Additional model parameters (e.g., model name, temperature,
            max_tokens, muse_api_key/api_key, base_url).

    Returns:
        LangChain LLM object (ChatOllama or ChatOpenAI)

    Raises:
        ValueError: If an unsupported provider is specified or OpenAI API key is missing.
    """
    # Input validation
    if not isinstance(provider, (str, LLMProvider)):
        raise ValueError("Provider must be string or LLMProvider enum")

    # Accept both string and LLMProvider enum for provider
    if isinstance(provider, LLMProvider):
        provider = provider.value
    provider = str(provider).lower()

    if provider == "ollama":
        model = kwargs.get("model", "llama3.2-vision")
        temperature = kwargs.get("temperature", 0.1)
        return ChatOllama(model=model, temperature=temperature)
    elif provider == "openai":
        if openai_api_key is None:
            openai_api_key = os.getenv("OPENAI_API_KEY")
        if not openai_api_key:
            raise ValueError(
                "OpenAI API key must be provided for OpenAI provider.")
        model = kwargs.get("model", "gpt-4o")  # Updated default model name
        temperature = kwargs.get("temperature", 0.1)
        return ChatOpenAI(model=model, openai_api_key=openai_api_key, temperature=temperature)
    elif provider == "muse":
        api_key = kwargs.get("muse_api_key") or kwargs.get("api_key") or os.getenv("MUSE_API_KEY")
        if not api_key:
            raise ValueError(
                "Muse API key must be provided for the muse provider.")
        model = kwargs.get("model", "muse-ember-1.1")
        temperature = kwargs.get("temperature", 0.1)
        # Meta serves OpenAI-compatible routes only under /v1 (probed: unversioned
        # paths 404, /v1/* returns an auth error), so normalize a bare host.
        base_url = (kwargs.get("base_url") or os.getenv("MUSE_BASE_URL")
                    or "https://api.meta.ai").rstrip("/")
        if not base_url.endswith("/v1"):
            base_url = f"{base_url}/v1"
        client_kwargs = dict(model=model, api_key=api_key, base_url=base_url,
                               temperature=temperature)
        if kwargs.get("max_tokens"):
            client_kwargs["max_tokens"] = kwargs["max_tokens"]
        return ChatOpenAI(**client_kwargs)
    else:
        raise ValueError("Unsupported provider. Use 'ollama', 'openai', or 'muse'.")
