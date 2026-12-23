"""Starts the app pipeline and reads its result."""

from __future__ import annotations

import base64
import io
import json
import logging
import random
import time
import zipfile

import requests

from . import contract
from .config import Config
from .log import event

API = "7.1"


class PipelineError(Exception):
    pass


class Interrupted(Exception):
    """The agent is stopping, the run goes on."""


def outcome_without_result(request: dict, run_id: int, why: str) -> dict:
    """Answer when a run gives no result."""
    return {"request_id": request["request_id"], "run_id": run_id, "action": request["action"],
            "ticket_id": request["ticket_id"], "status": "failed", "failed_stage": why, "error": why,
            "front_url": "", "api_url": "", "backup_path": "", "duration_s": {}, "synthetic": True}


class FakePipeline:
    """Returns a valid result.json without touching Azure. fail=True returns a failure."""

    def __init__(self, fail: bool = False, delay_s: float = 0.0):
        self.fail = fail
        self.delay_s = delay_s

    def run(self, request: dict, logger: logging.Logger, run_id: int | None = None, on_started=None) -> dict:
        contract.validate("request", request)
        if run_id is None:
            run_id = random.randint(1000, 9999)
            if on_started:
                on_started(run_id)
        event(logger, "pipeline.started", backend="fake", run_id=run_id, request_id=request["request_id"])
        time.sleep(self.delay_s)
        failed = self.fail
        ip = "" if failed or request["action"] in ("stop", "destroy") else "http://203.0.113.10"
        result = {
            "request_id": request["request_id"],
            "run_id": run_id,
            "action": request["action"],
            "ticket_id": request["ticket_id"],
            "status": "failed" if failed else "succeeded",
            "failed_stage": "ansible" if failed else "",
            "error": "fake failure" if failed else "",
            "front_url": ip,
            "api_url": ip,
            "backup_path": "",
            "duration_s": {"terraform": 0, "ansible": 0, "test": 0},
        }
        return contract.parse_result(json.dumps(result), request)


class AzurePipeline:
    def __init__(self, config: Config, session: requests.Session | None = None):
        config.require(need_azdo=True)
        self.config = config
        self.base = f"{config.azdo_org_url}/{config.azdo_project}/_apis"
        self.session = session or requests.Session()
        token = base64.b64encode(f":{config.azdo_pat}".encode()).decode()
        self.session.headers.update({"Authorization": f"Basic {token}", "Accept": "application/json"})
        self._pipeline_id: int | None = None

    def _get(self, url: str, **kw) -> requests.Response:
        resp = self.session.get(url, timeout=30, **kw)
        if resp.status_code in (401, 203):
            raise PipelineError("Azure DevOps refused the token (check AZDO_PAT scopes: Build Read & execute)")
        if resp.status_code >= 400:
            raise PipelineError(f"GET {url.split('?')[0]} -> HTTP {resp.status_code}")
        return resp

    def pipeline_id(self) -> int:
        if self._pipeline_id is None:
            data = self._get(f"{self.base}/pipelines?api-version={API}").json()
            for p in data.get("value", []):
                if p["name"] == self.config.pipeline_name:
                    self._pipeline_id = p["id"]
                    break
            else:
                raise PipelineError(f"no pipeline named {self.config.pipeline_name!r} in {self.config.azdo_project}")
        return self._pipeline_id

    def find_run(self, request_id: str) -> int | None:
        """A run already tagged with this request_id, so the same run never starts twice."""
        data = self._get(f"{self.base}/build/builds?tagFilters={request_id}&api-version={API}").json()
        runs = data.get("value", [])
        return runs[0]["id"] if runs else None

    def find_active_run(self, request_id: str) -> int | None:
        """Finds a run already started for this request."""
        defs = self._get(f"{self.base}/build/builds?definitions={self.pipeline_id()}"
                         f"&statusFilter=notStarted,inProgress,postponed&api-version={API}").json()
        for build in defs.get("value", []):
            run = self._get(f"{self.base}/pipelines/{self.pipeline_id()}/runs/{build['id']}?api-version={API}").json()
            if (run.get("templateParameters") or {}).get("request_id", "").strip() == request_id:
                return build["id"]
        return None

    def start(self, request: dict) -> int:
        contract.validate("request", request)
        body = {
            "templateParameters": contract.to_template_parameters(request),
            "resources": {"repositories": {"self": {"refName": "refs/heads/main"}}},
        }
        url = f"{self.base}/pipelines/{self.pipeline_id()}/runs?api-version={API}"
        resp = self.session.post(url, json=body, timeout=30)
        if resp.status_code >= 400:
            raise PipelineError(f"start run -> HTTP {resp.status_code}: {resp.text[:300]}")
        return resp.json()["id"]

    def wait(self, run_id: int, logger: logging.Logger) -> str:
        """Wait for the run to finish. Returns its result, or 'timeout'."""
        url = f"{self.base}/pipelines/{self.pipeline_id()}/runs/{run_id}?api-version={API}"
        deadline = time.monotonic() + self.config.run_timeout_s
        last_state = None
        stop = getattr(self, "stop_event", None)
        while time.monotonic() < deadline:
            if stop is not None and stop.is_set():
                raise Interrupted(f"run {run_id}")
            run = self._get(url).json()
            if run["state"] != last_state:
                event(logger, "pipeline.state", run_id=run_id, state=run["state"])
                last_state = run["state"]
            if run["state"] == "completed":
                return run.get("result", "unknown")
            if stop is not None:
                stop.wait(self.config.poll_seconds)
            else:
                time.sleep(self.config.poll_seconds)
        return "timeout"

    def read_result(self, run_id: int, request: dict) -> dict:
        url = (f"{self.base}/build/builds/{run_id}/artifacts"
               f"?artifactName={self.config.result_artifact}&api-version={API}")
        artifact = self._get(url).json()
        download = artifact.get("resource", {}).get("downloadUrl")
        if not download:
            raise PipelineError(f"run {run_id} has no artifact {self.config.result_artifact!r}")
        blob = self._get(download).content
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            names = [n for n in zf.namelist() if n.endswith("result.json")]
            if not names:
                raise PipelineError(f"artifact of run {run_id} has no result.json")
            return contract.parse_result(zf.read(names[0]), request)

    def run(self, request: dict, logger: logging.Logger, run_id: int | None = None, on_started=None) -> dict:
        """Starts or resumes a run and returns its result."""
        existing = run_id or self.find_run(request["request_id"]) or self.find_active_run(request["request_id"])
        if existing:
            event(logger, "pipeline.reused", run_id=existing, request_id=request["request_id"])
            run_id = existing
        else:
            run_id = self.start(request)
            event(logger, "pipeline.started", backend="azure", run_id=run_id, request_id=request["request_id"])
            if on_started:
                try:
                    on_started(run_id)
                except Exception as exc:
                    event(logger, "pipeline.save_failed", logging.WARNING, run_id=run_id, detail=str(exc))
        outcome = self.wait(run_id, logger)
        event(logger, "pipeline.completed", run_id=run_id, outcome=outcome)
        if outcome == "timeout":
            return outcome_without_result(request, run_id, "timeout")
        try:
            return self.read_result(run_id, request)
        except PipelineError as exc:
            event(logger, "pipeline.no_result", logging.WARNING, run_id=run_id, outcome=outcome, detail=str(exc))
            return outcome_without_result(request, run_id, "no_result")


def backend(config: Config, fail: bool = False):
    return FakePipeline(fail=fail) if config.fake_pipeline else AzurePipeline(config)
