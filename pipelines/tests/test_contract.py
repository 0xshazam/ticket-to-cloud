import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import contract  # noqa: E402

GOOD = {
    "REQ_REQUEST_ID": "42-deploy-1", "REQ_ACTION": "deploy", "REQ_TICKET_ID": "42",
    "REQ_APP_NAME": "stock-logi", "REQ_REGION": "swedencentral", "REQ_TEAM": "logistique",
    "REQ_BACKUP": "False", "REQ_RESTORE_FROM": "",
}


def run(tmp_path, command, capsys, **changes):
    env = {**GOOD, "AGENT_TEMPDIRECTORY": str(tmp_path), "RESULT_FILE": str(tmp_path / "result.json"),
           "BUILD_BUILDID": "118", "AGENT_JOBSTATUS": "Succeeded", "APP_ADDRESS": "203.0.113.10", **changes}
    code = contract.main(["contract.py", *command], env)
    return code, capsys.readouterr().out


def result(tmp_path):
    return json.loads((tmp_path / "result.json").read_text())


def test_valid_request_tags_the_run(tmp_path, capsys):
    code, out = run(tmp_path, ["check"], capsys)
    assert code == 0 and "##vso[build.addbuildtag]42-deploy-1" in out


def test_refused_request_sends_no_command(tmp_path, capsys):
    code, out = run(tmp_path, ["check"], capsys, REQ_REQUEST_ID="x]##vso[task.complete]")
    assert code == 1 and "##vso" not in out


@pytest.mark.parametrize("name", ["My App!!", "ab", "a" * 21, "1app", "app-", "app;rm", "app\nx", "$(ARM_CLIENT_SECRET)"])
def test_bad_app_name_is_refused_and_never_printed(tmp_path, capsys, name):
    code, out = run(tmp_path, ["check"], capsys, REQ_APP_NAME=name)
    assert code == 1
    assert "app_name" in out and name not in out


@pytest.mark.parametrize("field,value", [
    ("ACTION", "format"), ("REGION", "westeurope"), ("TEAM", "$(X)"), ("TICKET_ID", "0"),
    ("REQUEST_ID", "43-deploy-1"), ("RESTORE_FROM", "../tfstate"), ("BACKUP", "maybe"),
])
def test_other_bad_fields(tmp_path, capsys, field, value):
    code, out = run(tmp_path, ["check"], capsys, **{f"REQ_{field}": value})
    assert code == 1 and field.lower() in out


def test_accented_team(tmp_path, capsys):
    assert run(tmp_path, ["check"], capsys, REQ_TEAM="Équipe qualité")[0] == 0


def test_destroy_needs_no_region_or_team(tmp_path, capsys):
    changes = {"REQ_ACTION": "destroy", "REQ_REQUEST_ID": "42-destroy-1", "REQ_REGION": "", "REQ_TEAM": ""}
    assert run(tmp_path, ["check"], capsys, **changes)[0] == 0
    run(tmp_path, ["result"], capsys, **changes)
    assert result(tmp_path)["front_url"] == ""


def test_none_means_empty(tmp_path, capsys):
    assert run(tmp_path, ["check"], capsys, REQ_RESTORE_FROM="none")[0] == 0
    code, out = run(tmp_path, ["check"], capsys, REQ_REGION="none", REQ_TEAM="none")
    assert code == 1 and "region" in out and "team" in out


def test_success_matches_the_contract(tmp_path, capsys):
    run(tmp_path, ["stage", "terraform"], capsys)
    run(tmp_path, ["result"], capsys)
    data = result(tmp_path)
    assert list(data) == ["request_id", "run_id", "action", "ticket_id", "status", "failed_stage", "error",
                          "front_url", "api_url", "backup_path", "duration_s"]
    assert (data["status"], data["run_id"], data["ticket_id"]) == ("succeeded", 118, 42)
    assert data["front_url"] == data["api_url"] == "http://203.0.113.10"


def test_failure_names_the_last_stage(tmp_path, capsys):
    run(tmp_path, ["stage", "terraform"], capsys)
    run(tmp_path, ["stage", "ansible"], capsys)
    run(tmp_path, ["result"], capsys, AGENT_JOBSTATUS="Failed")
    data = result(tmp_path)
    assert (data["status"], data["failed_stage"], data["front_url"]) == ("failed", "ansible", "")


def test_cancelled(tmp_path, capsys):
    run(tmp_path, ["stage", "test"], capsys)
    run(tmp_path, ["result"], capsys, AGENT_JOBSTATUS="Canceled")
    assert result(tmp_path)["status"] == "cancelled"


def test_invalid_request_still_gives_a_result(tmp_path, capsys):
    run(tmp_path, ["result"], capsys, REQ_APP_NAME="My App!!", AGENT_JOBSTATUS="Failed")
    data = result(tmp_path)
    assert (data["status"], data["failed_stage"], data["request_id"]) == ("failed", "request", "42-deploy-1")


def test_success_without_address_is_a_failure(tmp_path, capsys):
    run(tmp_path, ["result"], capsys, APP_ADDRESS="")
    assert result(tmp_path)["status"] == "failed"


def test_durations():
    stages = [{"name": "terraform", "start": 0}, {"name": "ansible", "start": 100}, {"name": "test", "start": 160}]
    data = contract.build_result(contract.read_request(GOOD), stages, "Succeeded", 1, "203.0.113.10", "", 165)
    assert data["duration_s"] == {"terraform": 100, "ansible": 60, "test": 5}


@pytest.mark.parametrize("after", ["cleanup", "rollback"])
def test_what_follows_a_failure_is_neither_the_reason_nor_counted(after):
    stages = [{"name": "test", "start": 0}, {"name": after, "start": 6}]
    data = contract.build_result(contract.read_request(GOOD), stages, "Failed", 1, "", "", 120)
    assert (data["failed_stage"], data["duration_s"]["test"]) == ("test", 6)


def test_backup_time_is_written_only_when_it_happened():
    stages = [{"name": "backup", "start": 0}, {"name": "terraform", "start": 30}]
    env = {**GOOD, "REQ_ACTION": "destroy", "REQ_REQUEST_ID": "42-destroy-1", "REQ_BACKUP": "True"}
    data = contract.build_result(contract.read_request(env), stages, "Succeeded", 1, "", "stock-logi_42_x.dump", 130)
    assert data["duration_s"] == {"terraform": 100, "ansible": 0, "test": 0, "backup": 30}
    assert data["backup_path"] == "stock-logi_42_x.dump" and data["front_url"] == ""
