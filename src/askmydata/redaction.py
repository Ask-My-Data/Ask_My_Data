"""Masks secrets in data before it leaves the process (traces, #10; logs, #37).

A safety net, not a barrier: tools must never see secrets in the first place.
"""

import re
from collections.abc import Mapping

from pydantic import JsonValue

REDACTED = "[REDACTED]"
MIN_SECRET_LENGTH = 6
MAX_NAME_PREFIX = 40

SENSITIVE_WORDS = r"password|passwd|passphrase|pwd|secret|token|api[_-]?key|credentials?"
SECRET_ENV_NAME = re.compile(rf"KEY|{SENSITIVE_WORDS}", re.IGNORECASE)
SECRET_FIELD_NAME = re.compile(rf"({SENSITIVE_WORDS})($|[_-])", re.IGNORECASE)
SECRET_PATTERNS = [
    (re.compile(r"AIza[0-9A-Za-z_\-]{35}"), REDACTED),
    (re.compile(r"(?<=://)([^/\s:@]+):\S+@"), rf"\1:{REDACTED}@"),
    (
        re.compile(
            rf"(?<![A-Za-z0-9_-])([A-Za-z0-9_-]{{0,{MAX_NAME_PREFIX}}}(?:{SENSITIVE_WORDS})"
            r"[\"']?\s*[=:]\s*)(?:\"[^\"]*\"|'[^']*'|\S+)",
            re.IGNORECASE,
        ),
        rf"\1{REDACTED}",
    ),
    (re.compile(r"\b(bearer\s+)[A-Za-z0-9._~+/=-]+", re.IGNORECASE), rf"\1{REDACTED}"),
]


def secret_values(environ: Mapping[str, str]) -> list[str]:
    """Values of environment variables named like secrets, longest first."""
    values = {
        value
        for name, value in environ.items()
        if SECRET_ENV_NAME.search(name) and len(value) >= MIN_SECRET_LENGTH
    }
    return sorted(values, key=len, reverse=True)


def redact(value: JsonValue, secrets: list[str]) -> JsonValue:
    """Copy of `value` where known secret values, credentials and secret fields are masked."""
    if isinstance(value, str):
        return redact_text(value, secrets)
    if isinstance(value, list):
        return [redact(item, secrets) for item in value]
    if isinstance(value, dict):
        return {
            redact_text(key, secrets): REDACTED
            if SECRET_FIELD_NAME.search(key) and item is not None
            else redact(item, secrets)
            for key, item in value.items()
        }
    return value


def redact_text(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        text = text.replace(secret, REDACTED)
    for pattern, replacement in SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text
