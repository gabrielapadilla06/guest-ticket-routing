"""Calling the language model through OpenRouter.

Every model call in the project goes through `OpenRouterClient.chat`: the
triage, rebooking, refund and safety agents, and the check `issue_refund` runs
on the guest's message.

* The model is `qwen/qwen4-35b-a3b`. `GTR_OPENROUTER_MODEL` overrides it.
* The API key is `OPENROUTER_API_KEY`, read from the environment or, if it is
  not set there, from `.env.local` in the project folder (`GTR_ENV_FILE`
  points somewhere else).
* Requests only go to providers that keep no data (zero data retention) and
  that support every parameter in the request, such as the JSON schema.
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2
from dotenv import dotenv_values

from .config import PROJECT_ROOT

API_URL = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "qwen/qwen4-35b-a3b"
ENV_FILENAME = ".env.local"
KEY_NAME = "OPENROUTER_API_KEY"

#: Only zero-data-retention providers that support every parameter we send.
PROVIDER_PREFERENCES = {"zdr": True, "require_parameters": True}

#: Worth another try: rate limits, timeouts and provider outages.
RETRY_STATUSES = {408, 429, 500, 502, 503, 504}


class OpenRouterError(Exception):
    """The model could not be reached or did not answer."""


def model_name() -> str:
    return os.environ.get("GTR_OPENROUTER_MODEL", "").strip() or DEFAULT_MODEL


def env_file() -> Path:
    return Path(os.environ.get("GTR_ENV_FILE", PROJECT_ROOT / ENV_FILENAME))


def load_api_key(path: Path | None = None) -> str | None:
    """The OpenRouter key from the environment, or else from `.env.local`."""
    key = os.environ.get(KEY_NAME, "").strip()
    if key:
        return key
    path = path or env_file()
    if not path.is_file():
        return None
    value = dotenv_values(path).get(KEY_NAME)
    return value.strip() if value and value.strip() else None


@dataclass
class Reply:
    message: dict[str, Any]
    finish_reason: str | None
    provider: str | None = None
    cost: float = 0.0
    usage: dict[str, Any] = field(default_factory=dict)


class OpenRouterClient:
    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
        attempts: int = 3,
        retry_wait: float = 2.0,
        timeout: float = 120.0,
    ) -> None:
        self._api_key = api_key
        self.model = model or model_name()
        self._transport = transport
        self._attempts = max(1, attempts)
        self._retry_wait = retry_wait
        self._timeout = timeout

    def has_key(self) -> bool:
        return bool(self._api_key or load_api_key())

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        response_format: dict[str, Any] | None = None,
        max_tokens: int = 8192,
    ) -> Reply:
        key = self._api_key or load_api_key()
        if not key:
            raise OpenRouterError(f"No OpenRouter API key: set {KEY_NAME} in {ENV_FILENAME}.")
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "provider": PROVIDER_PREFERENCES,
        }
        if tools:
            body["tools"] = tools
        if response_format:
            body["response_format"] = response_format
        headers = {"Authorization": f"Bearer {key}"}

        problem = "no answer"
        for attempt in range(self._attempts):
            if attempt:
                await asyncio.sleep(self._retry_wait * attempt)
            try:
                async with httpx2.AsyncClient(
                    base_url=API_URL, timeout=self._timeout, transport=self._transport
                ) as client:
                    response = await client.post("/chat/completions", json=body, headers=headers)
            except httpx2.RequestError as exc:
                problem = f"could not reach OpenRouter ({type(exc).__name__})"
                continue
            if response.status_code in RETRY_STATUSES:
                problem = f"OpenRouter error {response.status_code}: {_error_text(response)}"
                continue
            if response.status_code != 200:
                raise OpenRouterError(
                    f"OpenRouter error {response.status_code}: {_error_text(response)}"
                )
            try:
                data = response.json()
            except ValueError:
                problem = "OpenRouter sent an answer that is not JSON"
                continue
            choices = data.get("choices") or []
            if data.get("error") or not choices or choices[0].get("error"):
                error = data.get("error") or (choices[0].get("error") if choices else None)
                problem = f"OpenRouter error: {_message_of(error) or 'no choices in the answer'}"
                continue
            choice = choices[0]
            usage = data.get("usage") or {}
            return Reply(
                message=choice.get("message") or {},
                finish_reason=choice.get("finish_reason"),
                provider=data.get("provider"),
                cost=float(usage.get("cost") or 0.0),
                usage=usage,
            )
        raise OpenRouterError(problem)


def _message_of(error: Any) -> str:
    if isinstance(error, dict):
        return str(error.get("message") or error.get("code") or "")
    return str(error or "")


def _error_text(response: httpx2.Response) -> str:
    try:
        return _message_of(response.json().get("error")) or response.reason_phrase
    except ValueError:
        return response.reason_phrase
