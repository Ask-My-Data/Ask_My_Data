"""Application logs, with secrets masked by the same rules as traces (`askmydata.redaction`).

Drivers log their own errors (psycopg_pool logs failed connections), so masking is done on the
handler: it covers every logger, warnings, and the traceback as well as the message.
"""

import logging
import os
from collections.abc import Mapping
from typing import TextIO, override

from askmydata.redaction import redact_text, secret_values

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


class RedactingFormatter(logging.Formatter):
    def __init__(self, secrets: list[str]) -> None:
        super().__init__(LOG_FORMAT)
        self._secrets = secrets

    def format(self, record: logging.LogRecord) -> str:
        return redact_text(super().format(record), self._secrets)


class RedactingHandler(logging.StreamHandler[TextIO]):
    @override
    def handleError(self, record: logging.LogRecord) -> None:
        """The default prints the raw arguments of a message that cannot be formatted."""
        self.stream.write(f"{record.name}: a log message could not be formatted\n")


def configure_logging(environ: Mapping[str, str] | None = None) -> None:
    handler = RedactingHandler()
    handler.setFormatter(
        RedactingFormatter(secret_values(os.environ if environ is None else environ))
    )
    logging.basicConfig(level=logging.WARNING, handlers=[handler], force=True)
    logging.captureWarnings(True)
