"""Incident tickets opened and closed by the agent: one per problem, never one per alert."""

from __future__ import annotations

import html
import logging
import threading
import time
from datetime import datetime

from .log import event

TAG = "incident"
KEY = "incident-of:"         # one open incident per key, e.g. incident-of:app_down-195
SEVERITY = "severity:"

KINDS = {   # kind: (severity, title, runbook anchor)
    "app_down": (2, "App down after 2 automatic repairs", "app-down"),
    "deploy_failed": (3, "Deployment failed twice", "deployment-failed"),
    "destroy_failed": (2, "Deletion failed 3 times, its VM slot stays reserved", "deletion-failed"),
    "llm_down": (2, "LLM unavailable, the agent reads requests with simple rules", "llm-down"),
}


def _age_s(iso: str) -> int:
    try:
        return max(0, int(time.time() - datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()))
    except (ValueError, AttributeError):
        return 0


def _duration(seconds: int) -> str:
    minutes = round(seconds / 60)
    return f"{minutes} min" if minutes < 120 else f"{seconds / 3600:.1f} h"


class Incidents:
    """Open incidents are found again in Boards after a restart: tag incident-of:<key>, created by the agent."""

    def __init__(self, boards, logger: logging.Logger, runbook: str = ""):
        self.boards, self.logger, self.runbook = boards, logger, runbook
        self.lock = threading.Lock()

    def open_ones(self) -> dict[str, object]:
        """key -> ticket. Only the agent's own: a fake incident must not hide a real problem."""
        me = self.boards.whoami()
        found = {}
        for tid in self.boards.find_open_incidents():
            ticket = self.boards.get(tid)
            key = ticket.tag_value(KEY)
            if key and ticket.created_by == me and not ticket.closed:
                found[key] = ticket
        return found

    def all_of(self, key: str) -> list:
        """Every incident the agent made for this key, open or closed, oldest first."""
        me = self.boards.whoami()
        found = [self.boards.get(tid) for tid in self.boards.find_with_tag(KEY + key)]
        return sorted((t for t in found if t.created_by == me and TAG in t.tags), key=lambda t: t.id)

    def open(self, kind: str, subject: str, details: str, ticket_id: int | None = None) -> int | None:
        severity, title, anchor = KINDS[kind]
        key = f"{kind}-{subject}" if subject else kind
        with self.lock:
            existing = self.open_ones().get(key)
            if existing:
                return existing.id
            link = f"<a href=\"{html.escape(self.runbook)}{anchor}\">{anchor}</a>" if self.runbook else f"docs/runbooks.md, {anchor}"
            about = f" (ticket #{ticket_id})" if ticket_id else ""
            body = (f"<p><b>{html.escape(title)}</b>{html.escape(about)}</p><p>{html.escape(details)}</p>"
                    f"<p>Severity {severity}. Runbook: {link}</p>"
                    "<p>Opened by the agent. It closes this ticket with the duration when the problem ends.</p>")
            tid = self.boards.create_issue(f"[incident sev{severity}] {title}{about}", body,
                                           [TAG, KEY + key, f"{SEVERITY}{severity}"])
        event(self.logger, "incident.opened", logging.ERROR, incident=tid, kind=kind, key=key, severity=severity,
              ticket=ticket_id)
        return tid

    def resolve(self, ticket, why: str) -> None:
        took = _age_s(ticket.created)
        self.boards.add_comment(ticket.id, f"<p>Resolved after {_duration(took)}: {html.escape(why)}</p>")
        self.boards.close_item(ticket.id)
        event(self.logger, "incident.closed", incident=ticket.id, key=ticket.tag_value(KEY), duration_s=took)
