"""Checks on the names and error messages that connectors show to the model."""

import re

from askmydata.connectors.base import ConnectorError

NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")
CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
RESERVED_SCHEMAS = frozenset({"main", "information_schema", "pg_catalog", "temp", "system"})
ABSOLUTE_PATH = re.compile(r"(?<![\w).])/(?:[^\s/'\"]+/)+[^\s'\"]*")


def checked_name(name: str, shown: str) -> str:
    if not NAME.fullmatch(name):
        raise ConnectorError(
            f"Invalid name in {shown}: use lowercase letters, digits and underscores"
        )
    return name


def without_paths(message: str) -> str:
    """Error messages are sent to the model: absolute paths would reveal the host."""
    return ABSOLUTE_PATH.sub("<path>", message)
