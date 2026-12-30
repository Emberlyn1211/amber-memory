#!/usr/bin/env python3
"""Read the active OpenClaw model config and call it directly."""

import asyncio
import json
import logging
import os
import ssl
from pathlib import Path
from typing import Any, Dict, Optional, Tuple


DEFAULT_OPENCLAW_CONFIG = Path.home() / ".openclaw" / "openclaw.json"
logger = logging.getLogger(__name__)


def load_openclaw_config(config_path: Optional[str] = None) -> Dict[str, Any]:
    path = Path(config_path or os.getenv("OPENCLAW_CONFIG_PATH", DEFAULT_OPENCLAW_CONFIG)).expanduser()
    return json.loads(path.read_text())


def resolve_primary_model_ref(config: Dict[str, Any]) -> str:
    primary = config.get("agents", {}).get("defaults", {}).get("model", {}).get("primary")
    if not primary:
        raise ValueError("OpenClaw config does not define agents.defaults.model.primary")
    return primary


def normalize_model_ref(config: Dict[str, Any], model_ref: Optional[str]) -> str:
    if not model_ref:
        return resolve_primary_model_ref(config)

    if "/" in model_ref:
        return model_ref

    providers = config.get("models", {}).get("providers", {})
    matches = []
    for provider_name, provider in providers.items():
        for model in provider.get("models", []):
            if model.get("id") == model_ref:
                matches.append(f"{provider_name}/{model_ref}")

    if not matches:
        raise ValueError(f"Model '{model_ref}' not found in OpenClaw config")

    primary = resolve_primary_model_ref(config)
    if primary in matches:
        return primary
    return matches[0]


def resolve_model_spec(config: Dict[str, Any], model_ref: Optional[str] = None) -> Tuple[str, Dict[str, Any], Dict[str, Any]]:
    resolved_ref = normalize_model_ref(config, model_ref)
    provider_name, model_id = resolved_ref.split("/", 1)

    providers = config.get("models", {}).get("providers", {})
    provider = providers.get(provider_name)
    if not provider:
        raise ValueError(f"Provider '{provider_name}' not found in OpenClaw config")

    for model in provider.get("models", []):
        if model.get("id") == model_id:
            return resolved_ref, provider, model

    raise ValueError(f"Model '{resolved_ref}' not found in OpenClaw config")


class OpenClawConfiguredLLM:
    """Async LLM client backed by the currently active OpenClaw provider config."""

    def __init__(
        self,
        config_path: Optional[str] = None,
        model_ref: Optional[str] = None,
        request_timeout: Optional[int] = None,
    ) -> None:
        self.config_path = str(Path(config_path).expanduser()) if config_path else None
        self.config = load_openclaw_config(self.config_path)
        self.model_ref, self.provider, self.model = resolve_model_spec(self.config, model_ref)
        self.request_timeout = int(
            request_timeout
            or os.getenv("OPENCLAW_REQUEST_TIMEOUT", "90")
        )
        self.max_retries = int(os.getenv("OPENCLAW_LLM_MAX_RETRIES", "2"))
        self.verify_ssl = os.getenv("OPENCLAW_SSL_VERIFY", "0").lower() not in {"0", "false", "no"}

    async def chat(self, prompt: str, system: str = "") -> str:
        last_error = None
        for attempt in range(self.max_retries + 1):
            try:
                api_kind = self.provider.get("api")
                if api_kind == "anthropic-messages":
                    return await self._call_anthropic_messages(prompt, system=system)
                if api_kind == "openai-completions":
                    return await self._call_openai_chat(prompt, system=system)
                raise ValueError(f"Unsupported provider api kind: {api_kind}")
            except Exception as exc:
                last_error = exc
                if attempt >= self.max_retries or not self._should_retry(exc):
                    raise
                delay = min(2 ** attempt, 5)
                logger.warning(
                    "LLM call failed for %s on attempt %s/%s: %s; retrying in %ss",
                    self.model_ref,
                    attempt + 1,
                    self.max_retries + 1,
                    exc,
                    delay,
                )
                await asyncio.sleep(delay)

        raise last_error

    def llm_fn(self):
        return self.chat

    def _connector(self):
        import aiohttp

        if self.verify_ssl:
            return None

        ssl_context = ssl.create_default_context()
        ssl_context.check_hostname = False
        ssl_context.verify_mode = ssl.CERT_NONE
        return aiohttp.TCPConnector(ssl=ssl_context)

    def _should_retry(self, exc: Exception) -> bool:
        message = str(exc).lower()
        non_retry_markers = (
            "expired_api_key_error",
            "auth_not_found",
            "invalid api key",
            "billing",
            "account overdue",
            "账号尚未完成激活",
            "unsupported provider",
        )
        if any(marker in message for marker in non_retry_markers):
            return False
        retry_markers = (
            "timed out",
            "timeout",
            "temporarily unavailable",
            "internal_server_error",
            "connection reset",
            "server disconnected",
            "502",
            "503",
            "504",
            "429",
        )
        return any(marker in message for marker in retry_markers)

    async def _call_anthropic_messages(self, prompt: str, system: str = "") -> str:
        import aiohttp

        base_url = (self.provider.get("baseUrl") or "").rstrip("/")
        if not base_url:
            raise ValueError(f"Provider baseUrl missing for {self.model_ref}")

        headers = dict(self.provider.get("headers") or {})
        headers.setdefault("Content-Type", "application/json")
        headers.setdefault("anthropic-version", "2023-06-01")

        api_key = self.provider.get("apiKey")
        if api_key:
            if self.provider.get("auth") == "api-key" or self.provider.get("authHeader") is False:
                headers.setdefault("x-api-key", api_key)
            else:
                headers.setdefault("Authorization", f"Bearer {api_key}")

        body: Dict[str, Any] = {
            "model": self.model["id"],
            "max_tokens": min(int(self.model.get("maxTokens", 4096)), 4096),
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.0,
        }
        if system:
            body["system"] = system

        connector = self._connector()
        timeout = aiohttp.ClientTimeout(total=self.request_timeout)
        try:
            async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
                async with session.post(
                    f"{base_url}/v1/messages",
                    headers=headers,
                    json=body,
                ) as resp:
                    text = await resp.text()
                    if resp.status != 200:
                        raise RuntimeError(
                            f"OpenClaw provider {self.model_ref} returned {resp.status}: {text[:800]}"
                        )
                    data = json.loads(text)
                    blocks = data.get("content", [])
                    texts = [block.get("text", "") for block in blocks if block.get("type") == "text"]
                    result = "\n".join(texts).strip()
                    if not result:
                        raise RuntimeError(
                            f"OpenClaw provider {self.model_ref} returned an empty text response"
                        )
                    return result
        except asyncio.TimeoutError as exc:
            raise RuntimeError(
                f"OpenClaw provider {self.model_ref} timed out after {self.request_timeout}s"
            ) from exc
        except aiohttp.ClientError as exc:
            raise RuntimeError(
                f"OpenClaw provider {self.model_ref} network error: {exc}"
            ) from exc

    async def _call_openai_chat(self, prompt: str, system: str = "") -> str:
        import aiohttp

        base_url = (self.provider.get("baseUrl") or "").rstrip("/")
        if not base_url:
            raise ValueError(f"Provider baseUrl missing for {self.model_ref}")

        headers = dict(self.provider.get("headers") or {})
        headers.setdefault("Content-Type", "application/json")

        api_key = self.provider.get("apiKey")
        if api_key:
            if self.provider.get("auth") == "api-key" or self.provider.get("authHeader") is False:
                headers.setdefault("x-api-key", api_key)
            else:
                headers.setdefault("Authorization", f"Bearer {api_key}")

        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        body = {
            "model": self.model["id"],
            "messages": messages,
            "temperature": 0.0,
        }

        connector = self._connector()
        timeout = aiohttp.ClientTimeout(total=self.request_timeout)
        try:
            async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
                async with session.post(
                    f"{base_url}/chat/completions",
                    headers=headers,
                    json=body,
                ) as resp:
                    text = await resp.text()
                    if resp.status != 200:
                        raise RuntimeError(
                            f"OpenClaw provider {self.model_ref} returned {resp.status}: {text[:800]}"
                        )
                    data = json.loads(text)
                    result = data["choices"][0]["message"]["content"].strip()
                    if not result:
                        raise RuntimeError(
                            f"OpenClaw provider {self.model_ref} returned an empty text response"
                        )
                    return result
        except asyncio.TimeoutError as exc:
            raise RuntimeError(
                f"OpenClaw provider {self.model_ref} timed out after {self.request_timeout}s"
            ) from exc
        except aiohttp.ClientError as exc:
            raise RuntimeError(
                f"OpenClaw provider {self.model_ref} network error: {exc}"
            ) from exc
