"""`GeminiAdapter`: calls the Gemini Interactions API over HTTP."""

import os
from collections.abc import Sequence

import httpx
from pydantic import ValidationError

from askmydata.harness.models import Message, ToolSpec
from askmydata.llm.base import LLMConfigError, LLMResponse, LLMResponseError, LLMUnavailableError
from askmydata.llm.gemini.errors import describe, error_message, http_error_type
from askmydata.llm.gemini.wire import build_request, parse_response

API_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
DEFAULT_MODEL = "gemini-3.5-flash-lite"


class GeminiAdapter:
    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_MODEL,
        client: httpx.AsyncClient | None = None,
        timeout: float = 60.0,
    ) -> None:
        # httpx includes invalid header values in its errors, which would expose the key.
        api_key = api_key.strip()
        if not api_key or not api_key.isascii() or not api_key.isprintable():
            raise LLMConfigError("The Gemini API key is empty or contains invalid characters")
        self._api_key = api_key
        self.model = model
        self._client = client or httpx.AsyncClient(timeout=timeout)

    @classmethod
    def from_env(cls) -> "GeminiAdapter":
        api_key = os.environ.get("GEMINI_API_KEY")
        if not api_key:
            raise LLMConfigError("GEMINI_API_KEY is not set")
        return cls(api_key, os.environ.get("GEMINI_MODEL", DEFAULT_MODEL))

    async def complete(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> LLMResponse:
        body = build_request(self.model, messages, tools)
        try:
            response = await self._client.post(
                API_URL, json=body, headers={"x-goog-api-key": self._api_key}
            )
        except httpx.HTTPError as error:
            raise LLMUnavailableError(f"Gemini request failed: {type(error).__name__}") from error
        if response.status_code != httpx.codes.OK:
            error_type = http_error_type(response.status_code)
            raise error_type(
                f"Gemini returned HTTP {response.status_code}: {error_message(response)}"
            )
        try:
            return parse_response(response.json(), self.model)
        except (KeyError, TypeError, ValueError, ValidationError) as error:
            raise LLMResponseError(f"Malformed Gemini response: {describe(error)}") from error

    async def aclose(self) -> None:
        await self._client.aclose()
