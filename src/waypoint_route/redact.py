"""Redaction of secrets (token, Places key, VIN) from any printed text."""

from __future__ import annotations

import logging

REDACTED = "[REDACTED]"
REDACTED_VIN = "[REDACTED-VIN]"


class Redactor:
    """Replaces every registered secret value with a placeholder."""

    def __init__(self) -> None:
        self._secrets: list[tuple[str, str]] = []

    def add(self, value: str | None, placeholder: str = REDACTED) -> None:
        if value and len(value) >= 4:
            self._secrets.append((value, placeholder))
            # Longest first so a secret that contains another is fully hidden.
            self._secrets.sort(key=lambda item: len(item[0]), reverse=True)

    def add_vin(self, vin: str | None) -> None:
        if vin:
            self.add(vin, REDACTED_VIN)
            self.add(vin.lower(), REDACTED_VIN)

    def __call__(self, text: object) -> str:
        out = str(text)
        for value, placeholder in self._secrets:
            out = out.replace(value, placeholder)
        return out


class RedactingFilter(logging.Filter):
    """Logging filter that renders the message and redacts secrets from it."""

    def __init__(self, redactor: Redactor) -> None:
        super().__init__()
        self._redactor = redactor

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = self._redactor(record.getMessage())
        record.args = None
        return True
