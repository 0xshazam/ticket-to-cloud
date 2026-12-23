"""Automatic repair: an app down for two checks is repaired, twice at most, then humans are alerted."""
import logging

from hsagent.agent import Agent
from hsagent.boards import Comment
from hsagent.decisions import DecisionLog
from hsagent import messages

from test_agent import ME, FakeBoards, FakeLLM, ScriptedPipeline, deploy_for_real, finish, state_of


class Health:
    def __init__(self):
        self.ok = True

    def __call__(self, url, timeout):
        ok = self.ok

        class R:
            status_code = 200 if ok else 502

            @staticmethod
            def json():
                return {"database": "ok"}
        return R()


def make(boards, pipeline, health, logs=None):
    log = logging.getLogger("test-repair")
    agent = Agent(boards, FakeLLM(), pipeline, log, DecisionLog(log, ""))
    agent.http_get = health
    return agent


def check(agent):
    agent.probe_apps()
    finish_work(agent)


def finish_work(agent):
    import time
    for _ in range(300):
        if not agent.inflight:
            return
        time.sleep(0.01)
    raise AssertionError("still working")


def test_one_failed_check_is_not_an_outage():
    boards, health, pipeline = FakeBoards(), Health(), ScriptedPipeline()
    deploy_for_real(boards, (1, "blip-app"))
    agent = make(boards, pipeline, health)
    health.ok = False
    check(agent)
    health.ok = True
    check(agent)
    health.ok = False
    check(agent)
    assert pipeline.requests == [] and state_of(boards, 1)["s"] == "deployed"


def test_app_down_twice_is_repaired_on_the_same_vm():
    boards, health, pipeline = FakeBoards(), Health(), ScriptedPipeline()
    deploy_for_real(boards, (2, "down-app"))
    agent = make(boards, pipeline, health)
    health.ok = False
    check(agent)
    check(agent)
    assert pipeline.requests == ["2-repair-1"]
    texts = boards.agent_comments(2)
    assert "has not answered for about 1 min" in "".join(texts) and "Repair in progress" in "".join(texts)
    assert "repaired and answers again" in texts[-1] and state_of(boards, 2)["s"] == "deployed"
    assert agent.app_up == {"down-app": 0}


def test_two_failed_repairs_alert_humans_once_and_the_app_coming_back_is_said(caplog):
    boards, health = FakeBoards(), Health()
    pipeline = ScriptedPipeline(fail_action={"repair": {1, 2, 3, 4}})
    deploy_for_real(boards, (3, "broken-app"))
    agent = make(boards, pipeline, health)
    health.ok = False
    with caplog.at_level(logging.ERROR):
        check(agent)
        check(agent)
    assert pipeline.requests == ["3-repair-1", "3-repair-2"]
    assert "failed twice" in boards.agent_comments(3)[-1] and str(state_of(boards, 3)["rx"]) == "1"
    assert any("incident.opened" in r.getMessage() for r in caplog.records)
    for _ in range(4):                                   # still down: no repair loop, no new comment
        check(agent)
    assert pipeline.requests == ["3-repair-1", "3-repair-2"] and "failed twice" in boards.agent_comments(3)[-1]
    health.ok = True                                     # fixed by a human
    check(agent)
    assert boards.agent_comments(3)[-1].count("answers again") == 1 and "rx" not in state_of(boards, 3)
    check(agent)
    assert boards.agent_comments(3)[-1].count("answers again") == 1


def test_a_new_outage_after_coming_back_gets_two_new_repairs_with_new_request_ids():
    boards, health = FakeBoards(), Health()
    pipeline = ScriptedPipeline(fail_action={"repair": {1, 2}})
    deploy_for_real(boards, (4, "again-app"))
    agent = make(boards, pipeline, health)
    health.ok = False
    check(agent)
    check(agent)
    health.ok = True
    check(agent)
    health.ok = False
    check(agent)
    check(agent)
    assert pipeline.requests == ["4-repair-1", "4-repair-2", "4-repair-3"]
    assert state_of(boards, 4)["s"] == "deployed" and "repaired" in boards.agent_comments(4)[-1]


def test_closed_or_paused_apps_are_not_repaired():
    boards, health, pipeline = FakeBoards(), Health(), ScriptedPipeline()
    deploy_for_real(boards, (5, "closed-app"), (6, "resolved-app"))
    boards.close(5)
    boards.close(6, "Resolved")
    agent = make(boards, pipeline, health)
    health.ok = False
    check(agent)
    check(agent)
    assert not any("repair" in r for r in pipeline.requests)


def test_a_repair_in_progress_is_resumed_after_a_restart():
    boards, health, pipeline = FakeBoards(), Health(), ScriptedPipeline()
    deploy_for_real(boards, (7, "resume-repair"))
    state = {**state_of(boards, 7), "s": "repairing", "pa": 1, "pa0": 1, "prun": 777}
    boards.comment_list[7].append(Comment(990, messages.lifecycle_started("en", "repair", 777, state), ME,
                                          "2026-12-20T9990", ME))
    boards.tickets[7].tags = [t for t in boards.tickets[7].tags if not t.startswith("agent:")] + ["agent:repairing"]
    agent = make(boards, pipeline, health)
    agent.run_once()
    finish(agent)
    assert pipeline.resumed == [777] and state_of(boards, 7)["s"] == "deployed"


def test_after_a_restart_an_app_given_up_is_still_watched_for_coming_back():
    boards, health = FakeBoards(), Health()
    pipeline = ScriptedPipeline(fail_action={"repair": {1, 2}})
    deploy_for_real(boards, (8, "watch-app"))
    first = make(boards, pipeline, health)
    health.ok = False
    check(first)
    check(first)
    assert str(state_of(boards, 8)["rx"]) == "1"
    second = make(boards, pipeline, health)              # new agent: its memory is empty
    health.ok = True
    check(second)
    assert "answers again" in boards.agent_comments(8)[-1]
