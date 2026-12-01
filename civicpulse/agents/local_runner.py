from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Generic, List, Optional, Type, TypeVar

import requests
from pydantic import BaseModel, ValidationError

from civicpulse.pipeline.validators import validate_prompt_hygiene

try:
    from civicpulse.config import SETTINGS
    _DEFAULT_OLLAMA_URL = SETTINGS.ollama_url
    _DEFAULT_OLLAMA_MODEL = SETTINGS.ollama_model
except Exception:
    _DEFAULT_OLLAMA_URL = "http://localhost:11434/api/generate"
    _DEFAULT_OLLAMA_MODEL = "qwen2.5:3b"

T = TypeVar("T", bound=BaseModel)
LLMCallable = Callable[[str, "RunnerConfig"], str]

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_EVIDENCE_FIELDS = {"evidence_quote", "source_url"}


@dataclass(frozen=True)
class RunnerConfig:
    ollama_url: str = _DEFAULT_OLLAMA_URL
    model: str = _DEFAULT_OLLAMA_MODEL
    num_ctx: int = 4096
    num_predict: int = 1024
    timeout: int = 180
    temperature: float = 0.0
    num_thread: Optional[int] = None
    keep_alive: str = "10m"

    @classmethod
    def from_env(cls, profile: Optional[str] = None) -> "RunnerConfig":
        active_profile = (profile or os.getenv("CIVICPULSE_AGENT_PROFILE", "")).strip().lower()
        if active_profile == "laptop":
            return cls(
                ollama_url=os.getenv("OLLAMA_URL", _DEFAULT_OLLAMA_URL),
                model=os.getenv("OLLAMA_MODEL", "qwen2.5:1.5b"),
                num_ctx=int(os.getenv("OLLAMA_NUM_CTX", "2048")),
                num_predict=int(os.getenv("OLLAMA_NUM_PREDICT", "512")),
                timeout=int(os.getenv("OLLAMA_TIMEOUT", "180")),
                temperature=0.0,
                num_thread=int(os.getenv("OLLAMA_NUM_THREAD", "4")),
            )

        thread_env = os.getenv("OLLAMA_NUM_THREAD", "").strip()
        return cls(
            ollama_url=os.getenv("OLLAMA_URL", _DEFAULT_OLLAMA_URL),
            model=os.getenv("OLLAMA_MODEL", _DEFAULT_OLLAMA_MODEL),
            num_ctx=int(os.getenv("OLLAMA_NUM_CTX", "4096")),
            num_predict=int(os.getenv("OLLAMA_NUM_PREDICT", "1024")),
            timeout=int(os.getenv("OLLAMA_TIMEOUT", "300")),
            temperature=0.0,
            num_thread=int(thread_env) if thread_env else None,
        )


@dataclass
class AgentRunResult(Generic[T]):
    status: str  # "ok" | "needs_review"
    data: Optional[T] = None
    attempts: int = 0
    errors: List[str] = field(default_factory=list)
    raw_responses: List[str] = field(default_factory=list)
    model: str = ""
    elapsed_sec: float = 0.0

    @property
    def ok(self) -> bool:
        return self.status == "ok" and self.data is not None


def _schema_has_evidence_field(schema_cls: Type[BaseModel]) -> bool:
    """Recursively checks that the Pydantic schema requires evidence_quote or source_url."""
    json_schema = schema_cls.model_json_schema()

    def _walk(node: Any) -> bool:
        if isinstance(node, dict):
            props = node.get("properties")
            if isinstance(props, dict) and (_EVIDENCE_FIELDS & set(props.keys())):
                return True
            return any(_walk(v) for v in node.values())
        if isinstance(node, list):
            return any(_walk(item) for item in node)
        return False

    return _walk(json_schema)


def _strip_json_fences(raw: str) -> str:
    return _CODE_FENCE_RE.sub("", (raw or "").strip()).strip()


def _default_ollama_call(prompt: str, config: RunnerConfig) -> str:
    options: dict[str, Any] = {
        "temperature": 0.0,
        "num_ctx": config.num_ctx,
        "num_predict": config.num_predict,
    }
    if config.num_thread is not None:
        options["num_thread"] = config.num_thread

    resp = requests.post(
        config.ollama_url,
        json={
            "model": config.model,
            "prompt": prompt,
            "stream": False,
            "format": "json",
            "keep_alive": config.keep_alive,
            "options": options,
        },
        timeout=config.timeout,
    )
    resp.raise_for_status()
    return str(resp.json().get("response", ""))


def run_structured_agent(
    prompt: str,
    schema_cls: Type[T],
    *,
    config: Optional[RunnerConfig] = None,
    max_retries: int = 2,
    require_evidence: bool = True,
    llm_fn: Optional[LLMCallable] = None,
) -> AgentRunResult[T]:
    """
    Executes a local Ollama extraction with strict JSON + Pydantic validation.
    Retries up to `max_retries` times with exact validation feedback before
    returning status='needs_review'.
    """
    validate_prompt_hygiene(prompt)
    if require_evidence and not _schema_has_evidence_field(schema_cls):
        raise ValueError(
            f"Schema {schema_cls.__name__} must include at least one grounding field "
            f"({', '.join(sorted(_EVIDENCE_FIELDS))})."
        )

    cfg = config or RunnerConfig.from_env()
    caller = llm_fn or _default_ollama_call
    errors: List[str] = []
    raw_responses: List[str] = []
    current_prompt = prompt
    start = time.perf_counter()

    total_attempts = max(1, max_retries + 1)
    for attempt in range(1, total_attempts + 1):
        try:
            raw = caller(current_prompt, cfg)
            raw_responses.append(raw)
        except Exception as exc:
            errors.append(f"Attempt {attempt} transport error: {type(exc).__name__}: {exc}")
            if attempt == total_attempts:
                break
            continue

        cleaned = _strip_json_fences(raw)
        try:
            parsed = json.loads(cleaned)
            validated = schema_cls.model_validate(parsed)
            return AgentRunResult(
                status="ok",
                data=validated,
                attempts=attempt,
                errors=errors,
                raw_responses=raw_responses,
                model=cfg.model,
                elapsed_sec=round(time.perf_counter() - start, 3),
            )
        except (json.JSONDecodeError, ValidationError) as exc:
            err_msg = str(exc)
            errors.append(f"Attempt {attempt} validation error: {err_msg}")
            if attempt < total_attempts:
                current_prompt = (
                    f"{prompt}\n\n"
                    f"PREVIOUS OUTPUT FAILED VALIDATION:\n{err_msg}\n\n"
                    "Fix ONLY the validation error above and return valid JSON matching the required schema."
                )

    return AgentRunResult(
        status="needs_review",
        data=None,
        attempts=total_attempts,
        errors=errors,
        raw_responses=raw_responses,
        model=cfg.model,
        elapsed_sec=round(time.perf_counter() - start, 3),
    )
