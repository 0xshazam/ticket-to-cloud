"""Contract between the agent and the pipeline."""

import json
import os
import re
import sys
import time
from pathlib import Path

ACTIONS = ("deploy", "stop", "start", "repair", "destroy")
REGIONS = ("swedencentral",)
OPTIONAL = ("region", "team", "restore_from")
TIMED = ("terraform", "ansible", "test")
WITH_URL = ("deploy", "start", "repair")
SOMETIMES = ("backup", "restore")  # timed too, but only written when they happened
AFTER_FAILURE = ("cleanup", "rollback")  # never the reason of a failure, and not counted in the durations

PATTERNS = {
    "action": re.compile("|".join(ACTIONS)),
    "ticket_id": re.compile(r"[1-9][0-9]{0,9}"),
    "app_name": re.compile(r"[a-z][a-z0-9-]{1,18}[a-z0-9]"),
    "backup": re.compile(r"true|false"),
    "restore_from": re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]{0,99})?"),
}
TEAM = re.compile(r"\w[\w '&.-]{0,39}")


def read_request(env):
    names = ("request_id", "region", "team", *PATTERNS)
    request = {name: env.get(f"REQ_{name.upper()}", "").strip() for name in names}
    for name in OPTIONAL:
        if request[name] == "none":
            request[name] = ""
    request["backup"] = request["backup"].lower() or "false"
    return request


def invalid_fields(request):
    bad = [name for name, pattern in PATTERNS.items() if not pattern.fullmatch(request[name])]
    expected = rf"{request['ticket_id']}-{request['action']}-[1-9][0-9]?"
    if "ticket_id" in bad or "action" in bad or not re.fullmatch(expected, request["request_id"]):
        bad.append("request_id")
    if request["action"] == "deploy":
        if request["region"] not in REGIONS:
            bad.append("region")
        if not TEAM.fullmatch(request["team"]):
            bad.append("team")
    return bad


def read_stages(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def build_result(request, stages, job_status, run_id, address, backup_path, now):
    bad = invalid_fields(request)
    status = {"Succeeded": "succeeded", "Canceled": "cancelled"}.get(job_status, "failed")
    failed_stage = error = ""
    if bad:
        status, failed_stage = "failed", "request"
        error = "Invalid fields: " + ", ".join(bad)
    elif status != "succeeded":
        worked = [s["name"] for s in stages if s["name"] not in AFTER_FAILURE]
        failed_stage = worked[-1] if worked else "request"
        error = f"Stage {failed_stage} {status}, see the logs of run {run_id}"

    durations = dict.fromkeys(TIMED, 0)
    for stage, end in zip(stages, [s["start"] for s in stages[1:]] + [now]):
        if stage["name"] in SOMETIMES:
            durations.setdefault(stage["name"], 0)
        if stage["name"] in durations:
            durations[stage["name"]] += round(end - stage["start"])

    url = f"http://{address}" if status == "succeeded" and request["action"] in WITH_URL else ""
    return {
        "request_id": "" if "request_id" in bad else request["request_id"],
        "run_id": run_id,
        "action": "" if "action" in bad else request["action"],
        "ticket_id": 0 if "ticket_id" in bad else int(request["ticket_id"]),
        "status": status,
        "failed_stage": failed_stage,
        "error": error,
        "front_url": url,
        "api_url": url,
        "backup_path": backup_path if status == "succeeded" else "",
        "duration_s": durations,
    }


def main(argv, env):
    command = argv[1] if len(argv) > 1 else ""
    stages_file = Path(env.get("AGENT_TEMPDIRECTORY", ".")) / "stages.json"
    request = read_request(env)

    if command == "check":
        bad = invalid_fields(request)
        if bad:
            print("Invalid fields: " + ", ".join(bad))
            return 1
        print(f"Request {request['request_id']} is valid")
        print(f"##vso[build.addbuildtag]{request['request_id']}")
        return 0
    if command == "stage" and len(argv) == 3:
        stages = read_stages(stages_file) + [{"name": argv[2], "start": time.time()}]
        stages_file.write_text(json.dumps(stages), encoding="utf-8")
        return 0
    if command == "result":
        status = env.get("AGENT_JOBSTATUS", "Failed")
        address = env.get("APP_ADDRESS", "")
        if status == "Succeeded" and request["action"] in WITH_URL and not address:
            print("APP_ADDRESS is missing")
            status = "Failed"
        result = build_result(request, read_stages(stages_file), status, int(env.get("BUILD_BUILDID", "0")),
                              address, env.get("BACKUP_PATH", ""), time.time())
        text = json.dumps(result, indent=2)
        Path(env.get("RESULT_FILE", "result.json")).write_text(text + "\n", encoding="utf-8")
        print(text)
        return 0
    print("Usage: contract.py check | stage NAME | result")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv, os.environ))
