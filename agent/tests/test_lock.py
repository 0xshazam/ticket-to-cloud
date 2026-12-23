"""The lock: one active agent, takeover after a lost owner, release on stop."""
import logging
import threading

import pytest

from hsagent.agent import Agent
from hsagent.decisions import DecisionLog
from hsagent.lock import LEASE_S, BlobLock, Leadership, LockError

from test_agent import FakeBoards, FakeLLM, ScriptedPipeline, finish, state_of

URL = "https://st.blob.core.windows.net/agent?sv=2021-08-06&sig=SECRET"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Resp:
    def __init__(self, status, headers=None):
        self.status_code, self.headers = status, headers or {}


class FakeBlobStore:
    """Azure blob lease rules that matter here: one lease at a time, it expires, renew needs the same id."""

    def __init__(self, clock):
        self.clock, self.exists, self.lease, self.until, self.meta, self.down = clock, False, None, 0.0, {}, False

    def _leased(self):
        return self.lease is not None and self.clock() < self.until

    def put(self, url, headers, data, timeout):
        assert "sig=SECRET" in url and url.split("?")[0].endswith("/agent/leader")
        if self.down:
            import requests
            raise requests.ConnectionError("down")
        action = headers.get("x-ms-lease-action")
        if action is None and "comp=metadata" in url:
            if headers.get("x-ms-lease-id") != self.lease:
                return Resp(412)
            self.meta = {k: v for k, v in headers.items() if k.startswith("x-ms-meta-")}
            return Resp(200)
        if action is None:                                        # create the blob
            if self.exists:
                return Resp(409 if self._leased() else 412)
            self.exists = True
            return Resp(201)
        if not self.exists:
            return Resp(404)
        if action == "acquire":
            if self._leased() and self.lease != headers["x-ms-proposed-lease-id"]:
                return Resp(409)
            self.lease, self.until = headers["x-ms-proposed-lease-id"], self.clock() + int(headers["x-ms-lease-duration"])
            return Resp(201)
        if action == "renew":
            if self.lease != headers["x-ms-lease-id"]:
                return Resp(409)
            self.until = self.clock() + LEASE_S
            return Resp(200)
        if action == "release":
            if self.lease == headers["x-ms-lease-id"]:
                self.lease = None
            return Resp(200)
        raise AssertionError(action)

    def head(self, url, headers, timeout):
        if not self.exists:
            return Resp(404)
        return Resp(200, {"x-ms-lease-state": "leased" if self._leased() else "available",
                          "x-ms-meta-holder": self.meta.get("x-ms-meta-holder", "")})


def two_agents_on_one_lock():
    clock = Clock()
    store = FakeBlobStore(clock)
    log = logging.getLogger("test-lock")
    a = Leadership(BlobLock(URL, "laptop-a", session=store), log, clock=clock)
    b = Leadership(BlobLock(URL, "laptop-b", session=store), log, clock=clock)
    return clock, store, a, b


def test_only_one_agent_is_active_and_its_name_is_on_the_lock():
    clock, store, a, b = two_agents_on_one_lock()
    a.step()
    b.step()
    assert a.is_leader and not b.is_leader
    info = BlobLock(URL, session=store).info()
    assert info["state"] == "leased" and info["holder"] == "laptop-a"
    for _ in range(10):                                           # a keeps renewing: b never gets it
        clock.now += 15
        a.step()
        b.step()
        assert a.is_leader and not b.is_leader


def test_a_lost_owner_frees_the_lock_in_about_a_minute():
    clock, store, a, b = two_agents_on_one_lock()
    a.step()
    taken_at = None
    for second in range(0, 120, 15):                              # a disappears: no more renewals
        clock.now = 1000 + second
        b.step()
        if b.is_leader:
            taken_at = second
            break
    assert taken_at is not None and LEASE_S <= taken_at <= LEASE_S + 15
    clock.now += 1
    a.step()                                                       # a comes back: it learns it lost the lock
    assert not a.is_leader and b.is_leader


def test_an_owner_that_cannot_reach_azure_stops_acting_before_its_lease_could_expire():
    clock, store, a, b = two_agents_on_one_lock()
    a.step()
    store.down = True
    clock.now += 30
    a.step()
    assert a.is_leader                                            # still safe: the lease holds 60 s
    clock.now += 15                                               # 45 s without a renewal
    assert not a.is_leader                                        # stops acting before anyone else can start
    store.down = False
    clock.now += 20                                               # 65 s: the lease expired
    b.step()
    assert b.is_leader and not a.is_leader


def test_release_on_stop_lets_the_other_one_take_over_at_once():
    clock, store, a, b = two_agents_on_one_lock()
    a.step()
    a.release()
    b.step()
    assert b.is_leader and not a.is_leader


def test_lock_url_without_token_is_refused_and_the_token_is_masked_in_logs():
    with pytest.raises(LockError):
        BlobLock("https://st.blob.core.windows.net/agent")
    from hsagent.config import Config
    cfg = Config(llm_base_url="", llm_api_key="", llm_model="", azdo_org_url="", azdo_project="", azdo_pat="",
                 pipeline_name="app", result_artifact="result", fake_pipeline=True, poll_seconds=1, run_timeout_s=1,
                 log_level="INFO", lock_url=URL)
    assert "sv=2021-08-06&sig=SECRET" in cfg.secrets() and "SECRET" not in repr(cfg)


# The agent with the lock
def agent_with(boards, leadership, pipeline):
    log = logging.getLogger("test-lock")
    return Agent(boards, FakeLLM(), pipeline, log, DecisionLog(log, ""), leadership=leadership)


def test_the_standby_agent_does_nothing_and_the_active_one_deploys():
    clock, store, a, b = two_agents_on_one_lock()
    boards = FakeBoards()
    boards.add(1, "Name: locked-app\nRegion: sweden\nTeam: ops")
    pa, pb = ScriptedPipeline(), ScriptedPipeline()
    active, standby = agent_with(boards, a, pa), agent_with(boards, b, pb)
    a.step()
    b.step()
    standby.run_once()
    assert pb.requests == [] and boards.agent_comments(1) == []
    active.run_once()
    finish(active)
    assert pa.requests == ["1-deploy-1"] and state_of(boards, 1)["s"] == "deployed"
    assert len(boards.agent_comments(1)) == 3                     # one acknowledgement, never two


def test_after_a_takeover_the_new_agent_waits_for_the_same_run():
    clock, store, a, b = two_agents_on_one_lock()
    boards = FakeBoards()
    boards.add(2, "Name: handover\nRegion: sweden\nTeam: ops")
    from hsagent.pipeline import Interrupted

    class Dies(ScriptedPipeline):                                 # laptop a dies while the run goes on in Azure
        def run(self, request, logger, run_id=None, on_started=None):
            if run_id is None and on_started:
                on_started(4242)
            raise Interrupted("laptop a is gone")

    first = agent_with(boards, a, Dies())
    a.step()
    first.run_once()
    finish(first)
    assert state_of(boards, 2)["s"] == "deploying"
    clock.now += LEASE_S + 1
    b.step()
    pipeline = ScriptedPipeline()
    second = agent_with(boards, b, pipeline)
    second.run_once()
    finish(second)
    assert pipeline.resumed == [4242] and pipeline.requests == ["2-deploy-1"]   # same run, no second VM
    assert state_of(boards, 2)["s"] == "deployed"


def test_losing_the_lock_makes_the_agent_stop_waiting_for_its_runs():
    clock, store, a, b = two_agents_on_one_lock()
    boards = FakeBoards()
    agent = agent_with(boards, a, ScriptedPipeline())
    a.step()
    agent.run_once()
    assert not agent.pipeline.stop_event.is_set()
    store.lease = "someone-else"
    clock.now += 15
    a.step()
    agent.run_once()
    assert agent.pipeline.stop_event.is_set() and agent.active is False


def test_serve_releases_the_lock_when_stopped():
    clock, store, a, b = two_agents_on_one_lock()
    boards = FakeBoards()
    agent = agent_with(boards, a, ScriptedPipeline())
    agent.stopping.set()
    t = threading.Thread(target=agent.serve, args=(1,))
    t.start()
    t.join(5)
    assert not t.is_alive() and store.lease is None


def test_a_frozen_main_loop_stops_renewing_and_the_other_agent_takes_over():
    clock, store, a, b = two_agents_on_one_lock()
    silence = {"s": 0.0}
    a.silence = lambda: silence["s"]
    a.step()
    assert a.is_leader
    silence["s"] = 121                                           # the loop has not moved for 2 minutes
    clock.now += 15
    a.step()                                                      # the lock thread is alive, but does not renew
    assert not a.is_leader
    for _ in range(5):
        clock.now += 15
        a.step()
        b.step()
    assert b.is_leader and not a.is_leader
    silence["s"] = 0                                              # unfrozen: a is now the standby
    clock.now += 15
    a.step()
    assert not a.is_leader and b.is_leader


def test_workers_of_a_frozen_agent_stop_waiting_even_though_its_loop_never_runs():
    clock, store, a, b = two_agents_on_one_lock()
    agent = agent_with(FakeBoards(), a, ScriptedPipeline())
    a.step()
    assert not agent.pipeline.stop_event.is_set()
    a.silence = lambda: 200                                       # loop frozen: run_once never sets standby
    clock.now += 15
    a.step()
    assert agent.pipeline.stop_event.is_set() and not agent.standby.is_set()


def test_a_long_pass_is_not_taken_for_a_frozen_loop():
    clock, store, a, b = two_agents_on_one_lock()
    boards = FakeBoards()
    agent = agent_with(boards, a, ScriptedPipeline())
    agent.last_pass -= 500
    for i in range(3):
        boards.add(10 + i, "printer broken")
    a.step()
    agent.run_once()
    finish(agent)
    assert a.silence() < 5
