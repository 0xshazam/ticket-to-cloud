"""The agent loop: one step per ticket at each pass."""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import requests

from . import contract, messages
from .boards import Boards, Ticket
from .decisions import DecisionLog
from .llm import LLM, LLMError
from .incidents import Incidents
from .lock import AnyEvent
from .log import event
from .pipeline import Interrupted
from .text import html_to_text, language
from .understand import read, rules_read

MAX_APPS = 2   # Rule of the platform, in code: the LLM or a ticket can never change it.
STATE = "agent:"
RESOLVED = "Resolved"      # a pause, not a closing. The Issue type has no Resolved: there, no pause
MAX_ATTEMPTS = 2           # only the agent retries, once (the pipeline never does)
RETRY_WINDOW_S = 15 * 60   # no second attempt after that: it could not finish within the 45 minutes
WORK_STATES = ("deploying", "destroying", "stopping", "starting", "repairing")       # a run may be going on: always resumed
SLOT_STATES = WORK_STATES + ("deployed", "failed", "destroy-failed", "pausing", "stopped", "start-failed")  # a VM may exist
END_STATES = ("deployed", "failed", "destroyed", "destroy-failed", "cancelled", "stopped", "start-failed")
WAIT_STATES = ("needs-info", "refused")
KNOWN_STATES = END_STATES + WAIT_STATES + WORK_STATES + ("queued", "pausing")
PROBE_S = 30   # how often the apps are checked
DOWN_CHECKS = 2  # failed checks in a row before a repair (about a minute)
MAX_REPAIRS = 2  # repairs per outage, then the platform team is alerted
DESTROY_RETRY_S = 600  # a failed deletion is tried again after 10 min
DESTROY_ROUNDS = 3     # rounds of deletion (each up to MAX_ATTEMPTS runs), then an incident
FRONT_URL = re.compile(r"FRONT_URL=(http://[0-9.]+)")
CYCLE_KEYS = ("run", "runs", "up", "st", "ru", "sp", "rs", "sf", "drun", "srun", "rrun", "ev", "rf")


def content_hash(ticket: Ticket) -> str:
    """Changes when a human edits the title or the description."""
    return hashlib.sha256(f"{ticket.title}\n{html_to_text(ticket.description)}".encode()).hexdigest()[:12]


class GuardRefused(Exception):
    """The rules in code, checked again just before a run starts, said no. Nothing was started."""
    def __init__(self, problem: str):
        super().__init__(problem)
        self.problem = problem


def next_attempt(state: dict, key: str) -> int:
    return int(state.get(key) or 0) + 1


def backup_name(path: str) -> str:
    """The pipeline gives a path; the request only takes the file name."""
    return (path or "").rstrip("/").rsplit("/", 1)[-1]


def cost_of(state: dict, now: float) -> dict | None:
    """Seconds running and stopped since the URLs were first posted, and the estimated price."""
    run_s = float(state.get("ru") or 0) + (now - int(state["up"]) if str(state.get("up", "")).isdigit() else 0)
    stop_s = float(state.get("sp") or 0) + (now - int(state["st"]) if str(state.get("st", "")).isdigit() else 0)
    if not run_s and not stop_s:
        return None
    eur = run_s / 3600 * messages.HOURLY_PRICE_EUR + stop_s / 3600 * messages.STOPPED_PRICE_EUR
    return {"run_s": run_s, "stop_s": stop_s, "eur": eur}


def ever_ran(state: dict) -> bool:
    return any(str(state.get(k, "")).strip() not in ("", "0") for k in ("up", "ru", "st"))


def epoch_of(iso: str) -> float:
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return float("inf")


def seconds_since(iso: str) -> int | None:
    try:
        return int(time.time() - datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())
    except (ValueError, AttributeError):
        return None


class Agent:
    http_get = staticmethod(requests.get)      # replaced in tests: no network
    def __init__(self, boards: Boards, llm: LLM, pipeline, logger: logging.Logger,
                 decisions: DecisionLog, heartbeat: Path | None = None, workers: int = MAX_APPS + 1,
                 resolved_delay_s: int = 7200, pause_file: Path | None = None, leadership=None,
                 runbook_url: str = ""):
        self.boards = boards
        self.llm = llm
        self.pipeline = pipeline
        self.logger = logger
        self.decisions = decisions
        self.heartbeat = heartbeat
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="deploy")
        self.inflight: set[int] = set()
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.resolved_delay_s = resolved_delay_s
        self.pause_file = pause_file
        self.paused = False
        self.leadership = leadership                # None: one agent only, no lock
        self.standby = threading.Event()           # set while another agent holds the lock
        self.active = None
        self.last_pass = time.time()               # moves at each pass and each ticket: a frozen loop is seen
        self.waiting: dict[int, tuple[str, str]] = {}   # open ticket -> (created, state), for the oldest without URL
        self.app_up: dict[str, int] = {}
        self.app_urls: dict[int, tuple[str, str]] = {}  # deployed ticket -> (app, front URL), read once
        self.probed_at = 0.0
        self.down: dict[int, int] = {}                  # deployed ticket -> failed checks in a row
        self.gave_up: set[int] = set()                  # repairs given up: watch for the app coming back
        self.incidents = Incidents(boards, logger, runbook_url)
        self.llm_ok_at = 0.0                            # last answer of the LLM: ends an llm_down incident
        self.destroy_retry_s = DESTROY_RETRY_S
        if leadership is not None:
            leadership.silence = lambda: time.time() - self.last_pass
        if pipeline is not None:
            # Stopping, on standby or lock lost (even with a frozen loop): stop waiting. The active agent resumes the runs.
            lost = (lambda: not leadership.is_leader) if leadership is not None else (lambda: False)
            pipeline.stop_event = AnyEvent(self.stopping, self.standby, lost)

    # Loop
    def serve(self, poll_seconds: int) -> None:
        event(self.logger, "agent.serving", poll_seconds=poll_seconds, max_apps=MAX_APPS,
              lock="on" if self.leadership else "off")
        if self.leadership:
            self.leadership.start(self.stopping)
        while not self.stopping.is_set():
            self.run_once()
            self.stopping.wait(poll_seconds)
        self.pool.shutdown(wait=True, cancel_futures=True)
        if self.leadership:
            self.leadership.release()               # the other agent takes over at its next try, not a minute later
        event(self.logger, "agent.stopped")

    def run_once(self) -> None:
        self.last_pass = time.time()
        if self.heartbeat:          # the loop is alive, even if Boards is down (liveness, not readiness)
            self.heartbeat.write_text(str(int(self.last_pass)))
        paused = bool(self.pause_file and self.pause_file.exists())
        if paused != self.paused:
            self.paused = paused
            event(self.logger, "agent.paused" if paused else "agent.resumed", logging.WARNING if paused else logging.INFO,
                  file=str(self.pause_file))
        if paused:
            return                  # no comment, no new run. Runs already started are still waited for and reported
        if self.leadership is not None:
            active = self.leadership.is_leader
            if active != self.active:
                self.active = active
                event(self.logger, "agent.active" if active else "agent.standby")
            if not active:
                self.standby.set()  # its workers stop waiting: the active agent resumes their runs
                return
            self.standby.clear()
        try:
            ids = self.boards.find_tickets()
        except Exception as exc:   # Boards down: try again at the next pass
            event(self.logger, "boards.error", logging.WARNING, detail=str(exc))
            return
        for ticket_id in ids:
            self.last_pass = time.time()           # a long pass (LLM retries) is not a frozen loop
            if self.stopping.is_set():
                return
            if self._busy(ticket_id):
                continue
            try:
                self.process(ticket_id)
            except LLMError as exc:
                event(self.logger, "llm.error", logging.WARNING, ticket=ticket_id, detail=str(exc))
            except Exception as exc:
                event(self.logger, "ticket.error", logging.ERROR, ticket=ticket_id, kind=type(exc).__name__, detail=str(exc))
        for gone in set(self.waiting) - set(ids):
            self.waiting.pop(gone, None)
        try:
            self.check_lifecycle()
        except Exception as exc:
            event(self.logger, "lifecycle.error", logging.ERROR, kind=type(exc).__name__, detail=str(exc))
        if time.time() - self.probed_at >= PROBE_S:
            try:
                self.probe_apps()
            except Exception as exc:
                event(self.logger, "probe.error", logging.WARNING, kind=type(exc).__name__, detail=str(exc))
            try:
                self.check_incidents()
            except Exception as exc:
                event(self.logger, "incident.error", logging.WARNING, kind=type(exc).__name__, detail=str(exc)[:200])

    # Metrics
    def oldest_without_url(self) -> float:
        """Requests the agent took (new, deploying or queued) and that have no URL yet. Questions wait for humans."""
        ages = [seconds_since(created) or 0 for created, s in self.waiting.values() if s in ("", "deploying", "queued")]
        return max(ages, default=0)

    def probe_apps(self) -> None:
        """GET /health of every deployed app. The URL comes from the agent's own comment, read once per ticket."""
        self.probed_at = time.time()
        deployed = set(self.boards.find_with_tag(STATE + "deployed"))
        for gone in set(self.app_urls) - deployed:
            self.app_urls.pop(gone)
        for gone in set(self.down) - deployed:
            self.down.pop(gone)
        up = {}
        for tid in sorted(deployed):
            if tid not in self.app_urls:
                mine, _, state = self.history(tid)
                urls = [m for c in mine for m in FRONT_URL.findall(c.text)]
                if state.get("s") != "deployed" or not urls or not state.get("app"):
                    continue                           # a tag alone is not trusted
                self.app_urls[tid] = (state["app"], urls[-1])
                if state.get("rx"):
                    self.gave_up.add(tid)              # after a restart: still watch for the app coming back
            app, url = self.app_urls[tid]
            try:
                r = self.http_get(f"{url}/health", timeout=3)
                up[app] = int(r.status_code == 200 and r.json().get("database") == "ok")
            except (requests.RequestException, ValueError):
                up[app] = 0
            self._watch(tid, bool(up[app]))
        self.app_up = up

    def _watch(self, tid: int, ok: bool) -> None:
        """App down for DOWN_CHECKS checks: repair it. Back up after repairs were given up: say so."""
        was_down = self.down.get(tid, 0)
        self.down[tid] = 0 if ok else was_down + 1
        if self._busy(tid) or (ok and not was_down and tid not in self.gave_up):
            return
        if not ok and self.down[tid] < DOWN_CHECKS:
            return
        ticket = self.boards.get(tid)
        if ticket.closed or ticket.state == RESOLVED:
            return                                      # deleted or paused soon: nothing to repair
        state = self.verified_state(tid)
        if state.get("s") != "deployed":
            return
        lang = state.get("lang", "en")
        if ok:
            if state.get("rx"):                         # repairs had been given up, and it answers again
                new = {**state}
                new.pop("rx", None)
                self.boards.add_comment(tid, messages.app_back(lang, new))
                event(self.logger, "app.back", ticket=tid, app=state.get("app"))
            self.gave_up.discard(tid)
            return
        if state.get("rx"):
            self.gave_up.add(tid)
            return                                      # already given up: the platform team has it
        n = next_attempt(state, "pa")
        new = {**state, "s": "repairing", "pa": n, "pa0": n}
        new.pop("prun", None)
        self.boards.add_comment(tid, messages.repairing(lang, self.down[tid] * PROBE_S, new))
        self._mirror(ticket, new)
        event(self.logger, "app.down", ticket=tid, app=state.get("app"), failed_checks=self.down[tid])
        self.down[tid] = 0
        self._start(ticket, new, self._repair)

    # Trusted state
    def history(self, ticket_id: int):
        """(agent comments, human comments, state of the latest agent comment)."""
        me = self.boards.whoami()
        comments = self.boards.comments(ticket_id)
        mine = [c for c in comments if messages.is_agent_comment(c, me)]
        humans = [c for c in comments if not messages.is_agent_comment(c, me)]
        state = messages.decode_state(mine[-1].text) if mine else {}
        return mine, humans, state

    def verified_state(self, ticket_id: int) -> dict:
        return self.history(ticket_id)[2]

    # One open ticket
    def process(self, ticket_id: int) -> str:
        """Look at one ticket and do at most one step. Returns what was done, for logs and tests."""
        ticket = self.boards.get(ticket_id)
        mine, humans, state = self.history(ticket_id)
        s = state.get("s", "")
        self.waiting[ticket_id] = (ticket.created, s)

        if (mine and not s) or (s and s not in KNOWN_STATES):
            # Unknown state: never restart the ticket.
            event(self.logger, "ticket.unknown_state", logging.WARNING, ticket=ticket_id, state=s or "none")
            return "unknown-state"
        lang = state.get("lang", "en")
        if s in WORK_STATES:
            if s == "deploying":
                self._start(ticket, state, self._deploy)
                return "resumed"
            return "nothing"                          # resumed by check_lifecycle, whatever the ticket state
        if s == "pausing":                            # Resolved, then Active again before the delay
            new = {**state, "s": "deployed"}
            new.pop("rs", None)
            self.boards.add_comment(ticket.id, messages.pause_cancelled(lang, new))
            self._mirror(ticket, new)
            return "pause-cancelled"
        if s == "stopped":                            # paused, and the ticket is active again
            n = next_attempt(state, "ra")
            new = {**state, "s": "starting", "ra": n, "ra0": n}
            new.pop("rrun", None)
            self.boards.add_comment(ticket.id, messages.starting(lang, new))
            self._mirror(ticket, new)
            self._start(ticket, new, self._start_app)
            return "starting"
        if s in ("destroyed", "cancelled"):           # a closed ticket opened again
            return self._reopen(ticket, state)
        if s == "deployed" and state.get("d") != content_hash(ticket):
            new = {**state, "d": content_hash(ticket)}
            self.boards.add_comment(ticket.id, messages.edited_after_deploy(lang, state.get("app", ""), new))
            event(self.logger, "ticket.edited_after_deploy", ticket=ticket_id)
            return "edited"
        if s in END_STATES:
            return "nothing"
        if s == "queued":
            if self._slots_used(exclude=ticket_id) >= MAX_APPS:
                self._make_room(exclude=ticket_id)
                return "still-queued"
            state = {**state, "s": "deploying", "a": next_attempt(state, "a"), "t0": int(time.time())}
            state["a0"] = state["a"]
            self.boards.add_comment(ticket.id, messages.dequeued(lang, state))
            self._mirror(ticket, state)
            self._start(ticket, state, self._deploy)
            return "dequeued"
        if s in WAIT_STATES:
            answered = any((c.created, c.id) > (mine[-1].created, mine[-1].id) for c in humans)
            edited = state.get("d") != content_hash(ticket)
            if not answered and not edited:
                return "waiting"

        first_reply = not mine
        text = "\n\n".join([f"Title: {ticket.title}", html_to_text(ticket.description)] +
                           [f"Comment {i}: {html_to_text(c.text)}" for i, c in enumerate(humans, 1)])
        lang = language(text)
        asked = s == "needs-info"
        question = html_to_text(mine[-1].text).split(messages.MARKER)[0].strip() if asked else ""
        proposals = {k[2:]: v for k, v in state.items() if k.startswith("p_")} if asked else {}
        simple = False
        try:
            decision, info = read(self.llm, text, names_in_use=self._names_in_use(exclude=ticket_id), lang=lang,
                                  platform_question=question, proposals=proposals)
            self.llm_ok_at = time.time()
        except LLMError as exc:
            # LLM down: simple rules.
            event(self.logger, "llm.unavailable", logging.WARNING, ticket=ticket_id, detail=str(exc)[:160])
            self._incident(None, "llm_down", "", [], f"The LLM did not answer after its retries: {str(exc)[:160]}. "
                           "Requests are read with simple rules; the others get one question in a fixed format.")
            decision, info, simple = rules_read(text, names_in_use=self._names_in_use(exclude=ticket_id), lang=lang), \
                {"model": "rules", "latency_ms": None}, True
            if decision.outcome == "ask" and s == "needs-info" and state.get("fb"):
                return "waiting"                     # already asked in the simple format: wait for a human
        lang = decision.language
        self.decisions.write(ticket_id, decision, model=info.get("model"), latency_ms=info.get("latency_ms"))
        base = {"d": content_hash(ticket), "lang": lang}

        if decision.outcome == "refuse":
            new = {"s": "refused", **base}
            self.boards.add_comment(ticket_id, messages.refuse(lang, decision.reason, new, decision.manipulation))
            outcome = "refused"
        elif decision.outcome == "ask":
            new = {"s": "needs-info", **base}
            if simple:
                new["fb"] = 1                        # asked while the LLM was down
            if "region_not_allowed" in decision.problems:
                new["p_region"] = contract.ALLOWED_REGION     # what "Oui" will mean in the answer
            values = {"app_name": (decision.raw.get("app_name") or {}).get("value") or ""}
            self.boards.add_comment(ticket_id, messages.ask(lang, decision.missing, decision.problems,
                                                            decision.suggestion, values, new, simple=simple))
            outcome = "asked"
        else:
            fields = {"app": decision.fields["app_name"], "team": decision.fields["team"]}
            if self._slots_used(exclude=ticket_id) >= MAX_APPS:
                new = {"s": "queued", **base, **fields}
                self._queue(ticket, new, authority=decision.manipulation == "authority")
                outcome = "queued"
            else:
                new = {"s": "deploying", **base, **fields, "a": 1, "a0": 1, "t0": int(time.time())}
                self.boards.add_comment(ticket_id, messages.deploying(lang, decision.fields, decision.quotes,
                                                                     decision.manipulation == "authority",
                                                                     decision.converted, new))
                outcome = "deploying"
        self._mirror(ticket, new)
        if first_reply:
            self._timing(ticket, "first_reply")      # the question, or the acknowledgement
        if outcome == "deploying":
            self._start(ticket, new, self._deploy)
        return outcome

    # Queue and reopening
    def _queue(self, ticket: Ticket, new: dict, authority: bool = False) -> None:
        position = len([t for t in self.boards.find_with_tag(STATE + "queued")
                        if t != ticket.id and self.verified_state(t).get("s") == "queued"]) + 1
        self.boards.add_comment(ticket.id, messages.queued(new.get("lang", "en"), position, MAX_APPS, new, authority))
        event(self.logger, "ticket.queued", ticket=ticket.id, position=position, authority=authority)
        self._make_room(exclude=ticket.id)

    def _make_room(self, exclude: int) -> None:
        """Deletes the app paused for the longest, after a backup."""
        if self._verified_with(("destroying",), exclude):
            return                                     # a slot is already being freed
        paused = sorted(((int(st.get("st") or 0), tid, st) for tid, st in self._verified_with(("stopped",), exclude).items()
                         if not self._busy(tid)), key=lambda x: (x[0], x[1]))
        if not paused:
            return
        _, tid, state = paused[0]
        ticket = self.boards.get(tid)
        n = next_attempt(state, "da")
        new = {**state, "s": "destroying", "da": n, "da0": n, "ev": 1}
        new.pop("drun", None)
        self.boards.add_comment(tid, messages.destroying(state.get("lang", "en"), state.get("app", ""), new,
                                                         backup=True, evicted=True))
        self._mirror(ticket, new)
        event(self.logger, "ticket.evicted", ticket=tid, for_ticket=exclude)
        self._start(ticket, new, self._destroy)

    def _reopen(self, ticket: Ticket, state: dict) -> str:
        """Deploys a deleted app again, with its data."""
        lang = state.get("lang", "en")
        backup = state.get("bk", "") if state.get("s") == "destroyed" else ""
        new = {k: v for k, v in state.items() if k not in CYCLE_KEYS}
        new.update({"s": "deploying", "d": content_hash(ticket)})
        if backup:
            new["rf"] = backup
        if self._slots_used(exclude=ticket.id) >= MAX_APPS:
            new["s"] = "queued"
            self.boards.add_comment(ticket.id, messages.reopening(lang, new.get("app", ""), backup, new))
            self._mirror(ticket, new)
            self._queue(ticket, new)
            event(self.logger, "ticket.reopened", ticket=ticket.id, restore_from=backup or None, queued=True)
            return "reopened-queued"
        new.update({"a": next_attempt(state, "a"), "t0": int(time.time())})
        new["a0"] = new["a"]
        self.boards.add_comment(ticket.id, messages.reopening(lang, new.get("app", ""), backup, new))
        self._mirror(ticket, new)
        event(self.logger, "ticket.reopened", ticket=ticket.id, restore_from=backup or None, queued=False)
        self._start(ticket, new, self._deploy)
        return "reopened"

    # Tickets the open-ticket query does not return: closed, Resolved, or with a run going on
    def check_lifecycle(self) -> None:
        """Follows closed, resolved and running tickets."""
        seen: set[int] = set()
        now = time.time()
        for s in WORK_STATES + ("deployed", "failed", "queued", "pausing", "stopped", "start-failed", "destroy-failed"):
            for tid in self.boards.find_with_tag(STATE + s):
                if tid in seen or self._busy(tid):
                    continue
                seen.add(tid)
                ticket = self.boards.get(tid)
                resolved = ticket.state == RESOLVED
                if s not in WORK_STATES and not ticket.closed and not resolved:
                    continue                           # open: process() handles it. Comments read only when needed
                state = self.verified_state(tid)
                real = state.get("s")
                if real != s:
                    event(self.logger, "ticket.untrusted_tags", logging.WARNING, ticket=tid, claimed=s)
                    continue
                lang = state.get("lang", "en")
                if real in WORK_STATES:
                    self._start(ticket, state, {"deploying": self._deploy, "destroying": self._destroy,
                                                "stopping": self._stop, "starting": self._start_app,
                                                "repairing": self._repair}[real])
                elif real == "queued":                 # closed or resolved before its turn
                    new = {**state, "s": "cancelled"}
                    self.boards.add_comment(tid, messages.cancelled(lang, new))
                    self._mirror(ticket, new)
                    event(self.logger, "ticket.cancelled", ticket=tid)
                elif real == "destroy-failed":
                    if ticket.closed:
                        self._retry_destroy(ticket, state, now)
                elif ticket.closed:                    # a VM may exist: back it up if the app ever ran, then delete
                    n = next_attempt(state, "da")
                    new = {**state, "s": "destroying", "da": n, "da0": n}
                    for k in ("drun", "ev", "dr", "df"):
                        new.pop(k, None)
                    self.boards.add_comment(tid, messages.destroying(lang, state.get("app", ""), new, backup=ever_ran(state)))
                    self._mirror(ticket, new)
                    self._timing(ticket, "destroy_requested")
                    self._start(ticket, new, self._destroy)
                elif real == "deployed" and not state.get("sf"):
                    new = {**state, "s": "pausing", "rs": int(now)}
                    self.boards.add_comment(tid, messages.pausing(lang, state.get("app", ""), self.resolved_delay_s, new))
                    self._mirror(ticket, new)
                    event(self.logger, "ticket.pausing", ticket=tid, delay_s=self.resolved_delay_s)
                elif real == "pausing" and now - int(state.get("rs") or now) >= self.resolved_delay_s:
                    n = next_attempt(state, "sa")
                    new = {**state, "s": "stopping", "sa": n}
                    new.pop("srun", None)
                    self._mirror(ticket, new)          # the comment comes with the run id
                    self._start(ticket, new, self._stop)

    def _retry_destroy(self, ticket: Ticket, state: dict, now: float) -> None:
        """A failed deletion keeps its slot until a deletion succeeds: Terraform has then confirmed nothing is left.
        Tried again 10 min later, DESTROY_ROUNDS rounds; then only when a human closes the incident."""
        rounds = int(state.get("dr") or 1)
        if now - int(state.get("df") or 0) < self.destroy_retry_s:
            return
        if rounds >= DESTROY_ROUNDS:                    # a human has it: only the closed incident of this failure counts
            mine = self.incidents.all_of(f"destroy_failed-{ticket.id}")
            last = mine[-1] if mine else None
            if last is None or epoch_of(last.created) < int(state.get("df") or 0) - 120:
                self._incident(ticket, "destroy_failed", str(ticket.id), [],
                               f"Deleting {state.get('app', '')} failed in {rounds} rounds. Its VM slot stays reserved. "
                               "Close this incident once fixed: the agent then tries the deletion once more.")
                return                                  # no incident for this failure yet (Boards refused it)
            if not last.closed:
                return
        n = next_attempt(state, "da")
        new = {**state, "s": "destroying", "da": n, "da0": n}
        for k in ("drun", "ev"):
            new.pop(k, None)
        lang = state.get("lang", "en")
        self.boards.add_comment(ticket.id, messages.destroy_retrying(lang, rounds + 1, DESTROY_ROUNDS, new))
        self._mirror(ticket, new)
        event(self.logger, "destroy.retry", ticket=ticket.id, round=rounds + 1, after_incident=rounds >= DESTROY_ROUNDS)
        self._start(ticket, new, self._destroy)

    check_closed = check_lifecycle

    # Work in a thread, so the loop keeps answering other tickets
    def _busy(self, ticket_id: int) -> bool:
        with self.lock:
            return ticket_id in self.inflight

    def _start(self, ticket: Ticket, state: dict, work) -> None:
        with self.lock:
            if ticket.id in self.inflight:
                return
            self.inflight.add(ticket.id)
        self.pool.submit(self._guarded, work, ticket, state)

    def _guarded(self, work, ticket: Ticket, state: dict) -> None:
        try:
            work(ticket, state)
        except Interrupted:
            event(self.logger, "work.interrupted", ticket=ticket.id, state=state.get("s"))
        except Exception as exc:
            # The next pass finds the same run again.
            event(self.logger, "work.error", logging.ERROR, ticket=ticket.id, kind=type(exc).__name__, detail=str(exc))
        finally:
            with self.lock:
                self.inflight.discard(ticket.id)

    def _run(self, ticket: Ticket, state: dict, action: str, attempt: int, run_key: str, started_msg,
             backup: bool = False, restore_from: str = "") -> dict:
        """One pipeline run, resumed if it already exists."""
        lang = state.get("lang", "en")
        request = contract.make_request(action=action, ticket_id=ticket.id, app_name=state["app"], attempt=attempt,
                                        region=contract.ALLOWED_REGION, team=state.get("team", ""),
                                        backup=backup, restore_from=restore_from)
        known = str(state.get(run_key, ""))
        if not known:
            self._guard(ticket, state, request)      # a run already started is only waited for
        event(self.logger, f"{action}.start", ticket=ticket.id, request_id=request["request_id"], known_run=known or None)

        def save_run(run_id: int) -> None:
            state[run_key] = run_id
            if run_key == "run":
                state["runs"] = ",".join(filter(None, [state.get("runs", ""), str(run_id)]))
            self.boards.add_comment(ticket.id, started_msg(lang, run_id, state))
            self._mirror(self.boards.get(ticket.id), state)
            self._timing(ticket, f"{action}_run_started")

        return self.pipeline.run(request, self.logger, run_id=int(known) if known.isdigit() else None,
                                 on_started=save_run)

    def _guard(self, ticket: Ticket, state: dict, request: dict) -> None:
        """Checks the rules again just before Azure."""
        problem = ""
        if request["action"] == "deploy" and self._slots_used(exclude=ticket.id) >= MAX_APPS:
            problem = "slots_full"
        elif request["action"] == "deploy" and request["region"] != contract.ALLOWED_REGION:
            problem = "region_not_allowed"
        elif request["app_name"] in self._names_in_use(exclude=ticket.id):
            problem = "app_name_taken"           # another ticket owns this app: never touch it
        elif state.get("app") != request["app_name"] or request["ticket_id"] != ticket.id:
            problem = "invalid_request"
        if problem:
            event(self.logger, "guard.refused", logging.WARNING, ticket=ticket.id, action=request["action"],
                  app=request["app_name"], problem=problem)
            raise GuardRefused(problem)

    def _refused_by_guard(self, ticket: Ticket, state: dict, problem: str) -> None:
        lang = state.get("lang", "en")
        if problem == "slots_full" and state.get("s") == "deploying":
            new = {**state, "s": "queued"}           # lost a race for the last slot: wait, nothing was started
            new.pop("run", None)
            self._mirror(self.boards.get(ticket.id), new)
            self._queue(ticket, new)
            return
        back = {"deploying": "failed", "starting": "start-failed", "stopping": "deployed", "destroying": "destroy-failed",
                "repairing": "deployed"}
        new = {**state, "s": back.get(state.get("s"), "failed"), "g": problem}
        self.boards.add_comment(ticket.id, messages.guard_refused(lang, problem, new))
        self._mirror(self.boards.get(ticket.id), new)

    def _deploy(self, ticket: Ticket, state: dict) -> None:
        state = dict(state)
        lang = state.get("lang", "en")
        while True:
            attempt = int(state.get("a", 1))
            restore = state.get("rf", "")
            try:
                result = self._run(ticket, state, "deploy", attempt, "run", messages.run_started, restore_from=restore)
            except GuardRefused as refused:
                self._refused_by_guard(ticket, state, refused.problem)
                return
            state["run"] = result["run_id"]
            event(self.logger, "deploy.end", ticket=ticket.id, attempt=attempt, status=result["status"],
                  run_id=result["run_id"], failed_stage=result["failed_stage"], duration_s=result.get("duration_s"))
            if result["status"] == "succeeded" and result["front_url"]:
                final = {**state, "s": "deployed", "up": int(time.time())}
                final.pop("rf", None)
                self.boards.add_comment(ticket.id, messages.deployed(lang, result["front_url"], result["api_url"], final,
                                                                     restored=restore))
                if restore:
                    event(self.logger, "ticket.restored", ticket=ticket.id, backup=restore,
                          seconds=int(time.time()) - int(state.get("t0") or time.time()))
                self._mirror(self.boards.get(ticket.id), final)
                self._timing(ticket, "urls_posted")
                return
            stage = result["failed_stage"] or "unknown"
            elapsed = time.time() - int(state.get("t0") or time.time())
            tries = attempt - int(state.get("a0") or 1) + 1
            if (tries < MAX_ATTEMPTS and stage != "timeout" and elapsed < RETRY_WINDOW_S
                    and not self.boards.get(ticket.id).closed):   # closed meanwhile: deleting comes next, not a retry
                state = {**state, "a": attempt + 1}
                state.pop("run", None)
                self.boards.add_comment(ticket.id, messages.retrying(lang, stage, state))
                event(self.logger, "deploy.retry", ticket=ticket.id, attempt=attempt + 1, after_stage=stage)
                continue
            final = {**state, "s": "failed"}
            runs = (state.get("runs") or str(result["run_id"])).split(",")
            self.boards.add_comment(ticket.id, messages.failed(lang, runs, stage, tries, final))
            self._mirror(self.boards.get(ticket.id), final)
            self._timing(ticket, "failed")
            if tries >= 2:
                self._incident(ticket, "deploy_failed", str(ticket.id), runs,
                               f"The deployment of {state.get('app', '')} failed {tries} times, last at stage {stage}.")
            return

    def _destroy(self, ticket: Ticket, state: dict) -> None:
        state = dict(state)
        lang = state.get("lang", "en")
        backup = ever_ran(state)
        runs = []
        while True:
            attempt = int(state.get("da", 1))
            try:
                result = self._run(ticket, state, "destroy", attempt, "drun", messages.destroy_started, backup=backup)
            except GuardRefused as refused:
                self._refused_by_guard(ticket, state, refused.problem)
                return
            runs.append(result["run_id"])
            event(self.logger, "destroy.end", ticket=ticket.id, attempt=attempt, status=result["status"], backup=backup,
                  run_id=result["run_id"], failed_stage=result["failed_stage"], backup_path=result.get("backup_path", ""))
            if result["status"] == "succeeded":
                now = time.time()
                cost = cost_of(state, now)
                kept = backup_name(result.get("backup_path", "")) if backup else ""
                final = {**state, "s": "destroyed"}
                for k in ("up", "st", "dr", "df"):
                    final.pop(k, None)
                if cost:
                    final.update({"ru": int(cost["run_s"]), "sp": int(cost["stop_s"])})
                if kept:
                    final["bk"] = kept
                self.boards.add_comment(ticket.id, messages.destroyed(lang, state.get("app", ""), cost, final, backup=kept))
                self._mirror(self.boards.get(ticket.id), final)
                event(self.logger, "ticket.cost", ticket=ticket.id, **({k: round(v, 3) for k, v in cost.items()} if cost else {}))
                self._timing(ticket, "destroyed")
                return
            if attempt - int(state.get("da0") or 1) + 1 < MAX_ATTEMPTS:
                state = {**state, "da": attempt + 1}
                state.pop("drun", None)
                continue
            rounds = int(state.get("dr") or 0) + 1
            final = {**state, "s": "destroy-failed", "dr": rounds, "df": int(time.time())}
            left = max(0, DESTROY_ROUNDS - rounds)
            self.boards.add_comment(ticket.id, messages.destroy_failed(lang, runs, final, stage=result["failed_stage"],
                                                                       retry_min=self.destroy_retry_s // 60 if left else 0))
            self._mirror(self.boards.get(ticket.id), final)
            event(self.logger, "destroy.failed", logging.WARNING, ticket=ticket.id, round=rounds, stage=result["failed_stage"])
            if not left:
                self._incident(ticket, "destroy_failed", str(ticket.id), runs,
                               f"Deleting {state.get('app', '')} failed in {rounds} rounds, last at stage "
                               f"{result['failed_stage'] or 'unknown'}. Its VM slot stays reserved. Close this incident "
                               "once fixed: the agent then tries the deletion once more.")
            return

    def _stop(self, ticket: Ticket, state: dict) -> None:
        """Pauses the VM and keeps the data."""
        state = dict(state)
        lang = state.get("lang", "en")
        attempt = int(state.get("sa", 1))
        try:
            result = self._run(ticket, state, "stop", attempt, "srun",
                               lambda lg, run_id, st: messages.lifecycle_started(lg, "stop", run_id, st))
        except GuardRefused as refused:
            self._refused_by_guard(ticket, {**state, "sf": 1}, refused.problem)
            return
        event(self.logger, "stop.end", ticket=ticket.id, status=result["status"], run_id=result["run_id"],
              failed_stage=result["failed_stage"])
        now = int(time.time())
        if result["status"] == "succeeded":
            final = {**state, "s": "stopped", "st": now}
            if str(state.get("up", "")).isdigit():
                final["ru"] = int(state.get("ru") or 0) + now - int(state["up"])
            final.pop("up", None)
            final.pop("rs", None)
            self.boards.add_comment(ticket.id, messages.stopped(lang, final))
        else:
            final = {**state, "s": "deployed", "sf": 1}   # still running: not paused again until a human looks
            final.pop("rs", None)
            self.boards.add_comment(ticket.id, messages.lifecycle_failed(lang, "stop", [result["run_id"]], final))
        self._mirror(self.boards.get(ticket.id), final)

    def _repair(self, ticket: Ticket, state: dict) -> None:
        """Same VM, app installed again and tested. Never Terraform: a lost VM must not come back empty."""
        state = dict(state)
        lang = state.get("lang", "en")
        runs = []
        while True:
            attempt = int(state.get("pa", 1))
            try:
                result = self._run(ticket, state, "repair", attempt, "prun",
                                   lambda lg, run_id, st: messages.lifecycle_started(lg, "repair", run_id, st))
            except GuardRefused as refused:
                self._refused_by_guard(ticket, state, refused.problem)
                return
            runs.append(result["run_id"])
            event(self.logger, "repair.end", ticket=ticket.id, attempt=attempt, status=result["status"],
                  run_id=result["run_id"], failed_stage=result["failed_stage"])
            if result["status"] == "succeeded":
                final = {**state, "s": "deployed"}
                final.pop("rx", None)
                self.boards.add_comment(ticket.id, messages.repaired(lang, final))
                self._mirror(self.boards.get(ticket.id), final)
                return
            if attempt - int(state.get("pa0") or 1) + 1 < MAX_REPAIRS and not self.boards.get(ticket.id).closed:
                state = {**state, "pa": attempt + 1}
                state.pop("prun", None)
                continue
            final = {**state, "s": "deployed", "rx": 1}     # given up for this outage: humans take it
            self.boards.add_comment(ticket.id, messages.repair_failed(lang, runs, final))
            self._mirror(self.boards.get(ticket.id), final)
            self.gave_up.add(ticket.id)
            self._incident(ticket, "app_down", str(ticket.id), runs,
                           f"The app {state.get('app', '')} does not answer /health with its database. "
                           f"Two repairs (same VM, app installed again) failed. Data is still on the VM.")
            return

    def _incident(self, ticket: Ticket | None, kind: str, subject: str, runs: list, details: str) -> None:
        """The platform team must act. Never breaks the agent's own work: Boards down only loses the ticket."""
        runs_text = f" Runs: {', '.join(str(r) for r in runs if r)}." if runs else ""
        try:
            self.incidents.open(kind, subject, details + runs_text, ticket.id if ticket else None)
        except Exception as exc:
            event(self.logger, "incident.error", logging.ERROR, kind=kind, detail=f"{type(exc).__name__}: {exc}"[:200])

    def check_incidents(self) -> None:
        """Close the agent's incidents whose problem has ended. Read from Boards: survives restarts."""
        for key, inc in self.incidents.open_ones().items():
            kind, _, subject = key.partition("-")
            why = ""
            if kind == "llm_down":
                if self.llm_ok_at and self.llm_ok_at >= epoch_of(inc.created):   # answered since it was opened
                    why = "the LLM answers again"
            elif subject.isdigit():
                tid = int(subject)
                try:
                    ticket = self.boards.get(tid)
                except Exception:
                    ticket = None
                state = self.verified_state(tid) if ticket else {}
                if kind == "destroy_failed":
                    if state.get("s") == "destroyed":
                        why = "the deletion succeeded, the VM slot is free"
                    elif state.get("s") not in ("destroy-failed", "destroying"):
                        why = f"ticket #{tid} is now {state.get('s') or 'gone'}"
                elif ticket is None or ticket.closed:
                    why = f"ticket #{tid} is closed, its app is deleted"
                elif kind == "app_down" and (state.get("s") != "deployed" or not state.get("rx")):
                    why = "the application answers again" if state.get("s") == "deployed" else \
                        f"the app is now {state.get('s') or 'gone'}"
                elif kind == "deploy_failed" and state.get("s") != "failed":
                    why = f"ticket #{tid} is now {state.get('s') or 'new'}"
            if why:
                self.incidents.resolve(inc, why)

    def _start_app(self, ticket: Ticket, state: dict) -> None:
        """Back from a pause: same VM, same data, same address. Tried twice."""
        state = dict(state)
        lang = state.get("lang", "en")
        runs = []
        while True:
            attempt = int(state.get("ra", 1))
            try:
                result = self._run(ticket, state, "start", attempt, "rrun",
                                   lambda lg, run_id, st: messages.lifecycle_started(lg, "start", run_id, st))
            except GuardRefused as refused:
                self._refused_by_guard(ticket, state, refused.problem)
                return
            runs.append(result["run_id"])
            event(self.logger, "start.end", ticket=ticket.id, attempt=attempt, status=result["status"],
                  run_id=result["run_id"], failed_stage=result["failed_stage"])
            if result["status"] == "succeeded" and result["front_url"]:
                now = int(time.time())
                final = {**state, "s": "deployed", "up": now}
                if str(state.get("st", "")).isdigit():
                    final["sp"] = int(state.get("sp") or 0) + now - int(state["st"])
                final.pop("st", None)
                final.pop("sf", None)
                self.boards.add_comment(ticket.id, messages.deployed(lang, result["front_url"], result["api_url"], final,
                                                                     again=True))
                self._mirror(self.boards.get(ticket.id), final)
                return
            if attempt - int(state.get("ra0") or 1) + 1 < MAX_ATTEMPTS:
                state = {**state, "ra": attempt + 1}
                state.pop("rrun", None)
                continue
            final = {**state, "s": "start-failed"}
            self.boards.add_comment(ticket.id, messages.lifecycle_failed(lang, "start", runs, final))
            self._mirror(self.boards.get(ticket.id), final)
            return

    # Helpers
    def _timing(self, ticket: Ticket, step: str) -> None:
        """Seconds since the ticket was created."""
        event(self.logger, "ticket.timing", ticket=ticket.id, step=step, seconds=seconds_since(ticket.created))

    def _mirror(self, ticket: Ticket, state: dict) -> None:
        """Copies the state into tags, for humans."""
        keep = [t for t in ticket.tags if not t.startswith((STATE, "app:", "team:", "run:"))]
        extra = [f"{k}:{state[k]}" for k in ("app", "team", "run") if state.get(k)]
        tags = keep + extra + [STATE + state["s"]]
        if sorted(tags) != sorted(ticket.tags):
            self.boards.set_tags(ticket.id, tags)
            ticket.tags = tags
            event(self.logger, "ticket.state", ticket=ticket.id, state=state["s"])

    def _verified_with(self, states: tuple[str, ...], exclude: int) -> dict[int, dict]:
        """Tickets whose tags claim one of these states, kept only if their comments confirm it."""
        found: dict[int, dict] = {}
        for s in states:
            for tid in self.boards.find_with_tag(STATE + s):
                if tid == exclude or tid in found:
                    continue
                state = self.verified_state(tid)
                if state.get("s") in states:
                    found[tid] = state
                else:
                    event(self.logger, "ticket.untrusted_tags", logging.WARNING, ticket=tid, claimed=s)
        return found

    def _slots_used(self, exclude: int) -> int:
        ids = set(self._verified_with(SLOT_STATES, exclude))
        with self.lock:
            ids.update(self.inflight)
        ids.discard(exclude)
        return len(ids)

    def _names_in_use(self, exclude: int) -> set[str]:
        return {s.get("app", "") for s in self._verified_with(SLOT_STATES + ("queued",), exclude).values()} - {""}
