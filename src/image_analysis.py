"""
image_analysis.py

Async image analysis through the LangChain chat-model factory, so the same code
path serves OpenAI and Ollama vision models.
"""
import asyncio
import base64
import json
import logging
import os
from enum import Enum
from typing import Any, Dict, TypedDict, Union

from langchain_core.messages import HumanMessage

from .config import Config
from .llm_factory import LLMProvider, get_llm


class AnalysisStatus(str, Enum):
    """Outcome of an analysis call, independent of the model's wording."""

    PERSON = "person"
    NO_PERSON = "no_person"
    ERROR = "error"


class ImageAnalysisResult(TypedDict):
    """
    TypedDict for the structured output of analyze_image.
    Fields:
        person_present (bool | None): Whether a person is present in the image.
        description (str): Short description of the person or a message if no person is detected.
    """
    person_present: Union[bool, None]
    description: str


_TRUE_WORDS = {"true", "yes", "y", "1", "person", "present"}
_FALSE_WORDS = {"false", "no", "n", "0", "none", "empty", "absent"}


def _error_result(message: str) -> Dict[str, Any]:
    """Build a failed analysis result so callers can keep the image."""
    return {
        "person_present": None,
        "description": message,
        "status": AnalysisStatus.ERROR.value,
    }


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


def _normalize_result(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Attach a status to a parsed model response."""
    person_present = _coerce_person_present(payload.get("person_present"))
    description = payload.get("description")
    description = description.strip() if isinstance(description, str) else ""

    if person_present is None:
        return _error_result(
            description or "Model returned no usable person_present value")
    if not description:
        description = ("A person is present." if person_present
                       else "No person detected.")

    return {
        "person_present": person_present,
        "description": description,
        "status": (AnalysisStatus.PERSON if person_present
                   else AnalysisStatus.NO_PERSON).value,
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
    example = {k: "..." for k in fields}
    example_json = json.dumps(example)
    doc = schema.__doc__ or ""
    return (
        f"Respond ONLY with a JSON object matching this structure: {example_json}. "
        f"Fields: {doc.strip()}"
    )


async def analyze_image_async(
    image_path: str,
    provider: str = None,
    model: str = None,
    temperature: float = None,
    openai_api_key: str = None,
) -> Dict[str, Any]:
    """
    Analyse an image with the configured vision model.

    Args:
        image_path (str): Path to image file
        provider (str): LLM provider ('openai' or 'ollama'); defaults to config
        model (str): Model name; defaults to the provider default
        temperature (float): Sampling temperature; defaults to config
        openai_api_key (str): OpenAI API key if using OpenAI
    Returns:
        Dict with person_present, description, and a status of 'person',
        'no_person', or 'error'. Provider failures, timeouts, and malformed
        responses yield the 'error' status instead of an exception so callers
        can keep the captured image.
    """
    # Input validation
    if not isinstance(image_path, str) or not image_path.strip():
        raise ValueError("Invalid image path provided")

    provider = (provider or Config.DEFAULT_LLM_PROVIDER or "").strip().lower()
    model = model or Config.DEFAULT_LLM_MODEL
    temperature = Config.LLM_TEMPERATURE if temperature is None else temperature

    if provider not in {member.value for member in LLMProvider}:
        return _error_result(
            f"Unsupported LLM provider: {provider or '<empty>'}")

    # Check if file exists
    if not os.path.exists(image_path):
        raise FileNotFoundError(f"Image file not found: {image_path}")

    # Convert image to base64 data URL
    data_url = image_to_base64_data_url(image_path)

    # Prepare prompt
    prompt = get_prompt_from_schema(ImageAnalysisResult)

    try:
        llm = get_llm(provider, openai_api_key=openai_api_key,
                      model=model, temperature=temperature)
    except ValueError as exc:
        return _error_result(str(exc))

    # LangChain expects a list of HumanMessage objects with proper content structure
    lc_messages = [HumanMessage(content=[
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": {"url": data_url}}
    ])]

    last_error = "no attempt made"
    for attempt in range(Config.MAX_RETRIES):
        try:
            async with asyncio.timeout(Config.LLM_TIMEOUT):
                response = await llm.ainvoke(lc_messages)
            content = response.content.strip() if hasattr(
                response, 'content') else str(response).strip()

            if not content:
                last_error = "empty response from LLM"
                logging.warning("%s from %s (attempt %d/%d)", last_error,
                                provider, attempt + 1, Config.MAX_RETRIES)
            else:
                parsed = _parse_json_response(content)
                if parsed is not None:
                    return _normalize_result(parsed)
                last_error = "invalid JSON from LLM"
                logging.warning("%s from %s (attempt %d/%d): %s", last_error,
                                provider, attempt + 1, Config.MAX_RETRIES, content[:100])

        except TimeoutError:
            last_error = f"LLM call timed out after {Config.LLM_TIMEOUT}s"
            logging.warning("%s (attempt %d/%d)", last_error,
                            attempt + 1, Config.MAX_RETRIES)
        except Exception as exc:  # provider SDK and network errors vary by backend
            last_error = str(exc) or exc.__class__.__name__
            logging.warning("LLM call failed (attempt %d/%d): %s",
                            attempt + 1, Config.MAX_RETRIES, exc)

        if attempt < Config.MAX_RETRIES - 1:
            await asyncio.sleep(Config.RETRY_DELAY * (2 ** attempt))

    logging.error("All LLM attempts failed: %s", last_error)
    return _error_result(f"Analysis failed: {last_error}")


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
        if isinstance(result, Exception):
            logging.error("Failed to process %s: %s", image_paths[i], result)
            processed_results.append(_error_result("Processing failed"))
        else:
            processed_results.append(result)

    return processed_results


# Demo usage
async def demo_async_analysis():
    """Demonstrate async image analysis."""
    image_paths = ["images/test1.jpg", "images/test2.jpg", "images/test3.jpg"]

    # Process all images concurrently
    results = await process_multiple_images_async(image_paths)

    for path, result in zip(image_paths, results):
        logging.debug("Processed %s: %s", path, result)


if __name__ == "__main__":
    asyncio.run(demo_async_analysis())
