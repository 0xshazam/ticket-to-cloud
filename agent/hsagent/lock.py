"""One active agent: a 60 s lease on a blob of the Storage Account, renewed every 15 s."""

from __future__ import annotations

import logging
import socket
import threading
import time
import uuid

import requests

from .log import event

VERSION = "2021-08-06"
BLOB = "leader"
LEASE_S = 60        # a lost owner frees the lock after this
RENEW_S = 15
SAFETY_S = 40       # stop acting before the lease could expire, even if Azure cannot be reached
FROZEN_S = 120      # main loop silent for longer: stop renewing, the other agent takes over


class LockError(Exception):
    pass


class BlobLock:
    """Lease of agent/leader. url: the container URL with its SAS token (secret)."""

    def __init__(self, url: str, holder: str = "", session: requests.Session | None = None):
        base, _, sas = url.partition("?")
        if not base or not sas:
            raise LockError("LOCK_URL must be the container URL with its SAS token")
        self.blob, self.sas = f"{base.rstrip('/')}/{BLOB}", sas
        self.holder = holder or socket.gethostname()
        self.lease_id = str(uuid.uuid4())
        self.session = session or requests.Session()

    def _put(self, query: str, headers: dict) -> requests.Response:
        url = f"{self.blob}?{self.sas}" + (f"&{query}" if query else "")
        try:
            return self.session.put(url, headers={"x-ms-version": VERSION, **headers}, data=b"", timeout=10)
        except requests.RequestException as exc:
            raise LockError(f"storage unreachable: {type(exc).__name__}") from exc

    def _lease(self, action: str, **headers) -> requests.Response:
        return self._put("comp=lease", {"x-ms-lease-action": action, **headers})

    def acquire(self) -> bool:
        """True if this agent holds the lease now. False if another one holds it."""
        for _ in range(2):
            r = self._lease("acquire", **{"x-ms-lease-duration": str(LEASE_S), "x-ms-proposed-lease-id": self.lease_id})
            if r.status_code in (200, 201):
                self._label()
                return True
            if r.status_code == 409:
                return False
            if r.status_code == 404:          # first use: create the empty blob, never overwrite it
                c = self._put("", {"x-ms-blob-type": "BlockBlob", "If-None-Match": "*"})
                if c.status_code not in (201, 409, 412):
                    raise LockError(f"cannot create the lock blob: HTTP {c.status_code}")
                continue
            raise LockError(f"acquire: HTTP {r.status_code}")
        return False

    def renew(self) -> bool:
        r = self._lease("renew", **{"x-ms-lease-id": self.lease_id})
        if r.status_code == 200:
            return True
        if r.status_code in (409, 412):        # taken by another agent
            return False
        raise LockError(f"renew: HTTP {r.status_code}")

    def release(self) -> None:
        self._lease("release", **{"x-ms-lease-id": self.lease_id})

    def _label(self) -> None:
        """Who holds it, readable by humans in the portal and by 'hsagent lock'."""
        self._put("comp=metadata", {"x-ms-lease-id": self.lease_id, "x-ms-meta-holder": self.holder,
                                    "x-ms-meta-since": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})

    def info(self) -> dict:
        try:
            r = self.session.head(f"{self.blob}?{self.sas}", headers={"x-ms-version": VERSION}, timeout=10)
        except requests.RequestException as exc:
            raise LockError(f"storage unreachable: {type(exc).__name__}") from exc
        if r.status_code == 404:
            return {"state": "never used"}
        if r.status_code != 200:
            raise LockError(f"read: HTTP {r.status_code}")
        return {"state": r.headers.get("x-ms-lease-state", ""), "holder": r.headers.get("x-ms-meta-holder", ""),
                "since": r.headers.get("x-ms-meta-since", "")}


class Leadership:
    """Keeps or tries to take the lock in its own thread, so a slow pass never lets it expire."""

    def __init__(self, lock, logger: logging.Logger, renew_s: float = RENEW_S, safety_s: float = SAFETY_S,
                 clock=time.monotonic, frozen_s: float = FROZEN_S):
        self.lock, self.logger = lock, logger
        self.renew_s, self.safety_s, self.clock, self.frozen_s = renew_s, safety_s, clock, frozen_s
        self.leader = False
        self.last_ok = 0.0
        self.thread: threading.Thread | None = None
        self.silence = lambda: 0.0                       # seconds since the main loop last moved, set by the agent
        self.frozen = False

    @property
    def is_leader(self) -> bool:
        return self.leader and self.clock() - self.last_ok < self.safety_s

    def step(self) -> None:
        now = self.clock()
        silence = self.silence()
        if silence > self.frozen_s:                      # a frozen loop must not keep the lock alive
            if not self.frozen:
                event(self.logger, "lock.frozen", logging.ERROR, silence_s=int(silence), held=self.leader)
            self.frozen, self.leader = True, False       # not renewed: the lease ends within a minute
            return
        if self.frozen:
            event(self.logger, "lock.unfrozen", silence_s=int(silence))
            self.frozen = False
        try:
            ok = self.lock.renew() if self.leader else self.lock.acquire()
        except LockError as exc:
            ok = None                                    # unknown: keep acting only while the lease surely holds
            event(self.logger, "lock.error", logging.WARNING, detail=str(exc))
        if ok:
            if not self.leader:
                event(self.logger, "lock.acquired", holder=getattr(self.lock, "holder", ""))
            self.leader, self.last_ok = True, now
        elif self.leader and (ok is False or now - self.last_ok >= self.safety_s):
            self.leader = False
            event(self.logger, "lock.lost", logging.WARNING, reason="taken" if ok is False else "unreachable")

    def start(self, stop: threading.Event) -> None:
        self.step()                                      # know the answer before the first pass

        def keep() -> None:
            while not stop.wait(self.renew_s):
                self.step()

        self.thread = threading.Thread(target=keep, name="lock", daemon=True)
        self.thread.start()

    def release(self) -> None:
        if self.leader:
            try:
                self.lock.release()
                event(self.logger, "lock.released")
            except LockError as exc:
                event(self.logger, "lock.error", logging.WARNING, detail=str(exc))
        self.leader = False


class AnyEvent:
    """Set when any of its events or conditions is true: the pipeline stops waiting on stop, standby or lost lock."""

    def __init__(self, *events):
        self.events = events

    def is_set(self) -> bool:
        return any(e() if callable(e) else e.is_set() for e in self.events)

    def wait(self, timeout: float) -> bool:
        end = time.monotonic() + timeout
        while not self.is_set():
            left = end - time.monotonic()
            if left <= 0:
                return False
            time.sleep(min(0.5, left))
        return True
