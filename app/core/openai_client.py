from __future__ import annotations

import os
from functools import lru_cache

from dotenv import load_dotenv
from openai import OpenAI

from app.core.config import get_settings
from app.core.logger import logger

load_dotenv()


@lru_cache(maxsize=1)
def get_openai_client() -> OpenAI | None:
    # Business Core's canonical configuration name is KALP_OPENAI_API_KEY.
    # Keep OPENAI_API_KEY as a migration alias, but never require operators to
    # duplicate a governed platform secret into a second environment variable.
    api_key = (
        get_settings().openai_api_key
        or os.getenv("KALP_OPENAI_API_KEY")
        or os.getenv("KALPZERO_OPENAI_API_KEY")
        or os.getenv("OPENAI_API_KEY")
    )
    if not api_key:
        logger.warning("The governed OpenAI provider is not configured. AI features will run in degraded mode.")
        return None

    try:
        return OpenAI(api_key=api_key)
    except Exception:
        logger.exception("Failed to initialize OpenAI client.")
        return None


def get_openai_model() -> str:
    return os.getenv("KALP_OPENAI_MODEL") or os.getenv("OPENAI_MODEL") or "gpt-4o-mini"
