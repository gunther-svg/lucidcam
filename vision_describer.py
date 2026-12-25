import asyncio
import base64
from dataclasses import dataclass
import json
import re
from urllib.parse import urlparse

import aiohttp

from prompt_handler import clean_vague_words

VISION_PROVIDERS = (
    ("Gemini", "gemini"),
    ("OpenAI-Compatible", "openai_compatible"),
)
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_TIMEOUT_S = 25.0

_VALID_PROVIDERS = {key for _, key in VISION_PROVIDERS}
_LOCALHOST_HOSTS = {"localhost", "127.0.0.1", "::1"}

_ANCHOR_PROMPT = (
    "Describe only the visible, concrete traits of the main person in this reference image "
    "for live video character replacement. Do not use quality buzzwords such as realistic, "
    "photorealistic, cinematic, 4k, or seamless. Provide concise phrases for:\n"
    '- "face": facial shape and features, eyes, skin tone, hair color/length/texture, facial hair, glasses\n'
    '- "build": body build, shoulder width, proportions, posture (e.g. "slender", "broad-shouldered athletic build")\n'
    '- "outfit": garment type, fit, color, material/texture, visible accessories\n'
    'Respond ONLY with a valid JSON object: {"face": "...", "build": "...", "outfit": "..."}.'
)


class VisionError(RuntimeError):
    """Raised when vision description or JSON parsing fails."""


@dataclass
class VisionAnchors:
    face: str
    build: str
    outfit: str
    provider: str
    model: str


def _clean_anchor_value(value: object) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    cleaned = clean_vague_words(value.strip())
    cleaned = re.sub(r"\s*,\s*", ", ", cleaned)
    cleaned = re.sub(r"(?:,\s*){2,}", ", ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned.strip(".,;: ")


def _extract_json_object(raw_text: str) -> dict:
    stripped = raw_text.strip()
    if not stripped:
        raise VisionError("Vision model returned an empty response.")

    # 1. Raw JSON object
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    # 2. Markdown code fence (```json ... ``` or ``` ... ```)
    for match in re.finditer(r"```(?:json)?\s*([\s\S]*?)```", stripped, re.IGNORECASE):
        fenced = match.group(1).strip()
        try:
            parsed = json.loads(fenced)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue

    # 3. First valid {...} JSON object inside arbitrary text
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(stripped):
        if ch != "{":
            continue
        try:
            parsed, _ = decoder.raw_decode(stripped[idx:])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue

    raise VisionError("Could not parse a valid JSON object from vision model response.")


def parse_anchors_json(raw_text: str, provider: str = "", model: str = "") -> VisionAnchors:
    """Parse face, build, and outfit anchors from raw, fenced, or embedded JSON."""
    if not isinstance(raw_text, str):
        raise VisionError("Vision model response text must be a string.")

    data = _extract_json_object(raw_text)
    face = _clean_anchor_value(data.get("face"))
    build = _clean_anchor_value(data.get("build"))
    outfit = _clean_anchor_value(data.get("outfit"))

    if not (face or build or outfit):
        raise VisionError("Vision model response did not contain any non-empty anchor fields.")

    return VisionAnchors(
        face=face,
        build=build,
        outfit=outfit,
        provider=provider,
        model=model,
    )


def _is_localhost_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    return host in _LOCALHOST_HOSTS


def _sanitize_error_text(text: str, api_key: str, max_len: int = 240) -> str:
    sanitized = (text or "").replace("\r", " ").replace("\n", " ").strip()
    if api_key:
        sanitized = sanitized.replace(api_key, "[REDACTED]")
    sanitized = re.sub(r"\s+", " ", sanitized).strip()
    if len(sanitized) > max_len:
        sanitized = sanitized[: max_len - 3].rstrip() + "..."
    return sanitized


def _extract_gemini_text(payload: object) -> str:
    try:
        if not isinstance(payload, dict):
            raise TypeError("response is not a JSON object")
        text = payload["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError, TypeError) as exc:
        raise VisionError("Malformed Gemini response: missing candidate text.") from exc
    if not isinstance(text, str) or not text.strip():
        raise VisionError("Malformed Gemini response: candidate text is empty.")
    return text


def _extract_openai_text(payload: object) -> str:
    try:
        if not isinstance(payload, dict):
            raise TypeError("response is not a JSON object")
        text = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise VisionError("Malformed OpenAI-compatible response: missing message content.") from exc
    if not isinstance(text, str) or not text.strip():
        raise VisionError("Malformed OpenAI-compatible response: message content is empty.")
    return text


async def describe_reference_image(
    image_bytes: bytes,
    provider: str,
    api_key: str,
    model: str = "",
    base_url: str = "",
    mime_type: str = "image/jpeg",
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> VisionAnchors:
    """Analyze a reference image via Gemini or an OpenAI-compatible vision endpoint."""
    if not image_bytes:
        raise VisionError("Reference image data is empty.")

    provider_key = (provider or "").strip().lower()
    if provider_key not in _VALID_PROVIDERS:
        raise VisionError(f"Unsupported vision provider: {provider!r}.")

    clean_key = (api_key or "").strip()
    chosen_mime = (mime_type or "").strip() or "image/jpeg"
    image_b64 = base64.b64encode(image_bytes).decode("ascii")

    if provider_key == "gemini":
        if not clean_key:
            raise VisionError("Gemini API key is required.")
        chosen_model = (model or "").strip() or DEFAULT_GEMINI_MODEL
        provider_label = "Gemini"
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{chosen_model}:generateContent"
        headers = {
            "x-goog-api-key": clean_key,
            "Content-Type": "application/json",
        }
        body = {
            "contents": [
                {
                    "parts": [
                        {"text": _ANCHOR_PROMPT},
                        {
                            "inline_data": {
                                "mime_type": chosen_mime,
                                "data": image_b64,
                            }
                        },
                    ]
                }
            ],
            "generationConfig": {
                "temperature": 0.2,
                "responseMimeType": "application/json",
            },
        }
        extract_text = _extract_gemini_text
    else:
        chosen_base = (base_url or "").strip() or DEFAULT_OPENAI_BASE_URL
        if not clean_key and not _is_localhost_url(chosen_base):
            raise VisionError("API key is required for non-localhost OpenAI-compatible endpoints.")
        chosen_model = (model or "").strip() or DEFAULT_OPENAI_MODEL
        provider_label = "OpenAI-compatible"
        url = f"{chosen_base.rstrip('/')}/chat/completions"
        headers = {"Content-Type": "application/json"}
        if clean_key:
            headers["Authorization"] = f"Bearer {clean_key}"
        body = {
            "model": chosen_model,
            "temperature": 0.2,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": _ANCHOR_PROMPT},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:{chosen_mime};base64,{image_b64}",
                            },
                        },
                    ],
                }
            ],
        }
        extract_text = _extract_openai_text

    timeout = aiohttp.ClientTimeout(total=timeout_s)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(url, headers=headers, json=body) as resp:
                if resp.status != 200:
                    raw_err = await resp.text()
                    snippet = _sanitize_error_text(raw_err, clean_key)
                    if snippet:
                        raise VisionError(f"{provider_label} API error (HTTP {resp.status}): {snippet}")
                    raise VisionError(f"{provider_label} API error (HTTP {resp.status}).")
                try:
                    data = await resp.json(content_type=None)
                except Exception as exc:
                    raise VisionError(f"Malformed {provider_label} response: invalid JSON.") from exc
    except asyncio.TimeoutError:
        raise VisionError(f"{provider_label} request timed out after {timeout_s:g}s.") from None
    except aiohttp.ClientError as exc:
        detail = _sanitize_error_text(str(exc), clean_key)
        raise VisionError(f"{provider_label} network error: {detail}") from None

    raw_text = extract_text(data)
    return parse_anchors_json(raw_text, provider=provider_key, model=chosen_model)
