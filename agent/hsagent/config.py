"""Configuration from environment variables only. No secret is ever stored in code or in Git."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

SECRET_NAMES = ("OPENAI_API_KEY", "AZDO_PAT")


class ConfigError(Exception):
    pass


def _env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    return value.strip() if isinstance(value, str) else ""


@dataclass(frozen=True)
class Config:
    llm_base_url: str
    llm_api_key: str = field(repr=False)
    llm_model: str
    azdo_org_url: str
    azdo_project: str
    azdo_pat: str = field(repr=False)
    pipeline_name: str
    result_artifact: str
    fake_pipeline: bool
    poll_seconds: int
    run_timeout_s: int
    log_level: str
    log_dir: str = ""
    boards_poll_seconds: int = 15
    heartbeat_file: str = ""
    agent_version: str = ""        # set by pipelines/agent.yml (the Git tag), written in the logs
    resolved_delay_s: int = 7200   # Resolved ticket: pause the app after this delay (short for a demo)
    lock_url: str = field(default="", repr=False)   # container URL + SAS token: one active agent
    lock_holder: str = ""                           # name shown on the lock, e.g. the laptop
    metrics_port: int = 9108                        # /metrics for Prometheus, 0 to switch off
    runbook_url: str = ""                           # address of docs/runbooks.md, ending with #
    pause_file: str = ""           # while this file exists the agent starts nothing (hsagent pause / resume)

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            llm_base_url=re.sub(r"/chat/completions/?$", "", _env("OPENAI_BASE_URL").rstrip("/")),
            llm_api_key=_env("OPENAI_API_KEY"),
            llm_model=_env("OPENAI_MODEL"),
            azdo_org_url=_env("AZDO_ORG_URL").rstrip("/"),
            azdo_project=_env("AZDO_PROJECT"),
            azdo_pat=_env("AZDO_PAT"),
            pipeline_name=_env("PIPELINE_NAME", "app"),
            result_artifact=_env("RESULT_ARTIFACT", "result"),
            fake_pipeline=_env("FAKE_PIPELINE", "0").lower() in ("1", "true", "yes"),
            poll_seconds=int(_env("POLL_SECONDS", "10")),
            run_timeout_s=int(_env("RUN_TIMEOUT_S", "1680")),
            log_level=_env("LOG_LEVEL", "INFO").upper(),
            log_dir=_env("LOG_DIR", ""),
            boards_poll_seconds=int(_env("BOARDS_POLL_SECONDS", "15")),
            heartbeat_file=_env("HEARTBEAT_FILE", ""),
            agent_version=_env("AGENT_VERSION", ""),
            resolved_delay_s=int(_env("RESOLVED_DELAY", "7200")),
            lock_url=_env("LOCK_URL", ""),
            lock_holder=_env("LOCK_HOLDER", ""),
            metrics_port=int(_env("METRICS_PORT", "9108") or 0),
            runbook_url=_env("RUNBOOK_URL", ""),
            pause_file=_env("PAUSE_FILE", "") or (f"{_env('LOG_DIR', '').rstrip('/')}/PAUSE" if _env("LOG_DIR", "") else ""),
        )

    def missing(self, *, need_llm: bool = False, need_azdo: bool = False) -> list[str]:
        """Names of the required variables that are empty."""
        checks: dict[str, str] = {}
        if need_llm:
            checks |= {"OPENAI_BASE_URL": self.llm_base_url, "OPENAI_API_KEY": self.llm_api_key,
                       "OPENAI_MODEL": self.llm_model}
        if need_azdo:
            checks |= {"AZDO_ORG_URL": self.azdo_org_url, "AZDO_PROJECT": self.azdo_project,
                       "AZDO_PAT": self.azdo_pat}
        return [name for name, value in checks.items() if not value]

    def require(self, *, need_llm: bool = False, need_azdo: bool = False) -> None:
        missing = self.missing(need_llm=need_llm, need_azdo=need_azdo)
        if missing:
            raise ConfigError("missing environment variables: " + ", ".join(missing))

    def secrets(self) -> list[str]:
        sas = self.lock_url.partition("?")[2]
        return [s for s in (self.llm_api_key, self.azdo_pat, self.lock_url, sas) if s]
