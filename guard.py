"""Checks every reply and log line. A leak is blocked and counted."""
import logging
import re
import traceback
from typing import Any

from mcp import MCPError
from pydantic_core import to_json

BLOCKED = "Blocked: this reply contained private card data."


class LeakGuard:
    def __init__(self, secrets: list[str]):
        self._secrets = [self._squash(s) for s in secrets if s]
        self.replies_checked = 0
        self.leaks_blocked = 0
        self.logs_redacted = 0
        # Counted by FrontDoor from the bytes really sent, not assumed to be zero.
        self.seen_by_ai = 0

    def protect(self, secrets: list[str]) -> None:
        """Start checking for more secrets, for example a card that was just added."""
        for s in (self._squash(s) for s in secrets if s):
            if s not in self._secrets:
                self._secrets.append(s)

    @staticmethod
    def _squash(text: str) -> str:
        # So "9123 4567-..." is caught as well as "91234567...".
        return re.sub(r"[\s\-]|\\[nrt]", "", text)

    def contains_secret(self, value: Any) -> bool:
        text = value if isinstance(value, str) else to_json(value, fallback=str).decode()
        return bool(self.find(text))

    def find(self, text: str) -> set[int]:
        """Which secrets appear in the text, as positions so the values stay private."""
        text = self._squash(text)
        return {i for i, s in enumerate(self._secrets) if s in text}

    async def __call__(self, ctx: Any, call_next: Any) -> Any:
        error = None
        try:
            result = await call_next(ctx)
        except Exception as e:
            error = e
            result = [str(e), getattr(e, "error", None)]
        self.replies_checked += 1
        if self.contains_secret(result):
            self.leaks_blocked += 1
            raise MCPError(code=-32603, message=BLOCKED) from None
        if error is not None:
            raise error
        return result

    def protect_logs(self) -> None:
        """Redact any log line or crash report that contains a secret, for every logger."""
        make_record = logging.getLogRecordFactory()

        def safe_record(*args: Any, **kwargs: Any) -> logging.LogRecord:
            record = make_record(*args, **kwargs)
            text = record.getMessage()
            if record.exc_info and record.exc_info[0]:
                text += "".join(traceback.format_exception(*record.exc_info))
            if self.contains_secret(text):
                self.logs_redacted += 1
                record.msg = "[log line hidden: it contained private card data]"
                record.args = None
                record.exc_info = record.exc_text = record.stack_info = None
            return record

        logging.setLogRecordFactory(safe_record)
