"""Structured JSON logs, one line per event, with secrets masked."""

from __future__ import annotations

import json
import logging
import logging.handlers
from pathlib import Path
import sys
import time

_secrets: list[str] = []


def register_secrets(values: list[str]) -> None:
    """Every value given here is replaced by *** in every log line."""
    _secrets.extend(v for v in values if v and len(v) >= 6)


def mask(text: str) -> str:
    for secret in _secrets:
        text = text.replace(secret, "***")
    return text


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(record.created)),
            "level": record.levelname.lower(),
            "event": record.getMessage(),
        }
        line.update(getattr(record, "fields", {}))
        if record.exc_info:
            line["exc"] = self.formatException(record.exc_info)
        return mask(json.dumps(line, ensure_ascii=False, default=str))


def setup(level: str = "INFO", log_dir: str = "") -> logging.Logger:
    """Logs to the screen and to a file, secrets masked."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    handlers: list[logging.Handler] = [handler]
    if log_dir:
        Path(log_dir).mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(Path(log_dir) / "agent.log", maxBytes=5_000_000,
                                                            backupCount=3, encoding="utf-8")
        file_handler.setFormatter(JsonFormatter())
        handlers.append(file_handler)
    root = logging.getLogger("hsagent")
    root.handlers[:] = handlers
    root.setLevel(level)
    root.propagate = False
    return root


def event(logger: logging.Logger, name: str, level: int = logging.INFO, **fields) -> None:
    logger.log(level, name, extra={"fields": fields})
