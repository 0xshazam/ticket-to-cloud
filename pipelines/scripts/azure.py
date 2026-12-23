"""Azure actions for one app, besides Terraform."""

import hashlib
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ElementTree
from datetime import datetime, timezone
from pathlib import Path

GROUP = os.environ.get("RESOURCE_GROUP", "")
STORAGE = os.environ.get("STORAGE_ACCOUNT", "")
MANAGEMENT = "https://management.azure.com"
BACKUPS = f"https://{STORAGE}.blob.core.windows.net/backups"
KEEP = 3
WAIT_S, POLL_S = 300, 5
TRIES, RETRY_S = 5, 4


class Refused(Exception):
    """Stops the action. The message is for a human."""


def send(method, url, headers=None, body=None):
    """Returns (status, headers, content). An HTTP error is an answer, not a crash."""
    request = urllib.request.Request(url, body, headers or {}, method=method)
    for left in reversed(range(TRIES)):
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.headers, error.read()
        except (OSError, http.client.HTTPException) as problem:  # the network of a laptop can drop
            if not left:
                raise Refused(f"No connection to {url.split('/')[2]} after {TRIES} tries: {problem}") from None
            time.sleep(RETRY_S)


def login(resource):
    form = {
        "client_id": os.environ["ARM_CLIENT_ID"],
        "client_secret": os.environ["ARM_CLIENT_SECRET"],
        "scope": f"{resource}/.default",
        "grant_type": "client_credentials",
    }
    url = f"https://login.microsoftonline.com/{os.environ['ARM_TENANT_ID']}/oauth2/v2.0/token"
    status, _, content = send("POST", url, body=urllib.parse.urlencode(form).encode())
    if status != 200:
        raise Refused(f"Azure refused the login (HTTP {status})")
    return json.loads(content)["access_token"]


class App:
    """One app and its Azure resources, named like in terraform/app."""

    def __init__(self, name, ticket):
        self.name, self.ticket = name, ticket
        self.token = login(MANAGEMENT)

    def call(self, method, kind, path="", version="2024-07-01", body=None, absent_ok=False):
        url = (f"{MANAGEMENT}/subscriptions/{os.environ['ARM_SUBSCRIPTION_ID']}/resourceGroups/{GROUP}"
               f"/providers/{kind}{path}{'&' if '?' in path else '?'}api-version={version}")
        headers = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
        data = json.dumps(body).encode() if body is not None else (b"" if method == "POST" else None)
        status, _, content = send(method, url, headers, data)
        if status == 404 and absent_ok:
            return None
        if status >= 400:
            raise Refused(f"Azure answered HTTP {status} to {method} {kind}{path.split('?')[0]}")
        return json.loads(content) if content else {}

    def vm(self):
        """The VM, or None. Stops everything if it belongs to another ticket."""
        vm = self.call("GET", "Microsoft.Compute/virtualMachines", f"/vm-{self.name}?$expand=instanceView", absent_ok=True)
        if vm is None:
            disk = self.call("GET", "Microsoft.Compute/disks", f"/disk-{self.name}", version="2023-10-02", absent_ok=True)
            if disk is not None:
                raise Refused("The VM is gone but its disk is still there: a human must look at it")
            return None
        self.check_owner(vm)
        return vm

    def check_owner(self, resource):
        if (resource.get("tags") or {}).get("ticket") != self.ticket:
            raise Refused(f"This app does not belong to ticket {self.ticket}: nothing was done")

    def existing_vm(self):
        vm = self.vm()
        if vm is None:
            raise Refused("This app has no VM")
        return vm

    @staticmethod
    def power(vm):
        codes = [s["code"] for s in vm["properties"].get("instanceView", {}).get("statuses", [])]
        return next((c.split("/")[1] for c in codes if c.startswith("PowerState/")), "unknown")

    def wait_for(self, *wanted):
        deadline = time.monotonic() + WAIT_S
        while True:
            power = self.power(self.existing_vm())
            if power in wanted:
                return power
            if time.monotonic() > deadline:
                raise Refused(f"The VM is still '{power}' after {WAIT_S} s")
            time.sleep(POLL_S)

    def owner(self):
        for kind, path, version in (("Microsoft.Compute/virtualMachines", f"/vm-{self.name}", "2024-07-01"),
                                    ("Microsoft.Network/virtualNetworks", f"/vnet-{self.name}", "2024-05-01")):
            found = self.call("GET", kind, path, version=version, absent_ok=True)
            if found is not None:
                self.check_owner(found)

    def state(self):
        if self.vm() is None:
            self.owner()
            return "absent"
        return "running" if self.wait_for("running", "stopped", "deallocated") == "running" else "stopped"

    def switch(self, action, target):
        # "stopped" is still paid for.
        if self.wait_for("running", "stopped", "deallocated") != target:
            self.call("POST", "Microsoft.Compute/virtualMachines", f"/vm-{self.name}/{action}")
            self.wait_for(target)

    def address(self):
        self.existing_vm()
        found = self.call("GET", "Microsoft.Network/publicIPAddresses", f"/pip-{self.name}", version="2024-05-01")
        return found["properties"]["ipAddress"]

    def open_ssh(self, ip):
        """Opens SSH to one address only."""
        if not re.fullmatch(r"[0-9]{1,3}(\.[0-9]{1,3}){3}", ip):
            raise Refused("Not an IPv4 address")
        self.existing_vm()
        kind, path, version = "Microsoft.Network/networkSecurityGroups", f"/nsg-{self.name}/securityRules/ssh-from-runner", "2024-05-01"
        rule = self.call("GET", kind, path, version=version)
        if rule["properties"]["sourceAddressPrefix"] == f"{ip}/32":
            return
        rule["properties"]["sourceAddressPrefix"] = f"{ip}/32"
        self.call("PUT", kind, path, version=version, body={"properties": rule["properties"]})
        deadline = time.monotonic() + WAIT_S
        while self.call("GET", kind, path, version=version)["properties"]["provisioningState"] != "Succeeded":
            if time.monotonic() > deadline:
                raise Refused("The SSH rule was not updated in time")
            time.sleep(POLL_S)


class Backups:
    """Backups of one app."""

    def __init__(self, app, ticket):
        self.prefix = f"{app}_{ticket}_"
        self.token = login("https://storage.azure.com")

    def call(self, method, path, headers=None, body=None):
        base = {"Authorization": f"Bearer {self.token}", "x-ms-version": "2023-11-03"}
        status, answer, content = send(method, BACKUPS + path, base | (headers or {}), body)
        if status >= 400:
            raise Refused(f"The storage answered HTTP {status} to {method}")
        return answer, content

    def check_name(self, name):
        if not re.fullmatch(re.escape(self.prefix) + r"[0-9]{8}T[0-9]{6}Z\.dump", name):
            raise Refused("This backup does not belong to this ticket and app")

    def names(self):
        _, content = self.call("GET", f"?restype=container&comp=list&prefix={self.prefix}")
        return sorted(e.text for e in ElementTree.fromstring(content).iter("Name"))

    def upload(self, data, fingerprint):
        if not data:
            raise Refused("The database copy is empty")
        name = f"{self.prefix}{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.dump"
        self.call("PUT", f"/{name}", {
            "x-ms-blob-type": "BlockBlob",
            "Content-Type": "application/octet-stream",
            "If-None-Match": "*",  # never over an existing backup
            "x-ms-meta-fingerprint": fingerprint,
            "x-ms-meta-sha256": hashlib.sha256(data).hexdigest(),
        }, data)
        saved, saved_fingerprint = self.download(name)
        if saved != data or saved_fingerprint != fingerprint:
            raise Refused("The saved backup is different from the original")
        return name

    def download(self, name):
        self.check_name(name)
        answer, data = self.call("GET", f"/{name}")
        if hashlib.sha256(data).hexdigest() != answer["x-ms-meta-sha256"]:
            raise Refused("The backup is damaged")
        return data, answer["x-ms-meta-fingerprint"]

    def prune(self):
        old = self.names()[:-KEEP]
        for name in old:
            self.call("DELETE", f"/{name}")
        return old


def devops(path):
    base = f"{os.environ['SYSTEM_COLLECTIONURI']}{urllib.parse.quote(os.environ['SYSTEM_TEAMPROJECT'])}"
    status, _, content = send("GET", f"{base}/_apis/{path}", {"Authorization": f"Bearer {os.environ['SYSTEM_ACCESSTOKEN']}"})
    if status != 200:
        raise Refused(f"Azure DevOps answered HTTP {status}: nothing was touched")
    return json.loads(content)


def other_runs(name):
    """Other pipeline runs that work on this app now. A run without a readable app counts too."""
    pipeline = os.environ["SYSTEM_DEFINITIONID"]
    found = []
    for run in devops(f"build/builds?definitions={pipeline}&statusFilter=inProgress,cancelling&api-version=7.1")["value"]:
        if str(run["id"]) == os.environ["BUILD_BUILDID"]:
            continue
        inputs = run.get("templateParameters") or devops(f"pipelines/{pipeline}/runs/{run['id']}?api-version=7.1").get("templateParameters")
        if (inputs or {}).get("app_name", name) == name:
            found.append(run["id"])
    return found


def alone(name):
    """The oldest run on an app works, the others stop."""
    if not os.environ.get("SYSTEM_ACCESSTOKEN"):
        return "By hand: the other runs were not checked"
    older = [run for run in other_runs(name) if run < int(os.environ["BUILD_BUILDID"])]
    if older:
        raise Refused(f"Run {min(older)} already works on {name}: nothing was changed")
    return f"No other run works on {name}"


def unlock(name):
    """Releases the Terraform lock of a run that is over."""
    if not os.environ.get("SYSTEM_ACCESSTOKEN"):
        return "By hand: the lock was not checked"
    url = f"https://{STORAGE}.blob.core.windows.net/tfstate/apps/{name}.tfstate"
    headers = {"Authorization": f"Bearer {login('https://storage.azure.com')}", "x-ms-version": "2023-11-03"}
    status, answer, _ = send("HEAD", url, headers)
    if status == 404 or (status == 200 and answer.get("x-ms-lease-state") != "leased"):
        return "No lock"
    if status != 200:
        raise Refused(f"The storage answered HTTP {status}: the lock was not touched")
    if runs := other_runs(name):
        return f"Locked by a run that is still active ({runs[0]})"
    status, _, _ = send("PUT", url + "?comp=lease", headers | {"x-ms-lease-action": "break", "x-ms-lease-break-period": "0"}, b"")
    if status != 202:
        raise Refused(f"The storage answered HTTP {status}: the lock is still there")
    return "Released the lock of a run that is over"


def main(argv):
    command, args = (argv[1], argv[2:]) if len(argv) > 1 else ("", [])
    name, ticket = os.environ.get("REQ_APP_NAME", ""), os.environ.get("REQ_TICKET_ID", "")
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,18}[a-z0-9]", name) or not re.fullmatch(r"[1-9][0-9]{0,9}", ticket):
        raise Refused("REQ_APP_NAME or REQ_TICKET_ID is missing or not valid")
    if not GROUP or not STORAGE:
        raise Refused("RESOURCE_GROUP or STORAGE_ACCOUNT is missing")

    match command, args:
        case "owner", []:
            App(name, ticket).owner()
        case "state", []:
            print(App(name, ticket).state())
        case "team", []:
            print(App(name, ticket).existing_vm()["tags"].get("team", ""))
        case "address", []:
            print(App(name, ticket).address())
        case "stop", []:
            App(name, ticket).switch("deallocate", "deallocated")
        case "start", []:
            App(name, ticket).switch("start", "running")
        case "open-ssh", [ip]:
            App(name, ticket).open_ssh(ip)
        case "upload", [file, fingerprint]:
            print(Backups(name, ticket).upload(Path(file).read_bytes(), fingerprint))
        case "download", [backup, file]:
            data, fingerprint = Backups(name, ticket).download(backup)
            Path(file).write_bytes(data)
            print(fingerprint)
        case "latest", []:
            print((Backups(name, ticket).names() or [""])[-1])
        case "prune", []:
            for old in Backups(name, ticket).prune():
                print(f"Old backup deleted: {old}")
        case "unlock", []:
            print(unlock(name))
        case "alone", []:
            print(alone(name))
        case _:
            print("Usage: azure.py owner|state|team|address|stop|start|open-ssh|upload|download|latest|prune|unlock|alone")
            return 2
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except Refused as problem:
        print(problem, file=sys.stderr)
        sys.exit(1)
