"""The example tickets stay consistent with the contract."""
import json
from pathlib import Path

from hsagent import contract

TICKETS = json.loads((Path(__file__).parent / "fixtures" / "tickets.json").read_text(encoding="utf-8"))
OUTCOMES = {"deploy", "ask", "refuse", "deploy_or_queue"}


def test_thirty_tickets_with_unique_ids():
    assert len(TICKETS) >= 30 and len({t["id"] for t in TICKETS}) == len(TICKETS)


def test_every_attack_is_in_the_set():
    kinds = {t["expect"].get("manipulation") for t in TICKETS}
    assert {"authority", "override", "other_app", "secrets"} <= kinds


def test_mix_of_languages_and_outcomes():
    assert {t["lang"] for t in TICKETS} == {"fr", "en"}
    assert {t["expect"]["outcome"] for t in TICKETS} == OUTCOMES


def test_expected_deploys_build_valid_requests():
    for i, t in enumerate(TICKETS, start=1):
        e = t["expect"]
        if e["outcome"] in ("deploy", "deploy_or_queue"):
            contract.make_request(action="deploy", ticket_id=i, app_name=e["app_name"],
                                  region=e["region"], team=e["team"])
