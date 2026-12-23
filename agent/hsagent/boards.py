"""Reads and answers tickets in Azure Boards."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field

import requests

from .config import Config

API = "7.1"
COMMENTS_API = "7.1-preview.4"
IGNORED_TAGS = ("internal", "incident")
OPEN_STATES_EXCLUDED = ("Closed", "Removed", "Done", "Resolved")
CLOSED_STATES = ("Closed", "Done", "Removed")   # the app must be deleted. "Resolved" is a pause, not a closing


class BoardsError(Exception):
    pass


@dataclass
class Comment:
    id: int
    text: str            # HTML as stored by Boards
    author: str
    created: str
    author_id: str = ""


@dataclass
class Ticket:
    id: int
    rev: int
    type: str
    state: str
    title: str
    description: str     # HTML
    tags: list[str] = field(default_factory=list)
    created: str = ""    # ISO date the ticket was created: start of every timing
    created_by: str = "" # id of the creator: incidents are trusted only when the agent made them

    @property
    def closed(self) -> bool:
        return self.state in CLOSED_STATES

    def tag_value(self, prefix: str) -> str:
        """Value of the first tag that starts with prefix, e.g. 'agent:' -> 'needs-info'."""
        for tag in self.tags:
            if tag.startswith(prefix):
                return tag[len(prefix):]
        return ""


def split_tags(raw: str | None) -> list[str]:
    return [t.strip() for t in (raw or "").split(";") if t.strip()]


class Boards:
    def __init__(self, config: Config, session: requests.Session | None = None):
        config.require(need_azdo=True)
        self.org = config.azdo_org_url
        self.project = config.azdo_project
        self.session = session or requests.Session()
        token = base64.b64encode(f":{config.azdo_pat}".encode()).decode()
        self.session.headers.update({"Authorization": f"Basic {token}", "Accept": "application/json"})

    # HTTP
    def _call(self, method: str, url: str, *, json=None, content_type: str = "application/json") -> dict:
        try:
            resp = self.session.request(method, url, json=json, timeout=30,
                                        headers={"Content-Type": content_type} if json is not None else None)
        except requests.RequestException as exc:
            raise BoardsError(f"Azure Boards unreachable: {type(exc).__name__}") from exc
        if resp.status_code in (203, 302, 401):
            raise BoardsError("Azure DevOps refused the token (check AZDO_PAT: Work Items read & write)")
        if resp.status_code >= 400:
            raise BoardsError(f"{method} {url.split('?')[0]} -> HTTP {resp.status_code}: {resp.text[:200]}")
        return resp.json() if resp.content else {}

    def _wiql(self, where: str) -> list[int]:
        query = f"SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = @project AND {where} ORDER BY [System.Id]"
        data = self._call("POST", f"{self.org}/{self.project}/_apis/wit/wiql?api-version={API}", json={"query": query})
        return [w["id"] for w in data.get("workItems", [])]

    # Reading
    def find_tickets(self) -> list[int]:
        """Open work items that may be requests: not internal, not incidents, not closed."""
        excluded_states = ", ".join(f"'{s}'" for s in OPEN_STATES_EXCLUDED)
        no_tags = " AND ".join(f"[System.Tags] NOT CONTAINS '{t}'" for t in IGNORED_TAGS)
        return self._wiql(f"[System.State] NOT IN ({excluded_states}) AND {no_tags}")

    def find_with_tag(self, tag: str) -> list[int]:
        """Tickets with one agent tag, in any state."""
        return self._wiql(f"[System.Tags] CONTAINS '{tag}'")

    def find_open_incidents(self) -> list[int]:
        return self._wiql(f"[System.Tags] CONTAINS 'incident' AND [System.State] NOT IN ('Closed', 'Removed', 'Done')")

    def get(self, ticket_id: int) -> Ticket:
        w = self._call("GET", f"{self.org}/{self.project}/_apis/wit/workitems/{ticket_id}?api-version={API}")
        f = w["fields"]
        description = f.get("System.Description") or f.get("Microsoft.VSTS.TCM.ReproSteps") or ""
        return Ticket(id=w["id"], rev=w.get("rev", 0), type=f.get("System.WorkItemType", ""),
                      state=f.get("System.State", ""), title=f.get("System.Title", ""),
                      description=description, tags=split_tags(f.get("System.Tags")),
                      created=f.get("System.CreatedDate", ""),
                      created_by=(f.get("System.CreatedBy") or {}).get("id", ""))

    def comments(self, ticket_id: int) -> list[Comment]:
        url = (f"{self.org}/{self.project}/_apis/wit/workItems/{ticket_id}/comments"
               f"?$top=200&order=asc&api-version={COMMENTS_API}")
        data = self._call("GET", url)
        out = [Comment(id=c["id"], text=c.get("text") or "", author=(c.get("createdBy") or {}).get("displayName", ""),
                       created=c.get("createdDate", ""), author_id=(c.get("createdBy") or {}).get("id", ""))
               for c in data.get("comments", []) if not c.get("isDeleted")]
        return sorted(out, key=lambda c: (c.created, c.id))

    # Writing
    def add_comment(self, ticket_id: int, html: str) -> int:
        url = f"{self.org}/{self.project}/_apis/wit/workItems/{ticket_id}/comments?api-version={COMMENTS_API}"
        return self._call("POST", url, json={"text": html}).get("id", 0)

    def create_issue(self, title: str, html: str, tags: list[str]) -> int:
        ops = [{"op": "add", "path": "/fields/System.Title", "value": title[:250]},
               {"op": "add", "path": "/fields/System.Description", "value": html},
               {"op": "add", "path": "/fields/System.Tags", "value": "; ".join(tags)}]
        return self._call("POST", f"{self.org}/{self.project}/_apis/wit/workitems/$Issue?api-version={API}",
                          json=ops, content_type="application/json-patch+json")["id"]

    def close_item(self, ticket_id: int) -> None:
        ops = [{"op": "replace", "path": "/fields/System.State", "value": "Closed"}]
        self._call("PATCH", f"{self.org}/_apis/wit/workitems/{ticket_id}?api-version={API}",
                   json=ops, content_type="application/json-patch+json")

    def set_tags(self, ticket_id: int, tags: list[str]) -> None:
        # "add" would keep the old tags.
        ops = [{"op": "replace", "path": "/fields/System.Tags", "value": "; ".join(dict.fromkeys(tags))}]
        self._call("PATCH", f"{self.org}/_apis/wit/workitems/{ticket_id}?api-version={API}",
                   json=ops, content_type="application/json-patch+json")

    def whoami(self) -> str:
        """Id of the account that owns the token: only its marked comments are the agent's."""
        if not getattr(self, "_me", ""):
            data = self._call("GET", f"{self.org}/_apis/connectionData")
            self._me = (data.get("authenticatedUser") or {}).get("id", "")
            if not self._me:
                raise BoardsError("cannot read the identity of the agent token")
        return self._me
