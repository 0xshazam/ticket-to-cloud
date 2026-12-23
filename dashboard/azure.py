"""Read-only Azure DevOps transport. No redirects or outbound proxies."""
import base64
import http.client
import json
import ssl
import threading
from pathlib import Path
from urllib.parse import quote, urlencode

SETTINGS = Path.home() / ".boxbox" / "dashboard.env"
NEEDED = ("DASHBOARD_PAT", "AZDO_ORG", "AZDO_PROJECT", "AZDO_POOL", "APP_PIPELINE_ID", "AGENT_ACCOUNT_ID")
QUERY = ("SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = @project "
         "AND [System.Tags] NOT CONTAINS 'internal' ORDER BY [System.Id] DESC")


class SourceError(Exception):
    pass


def settings(path=SETTINGS):
    pairs = (line.partition("=") for line in path.read_text(encoding="utf-8-sig").splitlines() if not line.startswith("#"))
    values = {key.strip(): value.strip().strip("'\"") for key, _, value in pairs}
    if missing := [name for name in NEEDED if not values.get(name)]:
        raise ValueError("Missing: " + " ".join(missing))
    return values


class Azure:
    org = project = pool = ""

    def __init__(self, values):
        self.auth = "Basic " + base64.b64encode(f":{values['DASHBOARD_PAT']}".encode()).decode()
        self.org = f"/{quote(values['AZDO_ORG'])}/"
        self.project = f"{self.org}{quote(values['AZDO_PROJECT'])}/_apis/"
        self.pool = values["AZDO_POOL"]
        self.local = threading.local()
        self.context = ssl.create_default_context()

    def read(self, path, version="7.1", **params):
        url = path + "?" + urlencode({"api-version": version, **params})
        body = json.dumps({"query": QUERY}) if path == self.project + "wit/wiql" else None
        for attempt in range(2):
            if not getattr(self.local, "conn", None):
                self.local.conn = http.client.HTTPSConnection("dev.azure.com", timeout=9, context=self.context)
            conn = self.local.conn
            try:
                conn.request("POST" if body else "GET", url, body, {
                    "Authorization": self.auth, "Accept": "application/json",
                    "Content-Type": "application/json", "X-TFS-FedAuthRedirect": "Suppress"})
                response = conn.getresponse()
                raw = response.read()
                if response.status != 200:
                    raise SourceError(f"HTTP {response.status}")
                return json.loads(raw), response.getheader("x-ms-continuationtoken")
            except (OSError, http.client.HTTPException):
                conn.close()
                if attempt:
                    raise SourceError("Unavailable") from None

    def items(self):
        ids = [w["id"] for w in self.read(self.project + "wit/wiql")[0]["workItems"]]
        fields = "System.Title,System.CreatedDate,System.ChangedDate,System.State,System.Tags,System.Description"
        for i in range(0, len(ids), 180):
            batch = ",".join(map(str, ids[i:i + 180]))
            yield from self.read(self.project + "wit/workitems", ids=batch, fields=fields)[0]["value"]

    def builds(self, **params):
        while True:
            data, token = self.read(self.project + "build/builds", **params)
            yield from data["value"]
            if not token:
                return
            params["continuationToken"] = token

    def runners(self):
        path = self.org + "_apis/distributedtask/pools"
        pools = self.read(path, poolName=self.pool)[0]["value"]
        pool_id = next(int(p["id"]) for p in pools if p["name"] == self.pool)
        return self.read(f"{path}/{pool_id}/agents")[0]["value"]

    def comments(self, tid):
        params = {"$top": 200, "order": "asc"}
        while True:
            data, token = self.read(self.project + f"wit/workitems/{int(tid)}/comments", "7.1-preview.4", **params)
            yield from (c for c in data["comments"] if not c.get("isDeleted"))
            token = data.get("continuationToken") or token
            if not token:
                return
            params["continuationToken"] = token
