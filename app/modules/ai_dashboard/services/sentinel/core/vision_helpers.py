import base64
import json
import logging
import os
from io import BytesIO
from typing import Any

from openai import OpenAI

logger = logging.getLogger(__name__)

_client: OpenAI | None = None


def _get_client() -> OpenAI:
    global _client
    if _client is None:
        _client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
    return _client


def _encode_image(image_buffer: BytesIO) -> str:
    image_buffer.seek(0)
    data = image_buffer.read()
    image_buffer.seek(0)
    return base64.b64encode(data).decode("utf-8")


def classify_image_context(image_buffer: BytesIO) -> str:
    if not image_buffer:
        return "unknown"

    logger.info("AI Vision: classifying image context")
    base64_image = _encode_image(image_buffer)

    try:
        response = _get_client().chat.completions.create(
            model="gpt-4o",
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "Classify this image as 'interior', 'exterior', or 'logo'. Return only one word.",
                        },
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{base64_image}"}},
                    ],
                }
            ],
            max_tokens=10,
        )
        classification = str(response.choices[0].message.content or "").strip().lower()
        if "exterior" in classification:
            return "exterior"
        if "interior" in classification:
            return "interior"
        if "logo" in classification:
            return "logo"
        return "unknown"
    except Exception as exc:
        logger.warning("Vision classify failed: %s", exc)
        return "unknown"


def detect_all_items(image_buffer: BytesIO) -> dict[str, Any]:
    if not image_buffer:
        return {"error": "No image"}

    logger.info("AI Vision: detecting inventory")
    base64_image = _encode_image(image_buffer)

    try:
        response = _get_client().chat.completions.create(
            model="gpt-4o",
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are an inventory specialist. Return only JSON in format: "
                        '{"detected_items": {"Furniture": ["sofa"], "Decor": ["rug"]}}.'
                    ),
                },
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "List all items visible in this image."},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{base64_image}"}},
                    ],
                },
            ],
            max_tokens=500,
            response_format={"type": "json_object"},
        )
        content = str(response.choices[0].message.content or "{}")
        return json.loads(content)
    except Exception as exc:
        logger.warning("Vision inventory scan failed: %s", exc)
        return {"error": str(exc)}


def extract_color_palette(image_buffer: BytesIO) -> str:
    if not image_buffer:
        return "random"

    logger.info("AI Vision: extracting color palette")
    base64_image = _encode_image(image_buffer)

    try:
        response = _get_client().chat.completions.create(
            model="gpt-4o",
            messages=[
                {
                    "role": "system",
                    "content": "You are a color expert. Analyze the image and extract 3-5 dominant hex color codes.",
                },
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "Return only comma-separated hex codes like #FF0000, #000000.",
                        },
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{base64_image}"}},
                    ],
                },
            ],
            max_tokens=50,
        )
        return str(response.choices[0].message.content or "").strip() or "random"
    except Exception as exc:
        logger.warning("Vision color extraction failed: %s", exc)
        return "random"


def analyze_style_context(image_buffer: BytesIO) -> str:
    if not image_buffer:
        return "Modern Design"

    logger.info("AI Vision: analyzing style context")
    base64_image = _encode_image(image_buffer)

    try:
        response = _get_client().chat.completions.create(
            model="gpt-4o",
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                "Analyze this image for website design context. Identify style (e.g., Minimalist, Brutalist, Luxury), "
                                "lighting mood, and key textures. Return one concise sentence."
                            ),
                        },
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{base64_image}"}},
                    ],
                }
            ],
            max_tokens=60,
        )
        return str(response.choices[0].message.content or "").strip() or "Modern Design"
    except Exception as exc:
        logger.warning("Vision style analysis failed: %s", exc)
        return "Modern Design"
