"""AzurePipeline against a fake HTTP session: request shape, polling, artifact reading."""
import io
import json
import logging
import zipfile
from pathlib import Path

from hsagent import contract
from hsagent.config import Config
from hsagent.pipeline import AzurePipeline

EXAMPLES = Path(__file__).resolve().parents[2] / "contract" / "examples"


class Resp:
    def __init__(self, status=200, data=None, content=b""):
        self.status_code, self._data, self.content, self.text = status, data, content, json.dumps(data)

    def json(self):
        return self._data


class Session:
    def __init__(self, result_json: bytes):
        self.headers, self.posted, self.states = {}, [], ["inProgress", "completed"]
        self.active = {}          # run id -> request_id of runs queued or running
        self.artifact = True
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("result/result.json", result_json)
        self.zip = buf.getvalue()

    def get(self, url, timeout=None):
        if "/_apis/pipelines?" in url:
            return Resp(data={"value": [{"name": "other", "id": 1}, {"name": "app", "id": 7}]})
        if "tagFilters=" in url:
            return Resp(data={"value": []})
        if "statusFilter=" in url:
            return Resp(data={"value": [{"id": i} for i in self.active]})
        for run_id, request_id in self.active.items():
            if f"/pipelines/7/runs/{run_id}?" in url and run_id != 118:
                return Resp(data={"templateParameters": {"request_id": request_id}, "state": "inProgress"})
        if "/pipelines/7/runs/118" in url:
            if 118 in self.active and not getattr(self, "_seen", False):
                self._seen = True                     # first call: the parameter lookup
                return Resp(data={"templateParameters": {"request_id": self.active[118]}, "state": "inProgress"})
            state = self.states.pop(0)
            return Resp(data={"state": state, "result": "succeeded" if state == "completed" else None})
        if "/artifacts?" in url:
            if not self.artifact:
                return Resp(status=404, data={})
            return Resp(data={"resource": {"downloadUrl": "https://dl/result.zip"}})
        if url == "https://dl/result.zip":
            return Resp(content=self.zip)
        raise AssertionError(url)

    def post(self, url, json=None, timeout=None):
        self.posted.append((url, json))
        return Resp(data={"id": 118})


def config():
    return Config(llm_base_url="", llm_api_key="", llm_model="", azdo_org_url="https://dev.azure.com/org",
                  azdo_project="proj", azdo_pat="pat-123456", pipeline_name="app", result_artifact="result",
                  fake_pipeline=False, poll_seconds=0, run_timeout_s=5, log_level="INFO")


def test_full_run():
    session = Session((EXAMPLES / "result-succeeded.json").read_bytes())
    pipe = AzurePipeline(config(), session=session)
    req = contract.make_request(action="deploy", ticket_id=42, app_name="stock-logi",
                                region="swedencentral", team="logistique")
    result = pipe.run(req, logging.getLogger("t"))
    url, body = session.posted[0]
    assert "/pipelines/7/runs" in url
    assert body["templateParameters"]["ticket_id"] == "42"
    assert body["resources"]["repositories"]["self"]["refName"] == "refs/heads/main"
    assert session.headers["Authorization"].startswith("Basic ")
    assert result["front_url"] == "http://203.0.113.10"


def test_existing_run_is_not_started_twice():
    session = Session((EXAMPLES / "result-succeeded.json").read_bytes())
    orig_get = session.get
    session.get = lambda url, timeout=None: (Resp(data={"value": [{"id": 118}]}) if "tagFilters=" in url
                                             else orig_get(url, timeout))
    pipe = AzurePipeline(config(), session=session)
    req = contract.make_request(action="deploy", ticket_id=42, app_name="stock-logi",
                                region="swedencentral", team="logistique")
    pipe.run(req, logging.getLogger("t"))
    assert session.posted == []


REQ = dict(action="deploy", ticket_id=42, app_name="stock-logi", region="swedencentral", team="logistique")


def test_run_already_queued_is_found_by_its_parameters_before_it_tags_itself():
    # Review point 7: Boards fell right after the start, nothing was saved, the run has no tag yet.
    session = Session((EXAMPLES / "result-succeeded.json").read_bytes())
    session.active = {117: "41-deploy-1", 118: "42-deploy-1"}
    pipe = AzurePipeline(config(), session=session)
    result = pipe.run(contract.make_request(**REQ), logging.getLogger("t"))
    assert session.posted == [] and result["run_id"] == 118 and result["status"] == "succeeded"


def test_run_without_result_json_is_reported_as_failed():
    # Review point 6: cancelled before the result step, or the laptop switched off.
    session = Session(b"{}")
    session.artifact = False
    pipe = AzurePipeline(config(), session=session)
    result = pipe.run(contract.make_request(**REQ), logging.getLogger("t"))
    assert result["status"] == "failed" and result["failed_stage"] == "no_result" and result["synthetic"]


def test_run_that_never_ends_is_reported_as_failed():
    session = Session(b"{}")
    session.states = ["notStarted"] * 1000
    cfg = config().__class__(**{**config().__dict__, "run_timeout_s": 0})
    pipe = AzurePipeline(cfg, session=session)
    result = pipe.run(contract.make_request(**REQ), logging.getLogger("t"))
    assert result["status"] == "failed" and result["failed_stage"] == "timeout"


def test_saving_the_run_id_may_fail_without_stopping_the_run():
    session = Session((EXAMPLES / "result-succeeded.json").read_bytes())
    pipe = AzurePipeline(config(), session=session)

    def boards_down(run_id):
        raise RuntimeError("Boards unreachable")

    result = pipe.run(contract.make_request(**REQ), logging.getLogger("t"), on_started=boards_down)
    assert result["status"] == "succeeded"
