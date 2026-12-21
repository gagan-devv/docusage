import asyncio
import json
import logging
import os
import re
from typing import Any, Dict, List, Optional

import httpx
from huggingface_hub import InferenceClient

from src.backend.app.config import settings
from src.backend.app.services.circuit_breaker import (
    CircuitOpenError,
    get_circuit_breaker,
    is_rate_limit_exceeded_error,
)
from src.backend.app.services.provider_manager import (
    get_active_setting,
    get_platform_api_key,
    is_safe_ollama_url,
)
from src.backend.app.services.rate_limiter import (
    FundingMode,
    RateLimitContext,
    RateLimitExceededError,
    rate_limiter,
    resolve_funding_mode,
)
from src.backend.app.utils.db import get_db_connection, release_db_connection
from src.backend.app.utils.security import decrypt_api_key

logger = logging.getLogger("docusage.llm")

FALLBACK_MODELS = [
    "meta-llama/Llama-3.1-8B-Instruct",
    "meta-llama/Llama-3.3-70B-Instruct",
    "Qwen/Qwen2.5-72B-Instruct",
]

JSON_SYSTEM_SUFFIX = (
    "\n\nIMPORTANT: You must respond ONLY with a valid JSON object matching the "
    "requested schema. Do not include markdown preamble."
)


class LLMUnavailableError(RuntimeError):
    """Raised when no LLM provider is configured or the provider is unreachable."""


class ProviderNotConfiguredError(LLMUnavailableError):
    """Raised when the active LLM provider is unconfigured or missing required credentials."""


class LLMResponseError(RuntimeError):
    """Raised when the LLM returns an empty or non-JSON response."""


def _get_active_decrypted_api_key(org_id: Optional[str] = None) -> str:
    """Fetch and decrypt the API key for the active user_settings row scoped by org_id."""
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        if org_id:
            cursor.execute(
                "SELECT encrypted_api_key FROM user_settings WHERE org_id = %s AND is_active = TRUE LIMIT 1",
                (str(org_id),),
            )
        else:
            cursor.execute(
                "SELECT encrypted_api_key FROM user_settings WHERE org_id IS NULL AND is_active = TRUE LIMIT 1"
            )
        row = cursor.fetchone()
        cursor.close()
        if not row or not row[0]:
            return ""
        return decrypt_api_key(row[0])
    except Exception as exc:
        logger.warning("Failed to read active provider API key: %s", exc)
        raise LLMUnavailableError(f"Failed to load active provider API key: {exc}") from exc
    finally:
        if conn is not None:
            release_db_connection(conn)


class HFInferenceService:
    def __init__(self, token: Optional[str] = None, default_model: Optional[str] = None):
        self.token = token or settings.hf_token or os.environ.get("HF_TOKEN", "")
        self.default_model = (
            default_model
            or settings.hf_model_name
            or "meta-llama/Llama-3.1-8B-Instruct"
        )
        self._client: Optional[InferenceClient] = None
        if self.token:
            try:
                self._client = InferenceClient(token=self.token, timeout=30.0)
            except Exception as e:
                logger.warning(f"Failed to initialize HF InferenceClient: {e}")

    @property
    def client(self) -> Optional[InferenceClient]:
        token = self.token or get_platform_api_key("local")
        if self._client is None and token:
            try:
                self._client = InferenceClient(token=token, timeout=30.0)
            except Exception as e:
                logger.warning(f"Failed to initialize HF InferenceClient: {e}")
        return self._client

    def _extract_json(self, raw_text: str) -> Dict[str, Any]:
        """Extract and parse a valid JSON object (dict) from LLM output."""
        if not isinstance(raw_text, str) or not raw_text.strip():
            raise LLMResponseError("Non-JSON response")

        text = raw_text.strip()
        candidates: List[str] = []

        fence_match = re.search(
            r"```(?:json)?\s*([\s\S]*?)\s*```", text, re.DOTALL | re.IGNORECASE
        )
        if fence_match:
            candidates.append(fence_match.group(1).strip())

        first_brace = text.find("{")
        last_brace = text.rfind("}")
        if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
            candidates.append(text[first_brace : last_brace + 1])

        candidates.append(text)
        candidates.append(re.sub(r",\s*([\]}])", r"\1", text))

        for candidate in candidates:
            try:
                parsed = json.loads(candidate)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                return parsed

        raise LLMResponseError("Non-JSON response")

    def _resolve_http_api_key(
        self,
        provider: str,
        active_setting: Dict[str, Any],
        org_id: Optional[str] = None,
    ) -> str:
        """Resolve workspace BYOK key or server-side platform env key for HTTP providers."""
        api_key = str(active_setting.get("api_key") or "").strip()
        if not api_key and active_setting.get("has_api_key") is not False:
            api_key = _get_active_decrypted_api_key(org_id=org_id).strip()
        if not api_key and resolve_funding_mode(active_setting) == FundingMode.PLATFORM:
            api_key = get_platform_api_key(provider)
        return api_key

    async def _invoke_http_provider(
        self,
        provider: str,
        model: str,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int,
        temperature: float,
        active_setting: Dict[str, Any],
        org_id: Optional[str] = None,
    ) -> str:
        """Invoke configured HTTP-based LLM provider and return raw text content."""
        full_system = f"{system_prompt}{JSON_SYSTEM_SUFFIX}"

        if provider == "openai":
            api_key = self._resolve_http_api_key(provider, active_setting, org_id=org_id)
            if not api_key:
                raise ProviderNotConfiguredError("OpenAI API key is not configured.")
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(
                    "https://api.openai.com/v1/chat/completions",
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": model,
                        "messages": [
                            {"role": "system", "content": full_system},
                            {"role": "user", "content": user_prompt},
                        ],
                        "max_tokens": max_tokens,
                        "temperature": temperature,
                    },
                )
                resp.raise_for_status()
                data = resp.json()
                return data["choices"][0]["message"]["content"]

        if provider == "anthropic":
            api_key = self._resolve_http_api_key(provider, active_setting, org_id=org_id)
            if not api_key:
                raise ProviderNotConfiguredError("Anthropic API key is not configured.")
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(
                    "https://api.anthropic.com/v1/messages",
                    headers={
                        "x-api-key": api_key,
                        "anthropic-version": "2023-06-01",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": model,
                        "system": full_system,
                        "messages": [{"role": "user", "content": user_prompt}],
                        "max_tokens": max_tokens,
                        "temperature": temperature,
                    },
                )
                resp.raise_for_status()
                data = resp.json()
                return data["content"][0]["text"]

        if provider == "gemini":
            api_key = self._resolve_http_api_key(provider, active_setting, org_id=org_id)
            if not api_key:
                raise ProviderNotConfiguredError("Gemini API key is not configured.")
            normalized_model = re.sub(r"^(?:models/)+", "", (model or "").strip())
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{normalized_model}:generateContent"
            )
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(
                    url,
                    headers={
                        "x-goog-api-key": api_key,
                        "Content-Type": "application/json",
                    },
                    json={
                        "system_instruction": {"parts": [{"text": full_system}]},
                        "contents": [{"parts": [{"text": user_prompt}]}],
                        "generationConfig": {
                            "temperature": temperature,
                            "maxOutputTokens": max_tokens,
                            "responseMimeType": "application/json",
                        },
                    },
                )
                resp.raise_for_status()
                data = resp.json()
                return data["candidates"][0]["content"]["parts"][0]["text"]

        if provider == "ollama":
            base_url = (
                active_setting.get("ollama_base_url")
                or settings.ollama_base_url
                or ""
            ).strip()
            if not base_url or not is_safe_ollama_url(base_url):
                raise ProviderNotConfiguredError(
                    "Ollama base URL is missing or disallowed."
                )
            url = f"{base_url.rstrip('/')}/api/chat"
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(
                    url,
                    headers={"Content-Type": "application/json"},
                    json={
                        "model": model,
                        "messages": [
                            {"role": "system", "content": full_system},
                            {"role": "user", "content": user_prompt},
                        ],
                        "stream": False,
                        "format": "json",
                        "options": {
                            "temperature": temperature,
                            "num_predict": max_tokens,
                        },
                    },
                )
                resp.raise_for_status()
                data = resp.json()
                return data["message"]["content"]

        raise ProviderNotConfiguredError(f"Unsupported LLM provider: {provider}")

    async def _invoke_hf_provider(
        self,
        system_prompt: str,
        user_prompt: str,
        model: Optional[str],
        max_tokens: int,
        temperature: float,
    ) -> Dict[str, Any]:
        """Invoke HuggingFace InferenceClient with retries and fail closed on error."""
        if not self.client:
            raise ProviderNotConfiguredError(
                "No LLM provider credentials configured (HF_TOKEN missing)."
            )

        target_models = (
            [model]
            if model
            else [
                "meta-llama/Llama-3.3-70B-Instruct",
                "Qwen/Qwen2.5-72B-Instruct",
                "meta-llama/Llama-3.1-8B-Instruct",
            ]
        )

        last_error: Optional[Exception] = None
        breaker = get_circuit_breaker("llm")
        for current_model in target_models:
            try:
                logger.info("Invoking HF LLM (%s)", current_model)
                messages = [
                    {
                        "role": "system",
                        "content": f"{system_prompt}{JSON_SYSTEM_SUFFIX}",
                    },
                    {"role": "user", "content": user_prompt},
                ]
                response = breaker.call(
                    self.client.chat_completion,
                    messages=messages,
                    model=current_model,
                    max_tokens=max_tokens,
                    temperature=temperature,
                )
                raw_content = response.choices[0].message.content
                if not raw_content:
                    raise LLMResponseError("Non-JSON response")
                return self._extract_json(raw_content)
            except (CircuitOpenError, LLMResponseError, RateLimitExceededError):
                raise
            except Exception as exc:
                if is_rate_limit_exceeded_error(exc):
                    raise
                last_error = exc
                logger.warning(
                    "HF LLM error on model %s: %s",
                    current_model,
                    exc,
                )

        raise LLMUnavailableError(
            f"All HF LLM inference attempts failed: {last_error}"
        )

    async def generate_json(
        self,
        system_prompt: str,
        user_prompt: str,
        model: Optional[str] = None,
        max_tokens: int = 1500,
        temperature: float = 0.1,
        org_id: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Generate structured JSON response from the active LLM provider, failing closed."""
        try:
            active_setting = await get_active_setting(org_id=org_id)
        except Exception as exc:
            logger.warning("Failed to load active provider setting: %s", exc)
            raise LLMUnavailableError(f"Failed to load active provider setting: {exc}") from exc

        provider = str(active_setting.get("provider") or "local").strip().lower()
        funding_mode = resolve_funding_mode(active_setting)
        target_model = model or active_setting.get("selected_llm") or self.default_model

        logger.info(
            "Invoking LLM provider",
            extra={
                "provider": provider,
                "model": target_model,
                "funding_mode": funding_mode.value,
                "org_id": org_id,
                "user_id": user_id,
            },
        )

        rl_ctx = RateLimitContext(
            funding_mode=funding_mode,
            workspace_id=org_id,
            user_id=user_id,
            provider=provider,
        )
        rate_limiter.check_and_consume_request(rl_ctx)

        if provider in ("openai", "anthropic", "gemini", "ollama"):
            target_model = model or active_setting.get("selected_llm") or self.default_model
            breaker = get_circuit_breaker("llm")

            async def _invoke_and_parse() -> Dict[str, Any]:
                raw_content = await self._invoke_http_provider(
                    provider=provider,
                    model=target_model,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    active_setting=active_setting,
                    org_id=org_id,
                )
                parsed = self._extract_json(raw_content)
                estimated_tokens = max(
                    1,
                    (len(system_prompt) + len(user_prompt) + len(raw_content)) // 4,
                )
                rate_limiter.record_token_usage(rl_ctx, tokens=estimated_tokens)
                return parsed

            async with rate_limiter.provider_slot(rl_ctx):
                try:
                    return await breaker.acall(_invoke_and_parse)
                except (CircuitOpenError, LLMUnavailableError, LLMResponseError, RateLimitExceededError):
                    raise
                except Exception as exc:
                    if is_rate_limit_exceeded_error(exc):
                        raise
                    raise LLMUnavailableError(
                        f"LLM provider '{provider}' failed after retries: {exc}"
                    ) from exc

        if provider == "local":
            async with rate_limiter.provider_slot(rl_ctx):
                result = await self._invoke_hf_provider(
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    model=model,
                    max_tokens=max_tokens,
                    temperature=temperature,
                )
                estimated_tokens = max(
                    1,
                    (len(system_prompt) + len(user_prompt) + len(json.dumps(result))) // 4,
                )
                rate_limiter.record_token_usage(rl_ctx, tokens=estimated_tokens)
                return result

        raise ProviderNotConfiguredError(f"Unsupported LLM provider: {provider}")


# Global singleton instance
hf_service = HFInferenceService()
