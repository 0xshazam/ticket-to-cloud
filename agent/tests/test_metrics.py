"""Metrics on /metrics: active, last pass, apps up, oldest ticket without URL."""
import logging
import urllib.request

from hsagent import metrics
from hsagent.agent import Agent
from hsagent.decisions import DecisionLog

from test_agent import FakeBoards, FakeLLM, ScriptedPipeline, deploy_for_real, finish
from test_lock import two_agents_on_one_lock


def make(boards, leadership=None):
    log = logging.getLogger("test-metrics")
    return Agent(boards, FakeLLM(), ScriptedPipeline(), log, DecisionLog(log, ""), leadership=leadership)


def value(text, name):
    return [line.split()[-1] for line in text.splitlines() if line.startswith(name) and not line.startswith("#")]


def test_apps_that_answer_and_one_that_does_not():
    boards = FakeBoards()
    deploy_for_real(boards, (1, "good-app"), (2, "down-app"))
    agent = make(boards)

    def health(url, timeout):
        class R:
            status_code = 503 if "203.0.113.9" in url else 200

            @staticmethod
            def json():
                return {"database": "ok"}
        return R()

    agent.probe_apps()                                      # reads the URLs once from the agent's comments
    agent.app_urls[2] = ("down-app", "http://203.0.113.9")
    agent.http_get = health
    agent.probe_apps()
    text = metrics.render(agent)
    assert 'hsagent_app_up{app="good-app"} 1' in text and 'hsagent_app_up{app="down-app"} 0' in text
    assert value(text, "hsagent_active") == ["1"]          # alone, without lock: it acts


def test_a_fake_deployed_tag_is_not_probed():
    boards = FakeBoards()
    boards.add(3, "Name: x\nRegion: sweden\nTeam: ops", tags=["agent:deployed", "app:fake"])
    agent = make(boards)
    agent.probe_apps()
    assert agent.app_up == {}


def test_oldest_ticket_without_url_counts_queued_and_new_but_not_questions():
    boards = FakeBoards()
    deploy_for_real(boards, (10, "slot-a"), (11, "slot-b"))
    boards.add(12, "Name: waits\nRegion: sweden\nTeam: ops")           # queued
    boards.add(13, "Name: only-a-name")                                 # a question: waits for a human
    agent = make(boards)
    agent.run_once()
    finish(agent)
    assert set(agent.waiting) == {10, 11, 12, 13}
    assert agent.waiting[12][1] == "" and agent.waiting[13][1] == ""   # state read before this pass's step
    agent2 = make(boards)
    agent2.run_once()
    finish(agent2)
    assert agent2.waiting[12][1] == "queued" and agent2.waiting[13][1] == "needs-info"
    assert agent2.oldest_without_url() > 0                              # ticket 12, created in the past
    boards.close(12)
    agent2.run_once()
    assert 12 not in agent2.waiting


def test_standby_only_says_it_is_alive():
    clock, store, a, b = two_agents_on_one_lock()
    boards = FakeBoards()
    active, standby = make(boards, a), make(boards, b)
    a.step()
    b.step()
    active.run_once()
    standby.run_once()
    text = metrics.render(standby)
    assert value(text, "hsagent_active") == ["0"] and value(text, "hsagent_last_pass_timestamp_seconds")
    assert value(text, "hsagent_app_up") == [] and value(text, "hsagent_oldest_ticket_without_url_seconds") == []
    assert value(metrics.render(active), "hsagent_active") == ["1"]


def test_metrics_are_served_on_slash_metrics_only():
    agent = make(FakeBoards())
    server = metrics.serve(agent, 0)
    port = server.server_address[1]
    try:
        body = urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=5).read().decode()
        assert "# TYPE hsagent_active gauge" in body and "hsagent_last_pass_timestamp_seconds" in body
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5)
            raise AssertionError("only /metrics")
        except urllib.error.HTTPError as err:
            assert err.code == 404
    finally:
        server.shutdown()
