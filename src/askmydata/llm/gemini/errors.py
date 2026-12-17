"""Error types and messages of the Gemini adapter. Raw bodies are never quoted."""

import httpx
from pydantic import ValidationError

from askmydata.llm.base import LLMConfigError, LLMError, LLMUnavailableError

MAX_MESSAGE = 200


def http_error_type(status: int) -> type[LLMError]:
    """Overload and server errors can pass on a new call; a refused key or model cannot."""
    if status == httpx.codes.TOO_MANY_REQUESTS or status >= httpx.codes.INTERNAL_SERVER_ERROR:
        return LLMUnavailableError
    if status in (httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN, httpx.codes.NOT_FOUND):
        return LLMConfigError
    return LLMError


def error_message(response: httpx.Response) -> str:
    """The API's own error message, shortened. The raw body is never quoted: it may echo data."""
    try:
        return str(response.json()["error"]["message"])[:MAX_MESSAGE]
    except (ValueError, KeyError, TypeError):
        return "no error message"


def describe(error: Exception) -> str:
    """Where the response is malformed, without quoting it: it may contain data."""
    if isinstance(error, ValidationError):
        return "; ".join(
            f"{'.'.join(map(str, item['loc']))}: {item['type']}"
            for item in error.errors(include_input=False, include_url=False)
        )[:MAX_MESSAGE]
    if isinstance(error, KeyError):
        return f"missing field {str(error)[:MAX_MESSAGE]}"
    return type(error).__name__
