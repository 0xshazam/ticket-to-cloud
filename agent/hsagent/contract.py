"""The two contract messages: build, validate, and convert to pipeline parameters."""

from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path

from jsonschema import Draft202012Validator

APP_NAME_RE = re.compile(r"^[a-z][a-z0-9-]{1,18}[a-z0-9]$")
ACTIONS = ("deploy", "stop", "start", "repair", "destroy")
ALLOWED_REGION = "swedencentral"


class ContractError(ValueError):
    pass


def _contract_dir() -> Path:
    env = os.environ.get("CONTRACT_DIR")
    return Path(env) if env else Path(__file__).resolve().parents[2] / "contract"


@lru_cache(maxsize=2)
def _validator(kind: str) -> Draft202012Validator:
    path = _contract_dir() / f"{kind}.schema.json"
    schema = json.loads(path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def validate(kind: str, message: dict) -> None:
    """Raise ContractError listing every problem. kind is 'request' or 'result'."""
    if kind not in ("request", "result"):
        raise ValueError(kind)
    errors = sorted(_validator(kind).iter_errors(message), key=lambda e: list(e.path))
    if errors:
        details = "; ".join(f"{'/'.join(map(str, e.path)) or '(root)'}: {e.message}" for e in errors)
        raise ContractError(f"invalid {kind}: {details}")


def make_request(*, action: str, ticket_id: int, app_name: str, attempt: int = 1,
                 region: str = "", team: str = "", backup: bool = False,
                 restore_from: str = "") -> dict:
    """Build and validate the agent-to-pipeline message."""
    request = {
        "request_id": f"{ticket_id}-{action}-{attempt}",
        "action": action,
        "ticket_id": ticket_id,
        "app_name": app_name,
        "region": region if action == "deploy" else "",
        "team": team if action == "deploy" else "",
        "backup": backup,
        "restore_from": restore_from if action == "deploy" else "",
    }
    validate("request", request)
    return request


def to_template_parameters(request: dict) -> dict:
    """Parameters for Azure Pipelines, one space when empty."""
    params = {}
    for key, value in request.items():
        if isinstance(value, bool):
            params[key] = "true" if value else "false"
        elif isinstance(value, int):
            params[key] = str(value)
        else:
            params[key] = value if value != "" else " "
    return params


def parse_result(raw: str | bytes, request: dict) -> dict:
    """Validate result.json and check it answers this request."""
    try:
        result = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ContractError(f"result.json is not JSON: {exc}") from exc
    validate("result", result)
    if result["failed_stage"] == "request":
        return result
    for key in ("request_id", "action", "ticket_id"):
        if result[key] != request[key]:
            raise ContractError(f"result {key}={result[key]!r} does not match request {request[key]!r}")
    return result
