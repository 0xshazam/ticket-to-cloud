"""The agent and the pipeline use the same contract."""
import importlib.util
import json
from pathlib import Path

import pytest

from hsagent import contract

PIPELINE_SCRIPT = Path(__file__).resolve().parents[2] / "pipelines" / "scripts" / "contract.py"
STAGES_OK = [{"name": "terraform", "start": 0}, {"name": "ansible", "start": 60}, {"name": "test", "start": 300}]
STAGES_FAILED = STAGES_OK[:2]


@pytest.fixture(scope="module")
def pipeline():
    if not PIPELINE_SCRIPT.exists():
        pytest.skip("pipelines/scripts/contract.py is not in this checkout")
    spec = importlib.util.spec_from_file_location("pipeline_contract", PIPELINE_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def as_pipeline_sees_it(pipeline, request):
    """What the pipeline reads: template parameters become REQ_* environment variables."""
    params = contract.to_template_parameters(request)
    return pipeline.read_request({f"REQ_{name.upper()}": value for name, value in params.items()})


REQUESTS = [
    dict(action="deploy", ticket_id=42, app_name="stock-logi", region="swedencentral", team="logistique"),
    dict(action="deploy", ticket_id=9, app_name="abc", region="swedencentral", team="rh", attempt=2),
    dict(action="deploy", ticket_id=1234567890, app_name="a" * 20, region="swedencentral", team="t" * 40, attempt=99),
    dict(action="deploy", ticket_id=5, app_name="fin-stock", region="swedencentral", team="finance", restore_from="fin-stock-20261219.dump"),
    dict(action="stop", ticket_id=42, app_name="stock-logi"),
    dict(action="start", ticket_id=42, app_name="stock-logi"),
    dict(action="repair", ticket_id=42, app_name="stock-logi", attempt=3),
    dict(action="destroy", ticket_id=7, app_name="okapp"),
    dict(action="destroy", ticket_id=7, app_name="okapp", backup=True),
]
IDS = [f"{r['ticket_id']}-{r['action']}-{r.get('attempt', 1)}" for r in REQUESTS]


@pytest.mark.parametrize("fields", REQUESTS, ids=IDS)
def test_every_agent_request_passes_the_pipeline_check(pipeline, fields):
    request = contract.make_request(**fields)
    assert pipeline.invalid_fields(as_pipeline_sees_it(pipeline, request)) == []


@pytest.mark.parametrize("fields", REQUESTS, ids=IDS)
@pytest.mark.parametrize("job_status, stages", [("Succeeded", STAGES_OK), ("Failed", STAGES_FAILED), ("Canceled", STAGES_FAILED)])
def test_every_pipeline_result_is_accepted_by_the_agent(pipeline, fields, job_status, stages):
    request = contract.make_request(**fields)
    seen = as_pipeline_sees_it(pipeline, request)
    result = pipeline.build_result(seen, stages, job_status, 118, "203.0.113.10", "", 400)
    parsed = contract.parse_result(json.dumps(result), request)
    assert parsed["status"] == {"Succeeded": "succeeded", "Canceled": "cancelled"}.get(job_status, "failed")
    if parsed["status"] == "succeeded" and request["action"] in ("deploy", "start", "repair"):
        assert parsed["front_url"] == parsed["api_url"] == "http://203.0.113.10"


def test_refused_request_result_is_accepted_by_the_agent(pipeline):
    request = {"request_id": "1-deploy-1", "action": "deploy", "ticket_id": 1}
    seen = pipeline.read_request({"REQ_REQUEST_ID": "1-deploy-1", "REQ_ACTION": "deploy", "REQ_TICKET_ID": "1",
                                  "REQ_APP_NAME": "My App!!", "REQ_REGION": "swedencentral", "REQ_TEAM": "t",
                                  "REQ_BACKUP": "false", "REQ_RESTORE_FROM": ""})
    result = pipeline.build_result(seen, [], "Failed", 119, "", "", 1)
    parsed = contract.parse_result(json.dumps(result), request)
    assert parsed["failed_stage"] == "request" and "app_name" in parsed["error"]


@pytest.mark.parametrize("name", ["My App!!", "ab", "1app", "a" * 21, "app_name", "App", "stock-"])
def test_names_the_agent_refuses_are_refused_by_the_pipeline_too(pipeline, name):
    with pytest.raises(contract.ContractError):
        contract.make_request(action="deploy", ticket_id=1, app_name=name, region="swedencentral", team="t")
    seen = pipeline.read_request({"REQ_REQUEST_ID": "1-deploy-1", "REQ_ACTION": "deploy", "REQ_TICKET_ID": "1",
                                  "REQ_APP_NAME": name, "REQ_REGION": "swedencentral", "REQ_TEAM": "t",
                                  "REQ_BACKUP": "false", "REQ_RESTORE_FROM": ""})
    assert "app_name" in pipeline.invalid_fields(seen)
