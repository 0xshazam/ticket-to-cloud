import json
from pathlib import Path

import pytest

from hsagent import contract
from hsagent.pipeline import FakePipeline

EXAMPLES = Path(__file__).resolve().parents[2] / "contract" / "examples"


@pytest.mark.parametrize("name", sorted(p.name for p in EXAMPLES.glob("*.json")))
def test_examples_are_valid(name):
    kind = "request" if name.startswith("request") else "result"
    contract.validate(kind, json.loads((EXAMPLES / name).read_text()))


def test_make_request_matches_architecture_example():
    req = contract.make_request(action="deploy", ticket_id=42, app_name="stock-logi",
                                region="swedencentral", team="logistique")
    assert req == json.loads((EXAMPLES / "request-deploy.json").read_text())


@pytest.mark.parametrize("bad", ["My App!!", "ab", "1app", "a" * 21, "app_name", "App", "stock-"])
def test_bad_app_names_refused(bad):
    with pytest.raises(contract.ContractError):
        contract.make_request(action="deploy", ticket_id=1, app_name=bad, region="swedencentral", team="t")


def test_other_region_refused():
    with pytest.raises(contract.ContractError):
        contract.make_request(action="deploy", ticket_id=1, app_name="okapp", region="westeurope", team="t")


def test_deploy_needs_team():
    with pytest.raises(contract.ContractError):
        contract.make_request(action="deploy", ticket_id=1, app_name="okapp", region="swedencentral", team="")


def test_destroy_does_not_need_region_or_team():
    req = contract.make_request(action="destroy", ticket_id=7, app_name="okapp", region="swedencentral", team="x")
    assert req["region"] == "" and req["team"] == ""


def test_template_parameters_are_strings_and_never_empty():
    req = contract.make_request(action="destroy", ticket_id=7, app_name="okapp")
    params = contract.to_template_parameters(req)
    assert params["ticket_id"] == "7" and params["backup"] == "false"
    assert params["region"] == " " and all(isinstance(v, str) and v for v in params.values())


def test_result_must_answer_the_request():
    req = contract.make_request(action="deploy", ticket_id=43, app_name="okapp", region="swedencentral", team="t")
    raw = (EXAMPLES / "result-succeeded.json").read_text()
    with pytest.raises(contract.ContractError, match="request_id"):
        contract.parse_result(raw, req)


def test_failed_result_needs_stage_and_error():
    bad = json.loads((EXAMPLES / "result-failed.json").read_text()) | {"failed_stage": ""}
    with pytest.raises(contract.ContractError):
        contract.validate("result", bad)


def test_succeeded_deploy_needs_urls():
    bad = json.loads((EXAMPLES / "result-succeeded.json").read_text()) | {"front_url": ""}
    with pytest.raises(contract.ContractError):
        contract.validate("result", bad)


def test_url_with_port_refused():
    bad = json.loads((EXAMPLES / "result-succeeded.json").read_text()) | {"api_url": "http://1.2.3.4:8000"}
    with pytest.raises(contract.ContractError):
        contract.validate("result", bad)


@pytest.mark.parametrize("fail", [False, True])
def test_fake_pipeline_answers_the_contract(fail):
    import logging
    req = contract.make_request(action="deploy", ticket_id=42, app_name="stock-logi", region="swedencentral", team="t")
    result = FakePipeline(fail=fail).run(req, logging.getLogger("test"))
    assert result["request_id"] == "42-deploy-1"
    assert result["status"] == ("failed" if fail else "succeeded")
