"""Pluggable zero-cost LLM extraction providers (Rules-Only, Gemini free tier, Ollama, OpenAI-compat)."""

from __future__ import annotations

import base64
import json
import logging
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

import httpx

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)

_PROMPT_CANDIDATES = (
    Path(__file__).resolve().parents[2] / "prompts" / "invoice_extract_v1.md",
    Path(__file__).resolve().parents[3] / "prompts" / "invoice_extract_v1.md",
)

_FALLBACK_SYSTEM_PROMPT = (
    "You are ProofDesk's financial document extraction engine. "
    "Extract invoice_number, invoice_date (YYYY-MM-DD), supplier_name, customer_name, "
    "subtotal, tax, total, currency (ISO 4217 or literal symbol), and line_items "
    "[{description, quantity, unit_price, amount}]. "
    "NEVER invent, guess, or calculate missing values; return null if not literally present. "
    "Output strictly valid JSON with no markdown fences."
)


def load_extraction_prompt() -> str:
    for path in _PROMPT_CANDIDATES:
        if path.is_file():
            return path.read_text(encoding="utf-8")
    return _FALLBACK_SYSTEM_PROMPT


def _strip_json_fences(raw_text: str) -> str:
    text = raw_text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    # Fallback: isolate outermost {...}
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return text[start : end + 1]
    return text


def _safe_parse_json(raw_text: str) -> dict[str, Any] | None:
    cleaned = _strip_json_fences(raw_text)
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        logger.warning("LLM returned non-JSON payload; falling back safely to rules")
    return None


class BaseLLMProvider(ABC):
    mode: str = "rules_only"
    model_name: str | None = None

    @abstractmethod
    def extract_invoice(
        self,
        document_text: str,
        page_image_png: bytes | None = None,
    ) -> dict[str, Any] | None:
        """Return raw parsed JSON dict from LLM, or None in rules-only / error fallback."""


class RulesOnlyProvider(BaseLLMProvider):
    mode = "rules_only"
    model_name = None

    def extract_invoice(
        self,
        document_text: str,
        page_image_png: bytes | None = None,
    ) -> dict[str, Any] | None:
        return None


class GeminiProvider(BaseLLMProvider):
    """Google Gemini API free-tier multimodal/text provider via httpx (with 429 Retry-After backoff)."""

    mode = "gemini"

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-3.1-flash-lite",
        timeout_secs: float = 35.0,
        max_retries: int = 3,
        base_backoff_secs: float = 2.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._api_key = api_key
        self.model_name = model
        self._timeout = timeout_secs
        self._max_retries = max_retries
        self._base_backoff = base_backoff_secs
        self._transport = transport
        self._system_prompt = load_extraction_prompt()
        # Telemetry counters for cascade / rate-limit reporting
        self.calls_made: int = 0
        self.rate_limit_retries: int = 0

    def _compute_backoff(self, attempt: int, retry_after_header: str | None) -> float:
        if retry_after_header:
            try:
                parsed = float(retry_after_header.strip())
                if parsed > 0:
                    return min(30.0, parsed)
            except ValueError:
                pass
        return min(24.0, self._base_backoff * (2**attempt))

    def extract_invoice(
        self,
        document_text: str,
        page_image_png: bytes | None = None,
    ) -> dict[str, Any] | None:
        self.calls_made += 1
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model_name}:generateContent"
        parts: list[dict[str, Any]] = [
            {"text": (f"{self._system_prompt}\n\n--- DOCUMENT TEXT ---\n{document_text[:18000]}\n--- END DOCUMENT ---")}
        ]
        if page_image_png:
            parts.append(
                {
                    "inline_data": {
                        "mime_type": "image/png",
                        "data": base64.b64encode(page_image_png).decode("ascii"),
                    }
                }
            )

        payload = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "temperature": 0.0,
                "responseMimeType": "application/json",
            },
        }

        for attempt in range(self._max_retries + 1):
            try:
                with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
                    resp = client.post(
                        url,
                        params={"key": self._api_key},
                        json=payload,
                    )
                if resp.status_code == 429 or resp.status_code >= 500:
                    if attempt < self._max_retries:
                        if resp.status_code == 429:
                            self.rate_limit_retries += 1
                        wait_s = self._compute_backoff(attempt, resp.headers.get("Retry-After"))
                        logger.warning(
                            "Gemini API HTTP %s (attempt %d/%d); backing off %.2fs",
                            resp.status_code,
                            attempt + 1,
                            self._max_retries + 1,
                            wait_s,
                        )
                        if wait_s > 0:
                            time.sleep(wait_s)
                        continue
                    logger.warning("Gemini API returned HTTP %s after retries", resp.status_code)
                    return None
                resp.raise_for_status()
                body = resp.json()
                candidates = body.get("candidates") or []
                if not candidates:
                    return None
                text_parts = candidates[0].get("content", {}).get("parts", [])
                joined = "\n".join(p.get("text", "") for p in text_parts if isinstance(p, dict))
                return _safe_parse_json(joined)
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                if attempt < self._max_retries:
                    wait_s = self._compute_backoff(attempt, None)
                    if wait_s > 0:
                        time.sleep(wait_s)
                    continue
                logger.warning("Gemini extraction failed (%s); falling back to rules", type(exc).__name__)
                return None
        return None


class OllamaProvider(BaseLLMProvider):
    """Local Ollama zero-cost LLM provider."""

    mode = "ollama"

    def __init__(
        self,
        base_url: str,
        model: str = "qwen2.5:7b",
        timeout_secs: float = 45.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self.model_name = model
        self._timeout = timeout_secs
        self._transport = transport
        self._system_prompt = load_extraction_prompt()

    def extract_invoice(
        self,
        document_text: str,
        page_image_png: bytes | None = None,
    ) -> dict[str, Any] | None:
        user_msg: dict[str, Any] = {
            "role": "user",
            "content": f"Extract invoice fields from:\n\n{document_text[:18000]}",
        }
        if page_image_png:
            user_msg["images"] = [base64.b64encode(page_image_png).decode("ascii")]

        payload = {
            "model": self.model_name,
            "stream": False,
            "format": "json",
            "options": {"temperature": 0.0},
            "messages": [
                {"role": "system", "content": self._system_prompt},
                user_msg,
            ],
        }
        try:
            with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
                resp = client.post(f"{self._base_url}/api/chat", json=payload)
                resp.raise_for_status()
                content = resp.json().get("message", {}).get("content", "")
                return _safe_parse_json(content)
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            logger.warning("Ollama extraction failed (%s); falling back to rules", type(exc).__name__)
            return None


class OpenAICompatibleProvider(BaseLLMProvider):
    """Generic OpenAI-compatible chat-completions JSON provider."""

    mode = "openai_compatible"

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout_secs: float = 35.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self.model_name = model or "default"
        self._timeout = timeout_secs
        self._transport = transport
        self._system_prompt = load_extraction_prompt()

    def extract_invoice(
        self,
        document_text: str,
        page_image_png: bytes | None = None,
    ) -> dict[str, Any] | None:
        payload = {
            "model": self.model_name,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": self._system_prompt},
                {"role": "user", "content": f"Document text:\n\n{document_text[:18000]}"},
            ],
        }
        headers = {"Authorization": f"Bearer {self._api_key}"}
        try:
            with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
                resp = client.post(
                    f"{self._base_url}/chat/completions",
                    headers=headers,
                    json=payload,
                )
                resp.raise_for_status()
                choices = resp.json().get("choices") or []
                if not choices:
                    return None
                content = choices[0].get("message", {}).get("content", "")
                return _safe_parse_json(content)
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            logger.warning("OpenAI-compatible extraction failed (%s)", type(exc).__name__)
            return None


def get_llm_provider(settings: Settings | None = None, force_rules_only: bool = False) -> BaseLLMProvider:
    """Resolve the active zero-cost LLM provider from environment settings."""
    if force_rules_only:
        return RulesOnlyProvider()
    cfg = settings or get_settings()
    mode = cfg.active_extraction_mode
    if mode == "gemini":
        return GeminiProvider(api_key=cfg.gemini_api_key, model=cfg.gemini_model)
    if mode == "ollama":
        return OllamaProvider(base_url=cfg.ollama_base_url, model=cfg.ollama_model)
    if mode == "openai_compatible":
        return OpenAICompatibleProvider(
            base_url=cfg.openai_compat_base_url,
            api_key=cfg.openai_compat_api_key,
            model=cfg.openai_compat_model or "custom",
        )
    return RulesOnlyProvider()
