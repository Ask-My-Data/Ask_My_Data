"""Gemini adapter: `adapter` makes the HTTP call, `wire` converts the JSON, `errors` types the
failures."""

from askmydata.llm.gemini.adapter import API_URL, DEFAULT_MODEL, GeminiAdapter
from askmydata.llm.gemini.wire import build_request, parse_response

__all__ = ["API_URL", "DEFAULT_MODEL", "GeminiAdapter", "build_request", "parse_response"]
