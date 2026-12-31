"""
image_analysis.py

Async vision analysis through the LangChain provider registry: OpenAI,
DeepSeek, Muse, and Ollama share one code path, with a per-provider circuit
breaker and an optional fallback provider.
"""
import asyncio
import base64
import json
import logging
import os
import time
from enum import Enum
from typing import Any, Dict, Optional, TypedDict, Union

from langchain_core.messages import HumanMessage

from .config import Config
from .llm_factory import (
    get_llm,
    is_vision_capable,
    normalize_provider,
    resolve_model,
)


class AnalysisStatus(str, Enum):
    """Outcome of an analysis call, independent of the model's wording."""

    PERSON = "person"
    NO_PERSON = "no_person"
    ERROR = "error"


class ImageAnalysisResult(TypedDict):
    """
    JSON contract for a vision-model reply.
    Fields:
        person_present (bool): Whether a person is visible in the frame.
        announcement (str): One factual sentence for text-to-speech, at most DESCRIPTION_MAX_CHARS characters; no names, identities, or speculation. Do not guess walking direction or whether the person is approaching or leaving; the system determines movement separately from multiple frames.
        description (str): One to three factual sentences about what is visible. Do not infer travel direction or destination; state facing direction only when it is unambiguous.
        confidence (float): Confidence from 0.0 to 1.0 that a person is present.
    """
    person_present: bool
    announcement: str
    description: str
    confidence: float


class CircuitBreaker:
    """Stop calling a provider that keeps failing until its cooldown expires."""

    def __init__(self, failure_threshold: int = 3, reset_timeout: float = 60.0):
        self.failure_threshold = failure_threshold
        self.reset_timeout = reset_timeout
        self._failures = 0
        self._opened_at: Optional[float] = None

    def allow(self) -> bool:
        """True when a call may be attempted."""
        if self._opened_at is None:
            return True
        if time.monotonic() - self._opened_at >= self.reset_timeout:
            self._opened_at = None
            self._failures = 0
            return True
        return False

    def record_success(self) -> None:
        self._failures = 0
        self._opened_at = None

    def record_failure(self) -> None:
        self._failures += 1
        if self._failures >= self.failure_threshold:
            self._opened_at = time.monotonic()
            logging.warning(
                "Vision provider circuit breaker opened after %d failures",
                self._failures)


_BREAKERS: Dict[str, CircuitBreaker] = {}


def _breaker(provider: str) -> CircuitBreaker:
    return _BREAKERS.setdefault(provider, CircuitBreaker())


_TRUE_WORDS = {"true", "yes", "y", "1", "person", "present"}
_FALSE_WORDS = {"false", "no", "n", "0", "none", "empty", "absent"}


def _error_result(message: str, provider: Optional[str] = None,
                  model: Optional[str] = None) -> Dict[str, Any]:
    """Build a failed analysis result so callers can keep the image."""
    result: Dict[str, Any] = {
        "person_present": None,
        "description": message,
        "status": AnalysisStatus.ERROR.value,
    }
    if provider:
        result["provider"] = provider
    if model:
        result["model"] = model
    return result


def _clean_text(value: Any) -> str:
    """Collapse whitespace in model-provided text."""
    return " ".join(str(value).split()) if value else ""


def _truncate_for_tts(text: str, limit: int) -> str:
    """Trim an announcement to a whole-word limit."""
    if len(text) <= limit:
        return text
    cut = text[:limit].rstrip()
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,.;:")


def _coerce_person_present(value: Any) -> Union[bool, None]:
    """Normalize the model's answer into True, False, or None (unknown)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in _TRUE_WORDS:
            return True
        if normalized in _FALSE_WORDS:
            return False
    return None


def _coerce_confidence(value: Any) -> Optional[float]:
    try:
        confidence = float(value)
    except (TypeError, ValueError):
        return None
    return min(max(confidence, 0.0), 1.0)


def _normalize_result(payload: Dict[str, Any], provider: str,
                      model: str) -> Dict[str, Any]:
    """Attach a status, announcement, and provenance to a parsed response."""
    person_present = _coerce_person_present(payload.get("person_present"))
    description = _clean_text(payload.get("description"))
    announcement = _clean_text(payload.get("announcement")) or description

    if person_present is None:
        return _error_result(
            description or "Model returned no usable person_present value",
            provider, model)

    if not description:
        description = ("A person is present." if person_present
                       else "No person detected.")
    announcement = _truncate_for_tts(
        announcement or description, Config.DESCRIPTION_MAX_CHARS)

    return {
        "person_present": person_present,
        "announcement": announcement,
        "description": description,
        "confidence": _coerce_confidence(payload.get("confidence")),
        "status": (AnalysisStatus.PERSON if person_present
                   else AnalysisStatus.NO_PERSON).value,
        "provider": provider,
        "model": model,
    }


def _parse_json_response(content: str) -> Union[Dict[str, Any], None]:
    """Parse a model reply, tolerating Markdown code fences and prose wrappers."""
    clean_content = content.strip()
    if clean_content.startswith("```json"):
        clean_content = clean_content[7:]
    elif clean_content.startswith("```"):
        clean_content = clean_content[3:]
    if clean_content.endswith("```"):
        clean_content = clean_content[:-3]
    clean_content = clean_content.strip()

    for candidate in (clean_content, _json_object_slice(clean_content)):
        if not candidate:
            continue
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def _json_object_slice(content: str) -> str:
    """Return the outermost JSON object inside `content`, or an empty string."""
    start = content.find("{")
    end = content.rfind("}")
    if start == -1 or end <= start:
        return ""
    return content[start:end + 1]


def image_to_base64_data_url(image_path: str) -> str:
    """
    Convert a local image file to a base64-encoded data URL.

    Args:
        image_path (str): Path to the image file.

    Returns:
        str: Data URL string suitable for vision-model APIs.
    """
    # File size validation
    if os.path.getsize(image_path) > Config.MAX_IMAGE_SIZE:
        raise ValueError("Image file too large")

    ext = os.path.splitext(image_path)[1].lower()
    if ext and ext not in Config.ALLOWED_IMAGE_EXTENSIONS:
        raise ValueError(f"Unsupported image extension: {ext}")
    mime = "image/png" if ext == ".png" else "image/jpeg"
    with open(image_path, "rb") as img_file:
        data = img_file.read()
        b64 = base64.b64encode(data).decode("utf-8")
        # Clear data from memory
        del data
    return f"data:{mime};base64,{b64}"


def get_prompt_from_schema(schema: type) -> str:
    """
    Generate a prompt string for the LLM based on the schema (TypedDict) docstring and fields.
    Args:
        schema (type): The TypedDict class.
    Returns:
        str: Prompt string for the LLM.
    """
    fields = schema.__annotations__
    example = dict.fromkeys(fields, "...")
    example_json = json.dumps(example)
    doc = schema.__doc__ or ""
    return (
        f"Respond ONLY with a JSON object matching this structure: {example_json}. "
        f"Fields: {doc.strip()}"
    )


def _content_text(response: Any) -> str:
    """Flatten a LangChain message content value into plain text.

    Handles string content and structured parts carrying ``text`` or
    ``content`` entries. Reasoning-typed parts are skipped: the visible
    answer is the only text that may be treated as the model's reply.
    """
    content = getattr(response, "content", response)
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                part_type = str(item.get("type") or "").casefold()
                if "reason" in part_type or "think" in part_type:
                    continue
                for key in ("text", "content"):
                    value = item.get(key)
                    if isinstance(value, str):
                        parts.append(value)
                        break
        return "\n".join(parts).strip()
    return str(content).strip()


def _response_finish_reason(response: Any) -> str:
    """Best-effort finish_reason from LangChain response metadata."""
    metadata = getattr(response, "response_metadata", None) or {}
    if isinstance(metadata, dict) and metadata.get("finish_reason"):
        return str(metadata["finish_reason"])
    kwargs = getattr(response, "additional_kwargs", None) or {}
    if isinstance(kwargs, dict) and kwargs.get("finish_reason"):
        return str(kwargs["finish_reason"])
    return ""


def _content_part_types(response: Any) -> list[str]:
    """Summarize content part types for empty-response diagnostics."""
    content = getattr(response, "content", response)
    if isinstance(content, str):
        return ["str"] if content else []
    if isinstance(content, list):
        labels: list[str] = []
        for item in content:
            if isinstance(item, dict):
                labels.append(str(item.get("type") or "dict"))
            else:
                labels.append(type(item).__name__)
        return labels
    return [type(content).__name__]


def _log_empty_response(provider: str, response: Any, attempt: int,
                        total: int, max_tokens: int) -> str:
    """Log secrets-free diagnostics for an empty/length-truncated reply."""
    finish = _response_finish_reason(response)
    usage = getattr(response, "usage_metadata", None) or {}
    kwargs = getattr(response, "additional_kwargs", None) or {}
    detail = (
        f"finish_reason={finish or 'unknown'} parts={_content_part_types(response)} "
        f"additional_kwargs={sorted(kwargs) if isinstance(kwargs, dict) else []} "
        f"usage={usage} max_tokens={max_tokens}")
    if finish == "length":
        message = (
            f"LLM response truncated (finish_reason=length) from {provider}: "
            f"token budget exhausted before visible content")
    else:
        message = f"empty response from LLM from {provider}"
    logging.warning("%s (attempt %d/%d): %s", message, attempt, total, detail)
    return message


def _effective_max_tokens(provider: str, requested: int,
                          attempt: int) -> int:
    """Token budget for one attempt, with a Muse floor and escalation.

    Muse reasoning tokens count against max_tokens, so the configured
    200-token vision cap returns empty content. Later attempts double
    the budget instead of repeating an identical call that cannot succeed.
    """
    budget = max(1, int(requested or 0) or int(Config.VISION_MAX_TOKENS))
    if provider == "muse":
        budget = max(budget, int(Config.MUSE_MIN_MAX_TOKENS))
    if attempt > 0:
        budget *= 2 ** attempt
    return budget


def _vision_detail(provider: str, detail: Optional[str]) -> Optional[str]:
    """Pick the image-detail hint supported by the provider."""
    if provider == "ollama":
        return None
    if detail:
        return detail
    if provider == "deepseek":
        return Config.DEEPSEEK_IMAGE_DETAIL
    if provider == "muse":
        return Config.MUSE_IMAGE_DETAIL
    return "low"


def _usage_tokens(response: Any) -> Dict[str, int]:
    """Extract token counts from a LangChain response when available."""
    usage = getattr(response, "usage_metadata", None) or {}
    if not isinstance(usage, dict):
        return {}
    tokens: Dict[str, int] = {}
    for key in ("input_tokens", "output_tokens"):
        value = usage.get(key)
        if isinstance(value, int):
            tokens[key] = value
    return tokens


async def _call_provider(
    provider: str,
    data_url: str,
    prompt: str,
    model: Optional[str],
    temperature: float,
    openai_api_key: Optional[str],
    detail: Optional[str],
    max_tokens: int,
    timeout: float,
) -> Dict[str, Any]:
    """Run one provider with retries; always returns a result dictionary."""
    resolved_model = resolve_model(provider, model)
    if not is_vision_capable(provider, resolved_model):
        message = (
            f"Model {resolved_model!r} is not in the vision allowlist for {provider}")
        logging.error(message)
        return _error_result(message, provider, resolved_model)

    def _build_llm(budget: int):
        return get_llm(
            provider,
            openai_api_key=openai_api_key,
            model=resolved_model,
            temperature=temperature,
            max_tokens=budget,
        )

    try:
        llm = _build_llm(_effective_max_tokens(provider, max_tokens, 0))
    except ValueError as exc:
        return _error_result(str(exc), provider, resolved_model)

    image_block: Dict[str, Any] = {"url": data_url}
    selected_detail = _vision_detail(provider, detail)
    if selected_detail:
        image_block["detail"] = selected_detail

    messages = [HumanMessage(content=[
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": image_block},
    ])]

    breaker = _breaker(provider)
    last_error = "no attempt made"

    for attempt in range(Config.MAX_RETRIES):
        started = time.monotonic()
        try:
            async with asyncio.timeout(timeout):
                response = await llm.ainvoke(messages)
            content = _content_text(response)

            if not content:
                # Last resort only: a reasoning_content that itself parses
                # as the JSON contract is an answer, not prose to guess at.
                kwargs = getattr(response, "additional_kwargs", None) or {}
                reasoning = ""
                if isinstance(kwargs, dict):
                    reasoning = str(kwargs.get("reasoning_content") or "")
                if reasoning and _parse_json_response(reasoning) is not None:
                    content = reasoning
                else:
                    last_error = _log_empty_response(
                        provider, response, attempt + 1,
                        Config.MAX_RETRIES,
                        _effective_max_tokens(provider, max_tokens, attempt))
            if content:
                parsed = _parse_json_response(content)
                if parsed is not None:
                    result = _normalize_result(
                        parsed, provider, resolved_model)
                    result["latency_ms"] = round(
                        (time.monotonic() - started) * 1000, 1)
                    tokens = _usage_tokens(response)
                    result.update(tokens)
                    if result["status"] == AnalysisStatus.ERROR.value:
                        breaker.record_failure()
                    else:
                        breaker.record_success()
                    logging.info(
                        "Vision analysis provider=%s model=%s status=%s latency=%.0fms tokens=%s",
                        provider, resolved_model, result["status"],
                        result["latency_ms"], tokens)
                    return result
                last_error = "invalid JSON from LLM"
                logging.warning("%s from %s (attempt %d/%d): %s", last_error,
                                provider, attempt + 1, Config.MAX_RETRIES,
                                content[:100])

        except TimeoutError:
            last_error = f"LLM call timed out after {timeout}s"
            logging.warning("%s (attempt %d/%d)", last_error,
                            attempt + 1, Config.MAX_RETRIES)
        except Exception as exc:  # provider SDK and network errors vary by backend
            last_error = str(exc) or exc.__class__.__name__
            logging.warning("LLM call failed (attempt %d/%d): %s",
                            attempt + 1, Config.MAX_RETRIES, exc)

        if attempt < Config.MAX_RETRIES - 1:
            # Rebuild with an escalated budget: identical retries cannot
            # beat a token-budget truncation.
            try:
                llm = _build_llm(
                    _effective_max_tokens(provider, max_tokens, attempt + 1))
            except ValueError:
                pass
            await asyncio.sleep(Config.RETRY_DELAY * (2 ** attempt))

    breaker.record_failure()
    logging.error("All %s attempts failed: %s", provider, last_error)
    return _error_result(
        f"Analysis failed: {last_error}", provider, resolved_model)


async def analyze_image_async(
    image_path: str,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    temperature: Optional[float] = None,
    openai_api_key: Optional[str] = None,
    detail: Optional[str] = None,
    max_tokens: Optional[int] = None,
    timeout: Optional[float] = None,
    fallback_provider: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Analyse an image with the configured vision provider, falling back when needed.

    Args:
        image_path (str): Path to image file
        provider (str): Vision provider; defaults to ``VISION_PROVIDER``
        model (str): Model override for the primary provider
        temperature (float): Sampling temperature; defaults to config
        openai_api_key (str): OpenAI key override
        detail (str): Image detail hint (low/high/original/auto) for OpenAI-compatible APIs
        max_tokens (int): Output token cap; defaults to ``VISION_MAX_TOKENS``
        timeout (float): Per-attempt timeout; defaults to ``LLM_TIMEOUT``
        fallback_provider (str): Override for ``VISION_FALLBACK_PROVIDER``

    Returns:
        Dict with ``person_present``, ``announcement``, ``description``, a
        ``status`` of 'person', 'no_person', or 'error', and provider telemetry
        (``provider``, ``model``, ``latency_ms``, tokens, ``fallback_from``).
        Provider failures and timeouts yield the 'error' status so callers can
        keep the captured image; a configured fallback provider is tried first.
    """
    # Input validation
    if not isinstance(image_path, str) or not image_path.strip():
        raise ValueError("Invalid image path provided")

    try:
        primary = normalize_provider(provider or Config.VISION_PROVIDER)
    except ValueError as exc:
        return _error_result(str(exc))

    temperature = Config.LLM_TEMPERATURE if temperature is None else temperature
    max_tokens = Config.VISION_MAX_TOKENS if max_tokens is None else max_tokens
    timeout = float(Config.LLM_TIMEOUT if timeout is None else timeout)

    # Check if file exists
    if not os.path.exists(image_path):
        raise FileNotFoundError(f"Image file not found: {image_path}")

    # Convert image to base64 data URL
    data_url = image_to_base64_data_url(image_path)

    # Prepare prompt
    prompt = get_prompt_from_schema(ImageAnalysisResult)

    fallback = fallback_provider
    if fallback is None:
        fallback = Config.VISION_FALLBACK_PROVIDER

    chain = [primary]
    if fallback and str(fallback).strip().lower() not in {"none", primary}:
        try:
            chain.append(normalize_provider(fallback))
        except ValueError:
            logging.warning("Ignoring invalid fallback provider %r", fallback)

    last_result: Optional[Dict[str, Any]] = None
    for index, name in enumerate(chain):
        if not _breaker(name).allow():
            logging.warning("Skipping %s: circuit breaker is open", name)
            continue

        # A model override only applies to the primary provider.
        candidate_model = model if index == 0 else None
        result = await _call_provider(
            name, data_url, prompt, candidate_model, temperature,
            openai_api_key, detail, max_tokens, timeout)

        if result["status"] != AnalysisStatus.ERROR.value:
            if index > 0:
                result["fallback_from"] = primary
                logging.info("Vision fallback %s succeeded after %s failed",
                             name, primary)
            return result
        last_result = result

    if last_result is not None:
        return last_result
    return _error_result(
        "All configured vision providers are temporarily unavailable", primary)


async def process_multiple_images_async(image_paths: list[str]) -> list[Dict[str, Any]]:
    """
    Process multiple images concurrently using async.

    Args:
        image_paths: List of image file paths

    Returns:
        List of analysis results
    """
    tasks = [analyze_image_async(path) for path in image_paths]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    # Handle exceptions
    processed_results = []
    for i, result in enumerate(results):
        if isinstance(result, BaseException):
            logging.error("Failed to process %s: %s", image_paths[i], result)
            processed_results.append(_error_result("Processing failed"))
        else:
            processed_results.append(result)

    return processed_results
