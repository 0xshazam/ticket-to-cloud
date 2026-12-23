"""Logs each decision and its reason."""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

from .log import event, mask


class DecisionLog:
    def __init__(self, logger: logging.Logger, log_dir: str = ""):
        self.logger = logger
        self.path = Path(log_dir) / "decisions.jsonl" if log_dir else None
        self.lock = threading.Lock()
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, ticket_id: int, decision, **extra) -> dict:
        record = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "ticket": ticket_id,
            "outcome": decision.outcome,
            "fields": decision.fields,
            "quotes": decision.quotes,
            "missing": decision.missing,
            "problems": decision.problems,
            "reason": decision.reason,
            "manipulation": decision.manipulation,
            "language": decision.language,
            "llm": decision.raw,
            **extra,
        }
        event(self.logger, "decision", **{k: v for k, v in record.items() if k not in ("ts", "llm")})
        if self.path:
            with self.lock, self.path.open("a", encoding="utf-8") as fh:
                fh.write(mask(json.dumps(record, ensure_ascii=False)) + "\n")
        return record
