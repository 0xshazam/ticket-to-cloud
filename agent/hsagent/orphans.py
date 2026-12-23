"""Finds resources without an open ticket."""

from __future__ import annotations

import json

PLATFORM = "platform"   # shared resources of the team (Key Vault, storage, runner network): never an orphan


def load(text: str) -> list[dict]:
    data = json.loads(text)
    return data.get("value", []) if isinstance(data, dict) else data


def find_orphans(resources: list[dict], owners: dict[str, int]) -> list[dict]:
    """owners: app name -> ticket that owns it. Returns one line per resource nobody owns."""
    found = []
    for r in resources:
        tags = r.get("tags") or {}
        app, ticket = tags.get("app", ""), str(tags.get("ticket", ""))
        if app == PLATFORM:
            continue
        if not app:
            reason = "no app tag"
        elif app not in owners:
            reason = "no open ticket owns this app"
        elif ticket and ticket != str(owners[app]):
            reason = f"tagged ticket {ticket}, but ticket {owners[app]} owns this app"
        else:
            continue
        found.append({"name": r.get("name", ""), "type": r.get("type", ""), "app": app, "ticket": ticket,
                      "reason": reason})
    return found


def owners_from_agent(agent) -> dict[str, int]:
    from .agent import SLOT_STATES
    return {state["app"]: tid for tid, state in agent._verified_with(SLOT_STATES, exclude=0).items() if state.get("app")}
