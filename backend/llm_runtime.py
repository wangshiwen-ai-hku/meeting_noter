import random
import threading
import time
from typing import Callable, TypeVar

from backend.llm_logging import log_llm_event


T = TypeVar("T")

_MODEL_LOCKS = {}
_MODEL_LOCKS_GUARD = threading.Lock()


def model_family(model_name: str) -> str:
    if model_name.startswith("gemini-"):
        return "gemini"
    return model_name or "default"


def model_lock(model_name: str) -> threading.Lock:
    family = model_family(model_name)
    with _MODEL_LOCKS_GUARD:
        if family not in _MODEL_LOCKS:
            _MODEL_LOCKS[family] = threading.Lock()
        return _MODEL_LOCKS[family]


def is_rate_limit_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return "429" in text or "too many requests" in text or "rate limit" in text or "resource_exhausted" in text


def is_transient_model_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return "503" in text or "unavailable" in text or "high demand" in text or "overloaded" in text


def invoke_with_model_limit(action: str, model_name: str, call: Callable[[], T], attempts: int = 2) -> T:
    last_error = None
    for attempt in range(max(1, attempts)):
        with model_lock(model_name):
            try:
                return call()
            except Exception as exc:
                last_error = exc
                if not is_rate_limit_error(exc) or attempt >= attempts - 1:
                    raise
                delay = 1.2 + attempt * 1.8 + random.random() * 0.4
                log_llm_event("llm_rate_limit_retry", {
                    "action": action,
                    "model": model_name,
                    "attempt": attempt + 1,
                    "delay_ms": int(delay * 1000),
                    "error": str(exc),
                })
        time.sleep(delay)
    raise last_error or RuntimeError("LLM call failed")
