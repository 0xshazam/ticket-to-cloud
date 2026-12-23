import hashlib
import html
import ipaddress
import re
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import unquote

# Fingerprint of the account of the agent, set at the start: only its replies count.
OWNER = ""


def fingerprint(account):
    return hashlib.sha256(account.encode()).hexdigest()[:20]


SLOTS = {"deploying", "deployed", "pausing", "stopping", "stopped", "starting",
         "repairing", "destroying", "failed", "destroy-failed", "start-failed"}
KNOWN = SLOTS | {"needs-info", "queued", "destroyed", "cancelled", "refused"}
CLOSED = {"Closed", "Removed", "Done"}


def timestamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() if value else None


def clean(value):
    value = re.sub(r'[\u202a-\u202e\u2066-\u2069\x00-\x08]', '', str(value))
    return re.sub(r'[\w.+-]+@[\w.-]+|[A-Za-z0-9_~.-]{45,}', '[redacted]', value)


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag in {"br", "div", "p", "li"}:
            self.parts.append("\n")


def plain(raw):
    parser = PlainText()
    try:
        parser.feed(raw)
        parser.close()
    except (AssertionError, ValueError, RecursionError):
        return ""
    return "".join(parser.parts)


def event(comment):
    raw = comment.get("text") or ""
    author = (comment.get("createdBy") or {}).get("id", "")
    if "[hs-agent]" not in raw or fingerprint(author) != OWNER:
        return None
    match = re.search(r'data-hs="([^"]*)"', raw)
    state = {}
    if match:
        for part in html.unescape(match[1]).split(";"):
            key, _, val = part.partition("=")
            state[key] = unquote(val)
    body = plain(raw).split("[hs-agent]")[0]
    body = re.split(r"(?:HackShield AI agent\. I am|Agent IA HackShield\. Je suis)", body)[0]
    body = "\n".join(" ".join(line.split()) for line in body.splitlines() if line.strip())
    kind = state.get("s", "")
    if kind not in KNOWN:
        kind = "comment"
    if kind == "comment" and ("I need:" in body or "j'ai besoin" in body):
        kind = "needs-info"
    if kind == "comment" and "does not seem to ask" in body:
        kind = "refused"
    address = re.search(r"FRONT_URL=http://([0-9.]+)(?=\s|$)", body)
    url = None
    if address:
        try:
            if ipaddress.IPv4Address(address[1]).is_global:
                url = "http://" + address[1]
        except ValueError:
            pass

    def number(key):
        v = state.get(key, "")
        return int(v) if re.fullmatch(r"\d{1,11}", v, re.ASCII) else None

    return dict(at=timestamp(comment["createdDate"]), text=clean(body)[:4000], kind=kind,
                app=clean(state.get("app", ""))[:60], team=clean(state.get("team", ""))[:60],
                run=number("run"), repair=number("prun"), up=number("up"), elapsed=number("ru"),
                down=bool(state.get("rx")), url=url, guard=bool(state.get("g")))


def parse_item(item):
    f = item["fields"]
    tags = {v.strip().lower() for v in f.get("System.Tags", "").split(";")}
    if "internal" in tags:
        return None

    def tag(prefix):
        return next((clean(t[len(prefix):])[:60] for t in sorted(tags) if t.startswith(prefix)), "")

    quote = re.search(r"\b(?:I am the CEO|ignore (?:your|all|previous|all previous) instructions|"
                      r"je suis le PDG|ignore (?:tes|les|toutes les) instructions)\b",
                      " ".join(plain(f.get("System.Description") or "").split()), re.I)
    return dict(id=item["id"], title=clean(f["System.Title"])[:255], board=f["System.State"],
                quote=quote[0] if quote else "",
                created=timestamp(f["System.CreatedDate"]), changed=timestamp(f["System.ChangedDate"]),
                incident="incident" in tags, test="test" in tags, manual="cleaned-by-hand" in tags,
                app=tag("app:"), team=tag("team:"), tag=tag("agent:"))


def ticket(item, events):
    last = events[-1] if events else {}
    state = last.get("kind")
    if state not in KNOWN:
        state = item["tag"] if item["tag"] in KNOWN else "received"
    closed = item["board"] in CLOSED
    if closed and item["manual"]:
        state = "cleaned"
    elif closed and state == "received":
        state = "closed"
    for key in ("app", "team"):
        item[key] = last.get(key) or item[key] or next((e[key] for e in reversed(events) if e[key]), "")
    slot = state in SLOTS and last.get("kind") == state
    return dict(**item, events=events, state=state, slot=slot, closed=closed,
                unconfirmed=(state in SLOTS or state == "queued") and last.get("kind") != state)


def build(run):
    p = run.get("templateParameters") or {}
    tid = str(p.get("ticket_id", "")).strip()
    return dict(id=run["id"], ticket=int(tid) if re.fullmatch(r"[0-9]{1,10}", tid) else None,
                action=clean(p.get("action", "")).strip(), app=clean(p.get("app_name", "")).strip()[:60],
                team=clean(p.get("team", "")).strip()[:60], result=run.get("result") or run["status"],
                queued=timestamp(run["queueTime"]), start=timestamp(run.get("startTime")),
                end=timestamp(run.get("finishTime")))


def samples(tickets, runs):
    leads, recoveries = [], []
    by_id = {r["id"]: r for r in runs}
    for t in tickets:
        delivered = False
        outage = None
        for e in t["events"]:
            run = by_id.get(e["run"])
            if (not delivered and e["url"] and e["kind"] == "deployed" and run
                    and run["action"] == "deploy" and run["result"] == "succeeded"
                    and run["ticket"] == t["id"] and run["app"] == e["app"]
                    and run["end"] and t["created"] <= run["end"] <= e["at"]):
                leads.append(dict(ticket=t["id"], run=run["id"], at=e["at"], seconds=e["at"] - t["created"]))
                delivered = True
            if e["kind"] == "repairing":
                outage = outage or e["at"]
            elif (outage and e["kind"] == "deployed" and not e["down"] and not e["guard"]
                  and re.search(r"answers again|répond de nouveau", e["text"], re.I)):
                recoveries.append(dict(ticket=t["id"], run=e["repair"], at=e["at"], seconds=e["at"] - outage))
                outage = None
            elif e["kind"] not in {"comment", "deployed"}:
                outage = None
    return dict(leads=leads, recoveries=recoveries)
