"""A failed deletion is tried again, then handed to a human; its VM slot is freed only by a deletion that succeeds."""
import time

from test_agent import FakeBoards, ScriptedPipeline, deploy_for_real, make_m3_agent, state_of, tick


def closed_after_deploy(ticket_id, app, fail):
    boards = FakeBoards()
    deploy_for_real(boards, (ticket_id, app))
    boards.close(ticket_id)
    pipeline = ScriptedPipeline(fail_destroy=fail)
    agent = make_m3_agent(boards, pipeline)
    return boards, pipeline, agent


def incidents_of(boards, ticket_id, open_only=True):
    return [t for t in boards.tickets.values() if f"incident-of:destroy_failed-{ticket_id}" in t.tags
            and (t.state != "Closed" or not open_only)]


def test_not_tried_again_before_ten_minutes():
    boards, pipeline, agent = closed_after_deploy(80, "wait-app", {1, 2})
    tick(agent)
    tick(agent)
    assert pipeline.requests == ["80-destroy-1", "80-destroy-2"]
    assert "try again in 10 min" in boards.agent_comments(80)[-1]


def test_second_round_succeeds_and_frees_the_slot():
    boards, pipeline, agent = closed_after_deploy(81, "blip-app", {1, 2})
    agent.destroy_retry_s = 0
    tick(agent)
    assert state_of(boards, 81)["s"] == "destroy-failed" and agent._slots_used(exclude=0) == 1
    tick(agent)
    assert pipeline.requests == ["81-destroy-1", "81-destroy-2", "81-destroy-3"]
    texts = boards.agent_comments(81)
    assert any("Trying the deletion again (2 of 3)" in t for t in texts)
    assert state_of(boards, 81)["s"] == "destroyed" and agent._slots_used(exclude=0) == 0
    assert "dr" not in state_of(boards, 81) and incidents_of(boards, 81, open_only=False) == []


def test_three_failed_rounds_open_one_incident_and_stop():
    boards, pipeline, agent = closed_after_deploy(82, "stuck-app", set(range(1, 20)))
    agent.destroy_retry_s = 0
    for _ in range(6):
        tick(agent)
    assert len(pipeline.requests) == 6                               # 3 rounds of 2 runs, then nothing
    assert len(incidents_of(boards, 82)) == 1 and "sev2" in incidents_of(boards, 82)[0].title
    assert "deletion-failed" in incidents_of(boards, 82)[0].description
    assert "When they close it, I try once more" in boards.agent_comments(82)[-1]
    assert agent._slots_used(exclude=0) == 1                          # never freed on a guess


def test_closing_the_incident_gives_one_more_try_that_frees_the_slot():
    boards, pipeline, agent = closed_after_deploy(83, "fixed-app", set(range(1, 7)))
    agent.destroy_retry_s = 0
    for _ in range(4):
        tick(agent)
    (incident,) = incidents_of(boards, 83)
    boards.close(incident.id)                                         # a human fixed Azure
    tick(agent)
    assert pipeline.requests[-1] == "83-destroy-7"
    assert any("The incident is closed: I try the deletion again" in t for t in boards.agent_comments(83))
    assert state_of(boards, 83)["s"] == "destroyed" and agent._slots_used(exclude=0) == 0


def test_a_try_after_the_incident_that_fails_opens_a_new_incident_and_waits_again():
    boards, pipeline, agent = closed_after_deploy(84, "still-stuck", set(range(1, 20)))
    agent.destroy_retry_s = 0
    for _ in range(4):
        tick(agent)
    boards.close(incidents_of(boards, 84)[0].id)
    for _ in range(4):
        tick(agent)
    assert len(pipeline.requests) == 8 and len(incidents_of(boards, 84)) == 1
    assert len(incidents_of(boards, 84, open_only=False)) == 2


def test_boards_refusing_the_incident_never_starts_a_retry_loop():
    boards, pipeline, agent = closed_after_deploy(85, "no-incident", set(range(1, 20)))
    agent.destroy_retry_s = 0
    create = boards.create_issue

    def refuse(*a):
        raise RuntimeError("HTTP 403")
    boards.create_issue = refuse
    for _ in range(6):
        tick(agent)
    assert len(pipeline.requests) == 6 and incidents_of(boards, 85) == []
    boards.create_issue = create                                      # Boards is back: the incident is opened
    tick(agent)
    assert len(pipeline.requests) == 6 and len(incidents_of(boards, 85)) == 1


def test_a_reopened_ticket_is_not_deleted_again():
    boards, pipeline, agent = closed_after_deploy(86, "back-app", {1, 2})
    agent.destroy_retry_s = 0
    tick(agent)
    boards.tickets[86].state = "Active"
    tick(agent)
    assert not any(r.startswith("86-destroy-3") for r in pipeline.requests)


def test_rounds_are_kept_on_the_ticket_across_a_restart():
    boards, pipeline, first = closed_after_deploy(87, "restart-app", set(range(1, 20)))
    first.destroy_retry_s = 0
    tick(first)
    tick(first)
    second = make_m3_agent(boards, pipeline)
    second.destroy_retry_s = 0
    tick(second)
    tick(second)
    assert len(pipeline.requests) == 6 and len(incidents_of(boards, 87)) == 1


def test_the_incident_closes_itself_when_the_deletion_succeeds_after_all():
    boards, pipeline, agent = closed_after_deploy(88, "late-app", set(range(1, 7)))
    agent.destroy_retry_s = 0
    for _ in range(4):
        tick(agent)
    (incident,) = incidents_of(boards, 88)
    pipeline.fail_destroy = set()
    state = state_of(boards, 88)
    assert state["s"] == "destroy-failed"
    boards.close(incident.id)
    tick(agent)
    assert state_of(boards, 88)["s"] == "destroyed"
    agent.check_incidents()
    assert incidents_of(boards, 88) == []
