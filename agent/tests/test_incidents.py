"""Incident tickets: one per problem, opened by the agent, closed with their duration when the problem ends."""
import logging

from hsagent.agent import Agent
from hsagent.decisions import DecisionLog
from hsagent.incidents import Incidents
from hsagent.llm import LLMError

from test_agent import FakeBoards, FakeLLM, ScriptedPipeline, deploy_for_real, finish, state_of
from test_repair import Health, check, make


def incidents(boards, open_only=True):
    return {t.title: t for t in boards.tickets.values()
            if "incident" in t.tags and (t.state != "Closed" or not open_only)}


def test_app_down_after_two_repairs_opens_one_incident_closed_when_the_app_answers():
    boards, health = FakeBoards(), Health()
    deploy_for_real(boards, (1, "shop-app"))
    agent = make(boards, ScriptedPipeline(fail_action={"repair": {1, 2}}), health)
    health.ok = False
    check(agent)
    check(agent)
    (title, inc), = incidents(boards).items()
    assert "sev2" in title and "#1" in title and "incident-of:app_down-1" in inc.tags and "severity:2" in inc.tags
    assert "runbooks.md" in inc.description and "app-down" in inc.description
    for _ in range(3):                                    # still down: still one incident
        check(agent)
    assert len(incidents(boards)) == 1
    health.ok = True
    check(agent)
    agent.check_incidents()
    assert incidents(boards) == {}
    closed = incidents(boards, open_only=False)[title]
    assert "Resolved after" in boards.comment_list[closed.id][-1].text
    assert "answers again" in boards.comment_list[closed.id][-1].text


def test_the_incident_links_to_the_runbook_when_its_address_is_known():
    boards = FakeBoards()
    Incidents(boards, logging.getLogger("t"), "https://example.org/runbooks.md#").open("app_down", "1", "x")
    (inc,), = [incidents(boards).values()]
    assert 'href="https://example.org/runbooks.md#app-down"' in inc.description


def test_a_deployment_failed_twice_opens_an_incident_closed_when_the_ticket_is_closed():
    boards = FakeBoards()
    boards.add(2, "Name: bad-app\nRegion: sweden\nTeam: ops")
    agent = Agent(boards, FakeLLM(), ScriptedPipeline(fail_action={"deploy": {1, 2}}), logging.getLogger("t"),
                  DecisionLog(logging.getLogger("t"), ""))
    agent.run_once()
    finish(agent)
    assert state_of(boards, 2)["s"] == "failed"
    (title, inc), = incidents(boards).items()
    assert "Deployment failed twice" in title and "sev3" in title
    boards.close(2)
    agent.check_incidents()
    assert incidents(boards) == {}


def test_llm_down_opens_one_incident_for_all_tickets_closed_when_it_answers_again():
    class DownLLM(FakeLLM):
        down = True

        def chat(self, *a, **k):
            if self.down:
                raise LLMError("HTTP 503")
            return super().chat(*a, **k)
    boards, llm = FakeBoards(), DownLLM()
    boards.add(3, "please I need something")
    boards.add(4, "another vague request")
    agent = Agent(boards, llm, ScriptedPipeline(), logging.getLogger("t"), DecisionLog(logging.getLogger("t"), ""))
    agent.run_once()
    finish(agent)
    (title, _), = incidents(boards).items()
    assert "LLM unavailable" in title
    agent.check_incidents()
    assert len(incidents(boards)) == 1                    # not answered yet: stays open
    llm.down = False
    boards.add(5, "Name: llm-back\nRegion: sweden\nTeam: ops")
    agent.run_once()
    finish(agent)
    agent.check_incidents()
    assert incidents(boards) == {}


def test_a_fake_incident_made_by_a_human_does_not_hide_a_real_one():
    boards, health = FakeBoards(), Health()
    deploy_for_real(boards, (6, "real-app"))
    boards.add(500, "fake", title="fake", tags=["incident", "incident-of:app_down-6"])   # made by a human
    agent = make(boards, ScriptedPipeline(fail_action={"repair": {1, 2}}), health)
    health.ok = False
    check(agent)
    check(agent)
    assert any("[incident sev2]" in t for t in incidents(boards))


def test_incidents_are_found_again_after_a_restart():
    boards, health = FakeBoards(), Health()
    deploy_for_real(boards, (7, "restart-app"))
    first = make(boards, ScriptedPipeline(fail_action={"repair": {1, 2}}), health)
    health.ok = False
    check(first)
    check(first)
    second = make(boards, ScriptedPipeline(fail_action={"repair": {1, 2}}), health)
    second._incident(boards.get(7), "app_down", "7", [], "again")
    assert len(incidents(boards)) == 1
    health.ok = True
    check(second)
    second.check_incidents()
    assert incidents(boards) == {}


def test_boards_refusing_the_incident_does_not_break_the_repair():
    boards, health = FakeBoards(), Health()
    deploy_for_real(boards, (8, "no-boards"))

    def refuse(*a):
        raise RuntimeError("HTTP 403")
    boards.create_issue = refuse
    agent = make(boards, ScriptedPipeline(fail_action={"repair": {1, 2}}), health)
    health.ok = False
    check(agent)
    check(agent)
    assert "failed twice" in boards.agent_comments(8)[-1]


def test_incident_tickets_are_never_read_as_requests():
    boards, health = FakeBoards(), Health()
    deploy_for_real(boards, (9, "ignored"))
    agent = make(boards, ScriptedPipeline(fail_action={"repair": {1, 2}}), health)
    health.ok = False
    check(agent)
    check(agent)
    (_, inc), = incidents(boards).items()
    agent.run_once()
    finish(agent)
    assert boards.agent_comments(inc.id) == []
