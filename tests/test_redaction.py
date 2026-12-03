import time

import pytest
from pydantic import JsonValue

from askmydata.redaction import REDACTED, redact, redact_text, secret_values

ENVIRON = {
    "GEMINI_API_KEY": "gemini-key-value",
    "POSTGRES_READER_PASSWORD": "reader-pass",
    "PGPASSWORD": "reader-pass",
    "SHORT_TOKEN": "abc",
    "HOME": "/home/someone",
}


def masked(text: str) -> str:
    return redact_text(text, secret_values(ENVIRON))


def test_secret_values_come_from_secret_named_variables() -> None:
    assert secret_values(ENVIRON) == ["gemini-key-value", "reader-pass"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("value gemini-key-value!", f"value {REDACTED}!"),
        ("mdp reader-pass ok", f"mdp {REDACTED} ok"),
        ("AIza" + "A" * 35, REDACTED),
        ("postgresql://reader:pw@db:5432/x", f"postgresql://reader:{REDACTED}@db:5432/x"),
        ("postgresql://reader:p@s/s@db/x", f"postgresql://reader:{REDACTED}@db/x"),
        ("password=hunter2 user=bob", f"password={REDACTED} user=bob"),
        ("DB_PASSWORD=hunter2", f"DB_PASSWORD={REDACTED}"),
        ("PGPASSWORD=hunter2", f"PGPASSWORD={REDACTED}"),
        ("GEMINI_API_KEY=abc123", f"GEMINI_API_KEY={REDACTED}"),
        ("x-goog-api-key: abc123", f"x-goog-api-key: {REDACTED}"),
        ("passphrase=abc123", f"passphrase={REDACTED}"),
        (
            '{"password": "my secret pw", "user": "bob"}',
            f'{{"password": {REDACTED}, "user": "bob"}}',
        ),
        ("password='my secret pw' next", f"password={REDACTED} next"),
        ("Authorization: Bearer abc.def", f"Authorization: Bearer {REDACTED}"),
        ("SELECT password_hash FROM users", "SELECT password_hash FROM users"),
        ("input_tokens: 5", "input_tokens: 5"),
        ("/home/someone and abc", "/home/someone and abc"),
    ],
)
def test_text(text: str, expected: str) -> None:
    assert masked(text) == expected


def test_nested_values_secret_fields_and_keys() -> None:
    value: JsonValue = {
        "rows": [["alice", "reader-pass"], [1, 2.5, None, True]],
        "password": "plain",
        "db_password": 123456,
        "api_key": ["a", "b"],
        "token": None,
        "input_tokens": 3,
        "primary_key": "kept",
        "reader-pass": 1,
    }

    assert redact(value, secret_values(ENVIRON)) == {
        "rows": [["alice", REDACTED], [1, 2.5, None, True]],
        "password": REDACTED,
        "db_password": REDACTED,
        "api_key": REDACTED,
        "token": None,
        "input_tokens": 3,
        "primary_key": "kept",
        REDACTED: 1,
    }


@pytest.mark.parametrize("text", ["_a" * 500_000, "a" * 1_000_000, "password" * 100_000])
def test_large_inputs_stay_fast(text: str) -> None:
    start = time.perf_counter()

    masked(text)

    assert time.perf_counter() - start < 1
