"""Shared Gemini Flash free-tier fallback helper (civicpulse/agents/flash_fallback.py).

Strictly invoked ONLY as Tier 3 in the escalation ladder:
    Local Ollama -> Deterministic Evaluator -> Gemini Flash (free tier)

Never called if local Ollama succeeds and passes deterministic evaluation,
and gracefully returns None if GEMINI_API_KEY is unset or google-genai is unavailable.
"""
from __future__ import annotations

import os
from typing import Optional

DEFAULT_FLASH_MODEL = "gemini-3.5-flash-lite"


def get_env_with_windows_user_fallback(name: str) -> str:
    """Reads an env var from process env, falling back to Windows HKCU\\Environment if unset."""
    val = os.getenv(name, "").strip()
    if val:
        return val
    if os.name == "nt":
        try:
            import winreg  # type: ignore

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
                reg_val, _ = winreg.QueryValueEx(key, name)
                cleaned = str(reg_val or "").strip()
                if cleaned:
                    return cleaned
        except Exception:
            pass
    return ""


def get_gemini_api_key() -> str:
    return get_env_with_windows_user_fallback("GEMINI_API_KEY")


def is_flash_available() -> bool:
    if not get_gemini_api_key():
        return False
    try:
        import google.genai  # noqa: F401

        return True
    except Exception:
        return False


def get_flash_model_name() -> str:
    return os.getenv("CIVICPULSE_FLASH_MODEL", DEFAULT_FLASH_MODEL).strip() or DEFAULT_FLASH_MODEL


def call_gemini_flash(
    prompt: str,
    *,
    json_mode: bool = True,
    model: Optional[str] = None,
    pdf_bytes: Optional[bytes] = None,
) -> Optional[str]:
    """Calls Gemini Flash (free tier) as a fallback when local Ollama fails evaluation."""
    api_key = get_gemini_api_key()
    if not api_key:
        return None
    try:
        from google import genai  # type: ignore
        from google.genai import types  # type: ignore
    except Exception:
        return None

    client = genai.Client(api_key=api_key)
    target_model = model or get_flash_model_name()

    contents: list = []
    if pdf_bytes is not None:
        contents.append(types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf"))
    contents.append(prompt)

    cfg = types.GenerateContentConfig(temperature=0.0)
    if json_mode:
        cfg.response_mime_type = "application/json"

    resp = client.models.generate_content(
        model=target_model,
        contents=contents,
        config=cfg,
    )
    txt = (getattr(resp, "text", None) or "").strip()
    return txt or None
