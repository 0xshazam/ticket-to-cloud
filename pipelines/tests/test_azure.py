"""Tests of azure.py."""

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
os.environ.setdefault("RESOURCE_GROUP", "rg-test")
os.environ.setdefault("STORAGE_ACCOUNT", "sttest")
import azure  # noqa: E402


def vm(power="running", ticket="42"):
    return {"tags": {"ticket": ticket, "team": "logistique"},
            "properties": {"instanceView": {"statuses": [{"code": "ProvisioningState/succeeded"},
                                                         {"code": f"PowerState/{power}"}]}}}


class FakeAzure:
    """Answers like Azure: a few resources, and a container of files."""

    def __init__(self):
        self.resources, self.files, self.calls, self.damage = {}, {}, [], False

    def http(self, method, url, headers=None, body=None):
        path = url.split("?")[0].split("/providers/")[-1]
        self.calls.append((method, path))
        if "login.microsoftonline.com" in url:
            return 200, {}, b'{"access_token": "t"}'
        if ".blob.core.windows.net" in url:
            return self.storage(method, url, headers, body)
        if method == "POST":
            machine = next(v for k, v in self.resources.items() if path.startswith(k))
            machine["properties"]["instanceView"]["statuses"][1]["code"] = (
                "PowerState/deallocated" if path.endswith("deallocate") else "PowerState/running")
            return 202, {}, b""
        if method == "PUT":
            self.resources[path] = json.loads(body)
            self.resources[path]["properties"]["provisioningState"] = "Succeeded"
        found = self.resources.get(path)
        return (200, {}, json.dumps(found).encode()) if found else (404, {}, b"")

    def storage(self, method, url, headers, body):
        if "comp=list" in url:
            prefix = url.split("prefix=")[1]
            names = "".join(f"<Blob><Name>{n}</Name></Blob>" for n in self.files if n.startswith(prefix))
            return 200, {}, f"<EnumerationResults><Blobs>{names}</Blobs></EnumerationResults>".encode()
        name = url.rsplit("/", 1)[1]
        if method == "PUT":
            self.files[name] = (headers, body[:-1] if self.damage else body)
            return 201, {}, b""
        if method == "DELETE":
            del self.files[name]
            return 202, {}, b""
        return (200, *self.files[name]) if name in self.files else (404, {}, b"")


@pytest.fixture
def cloud(monkeypatch):
    fake = FakeAzure()
    monkeypatch.setattr(azure, "send", fake.http)
    monkeypatch.setattr(azure, "POLL_S", 0)
    for name in ("ARM_CLIENT_ID", "ARM_CLIENT_SECRET", "ARM_TENANT_ID", "ARM_SUBSCRIPTION_ID"):
        monkeypatch.setenv(name, "x")
    monkeypatch.setenv("REQ_APP_NAME", "stock-logi")
    monkeypatch.setenv("REQ_TICKET_ID", "42")
    return fake


VM = "Microsoft.Compute/virtualMachines/vm-stock-logi"
DISK = "Microsoft.Compute/disks/disk-stock-logi"
NETWORK = "Microsoft.Network/virtualNetworks/vnet-stock-logi"
RULE = "Microsoft.Network/networkSecurityGroups/nsg-stock-logi/securityRules/ssh-from-runner"


def run(*args):
    return azure.main(["azure.py", *args])


@pytest.mark.parametrize("command", [["owner"], ["state"], ["stop"], ["start"], ["address"], ["team"], ["open-ssh", "1.2.3.4"]])
def test_another_ticket_is_refused_and_nothing_changes(cloud, command):
    cloud.resources[VM] = vm(ticket="12")
    with pytest.raises(azure.Refused, match="does not belong"):
        run(*command)
    assert all(method == "GET" for method, path in cloud.calls if path.startswith("Microsoft"))


@pytest.mark.parametrize("power,expected", [("running", "running"), ("deallocated", "stopped"), ("stopped", "stopped")])
def test_state(cloud, capsys, power, expected):
    cloud.resources[VM] = vm(power)
    run("state")
    assert capsys.readouterr().out.strip() == expected


def test_absent(cloud, capsys):
    run("state")
    assert capsys.readouterr().out.strip() == "absent"


def test_half_created_app_of_another_ticket_is_refused(cloud):
    cloud.resources[NETWORK] = {"tags": {"ticket": "12"}}
    for command in ("state", "owner"):
        with pytest.raises(azure.Refused, match="does not belong"):
            run(command)


def test_owner_accepts_a_new_app_and_a_broken_one_of_this_ticket(cloud):
    run("owner")
    cloud.resources[VM] = {"tags": {"ticket": "42"}, "properties": {}}  # creation failed: no power state
    run("owner")


def test_a_disk_without_its_vm_is_never_called_absent(cloud):
    cloud.resources[DISK] = {"tags": {"ticket": "42"}}
    with pytest.raises(azure.Refused, match="disk"):
        run("state")


def test_an_azure_error_is_never_called_absent(cloud, monkeypatch):
    real = cloud.http
    monkeypatch.setattr(azure, "send", lambda m, u, *a, **k: (500, {}, b"") if "vm-" in u else real(m, u, *a, **k))
    with pytest.raises(azure.Refused, match="HTTP 500"):
        run("state")


def test_stop_then_start(cloud):
    cloud.resources[VM] = vm("running")
    run("stop")
    assert azure.App.power(cloud.resources[VM]) == "deallocated"
    run("start")
    assert azure.App.power(cloud.resources[VM]) == "running"


def test_stop_also_frees_a_vm_shut_down_from_inside(cloud):
    cloud.resources[VM] = vm("stopped")
    run("stop")
    assert ("POST", VM + "/deallocate") in cloud.calls


def test_stop_twice_asks_azure_once(cloud):
    cloud.resources[VM] = vm("deallocated")
    run("stop")
    assert not [c for c in cloud.calls if c[1].endswith("deallocate")]


def test_ssh_is_open_to_one_address_only(cloud):
    cloud.resources[VM] = vm()
    cloud.resources[RULE] = {"properties": {"sourceAddressPrefix": "9.9.9.9/32", "access": "Allow"}}
    run("open-ssh", "1.2.3.4")
    assert cloud.resources[RULE]["properties"]["sourceAddressPrefix"] == "1.2.3.4/32"
    for bad in ("*", "0.0.0.0/0", "Internet", ""):
        with pytest.raises(azure.Refused):
            run("open-ssh", bad)


def test_backup_and_back(cloud, capsys, tmp_path):
    (tmp_path / "db").write_bytes(b"PGDMP data")
    run("upload", str(tmp_path / "db"), "3-abc")
    name = capsys.readouterr().out.strip()
    assert name.startswith("stock-logi_42_") and name.endswith(".dump")
    run("download", name, str(tmp_path / "back"))
    assert capsys.readouterr().out.strip() == "3-abc"
    assert (tmp_path / "back").read_bytes() == b"PGDMP data"


def test_backup_name_fits_the_contract(cloud):
    import contract
    name = azure.Backups("a" * 20, "1234567890").upload(b"x", "1-a")
    assert contract.PATTERNS["restore_from"].fullmatch(name)


def test_damaged_or_empty_backup_is_a_failure(cloud):
    with pytest.raises(azure.Refused, match="empty"):
        azure.Backups("stock-logi", "42").upload(b"", "0-empty")
    cloud.damage = True
    with pytest.raises(azure.Refused, match="damaged"):
        azure.Backups("stock-logi", "42").upload(b"data", "1-a")


@pytest.mark.parametrize("name", [
    "stock-logi_12_20261220T100000Z.dump", "stock_42_20261220T100000Z.dump", "../tfstate/apps/x.tfstate",
    "stock-logi_42_20261220T100000Z.dump?x=1", "",
])
def test_backup_of_another_app_or_ticket_is_refused(cloud, tmp_path, name):
    with pytest.raises(azure.Refused, match="does not belong"):
        run("download", name, str(tmp_path / "back"))


def test_prune_keeps_the_last_ones_of_this_app_only(cloud, capsys):
    mine = [f"stock-logi_42_2026122{d}T100000Z.dump" for d in range(5)]
    others = ["stock-logi_12_20200101T100000Z.dump", "stock_42_20200101T100000Z.dump"]
    cloud.files = {name: ({}, b"x") for name in mine + others}
    run("prune")
    assert sorted(cloud.files) == sorted(mine[-azure.KEEP:] + others)
    capsys.readouterr()
    run("latest")
    assert capsys.readouterr().out.strip() == mine[-1]


@pytest.mark.parametrize("name,ticket", [("", "42"), ("My App", "42"), ("stock-logi", "0"), ("stock-logi", "x")])
def test_bad_request_never_reaches_azure(cloud, monkeypatch, name, ticket):
    monkeypatch.setenv("REQ_APP_NAME", name)
    monkeypatch.setenv("REQ_TICKET_ID", ticket)
    with pytest.raises(azure.Refused):
        run("state")
    assert cloud.calls == []


class FakeLock:
    """A locked Terraform state, and the runs Azure DevOps knows."""

    def __init__(self, lease="leased", runs=(), devops=200, details=None):
        self.lease, self.runs, self.devops, self.details, self.broken = lease, runs, devops, details or {}, False

    def http(self, method, url, headers=None, body=None):
        if "login.microsoftonline.com" in url:
            return 200, {}, b'{"access_token": "t"}'
        if "_apis/build/builds" in url:
            return self.devops, {}, json.dumps({"value": [
                {"id": i, "templateParameters": {"app_name": a} if a else None} for i, a in self.runs]}).encode()
        if "_apis/pipelines/9/runs/" in url:
            app = self.details.get(int(url.split("/runs/")[1].split("?")[0]))
            return self.devops, {}, json.dumps({"templateParameters": {"app_name": app}} if app else {}).encode()
        if method == "HEAD":
            return (404, {}, b"") if self.lease is None else (200, {"x-ms-lease-state": self.lease}, b"")
        assert method == "PUT" and "tfstate/apps/stock-logi.tfstate?comp=lease" in url
        self.broken = True
        return 202, {}, b""


def in_run_10(monkeypatch, lock):
    for name, value in {"SYSTEM_ACCESSTOKEN": "t", "SYSTEM_COLLECTIONURI": "https://dev.azure.com/org/",
                        "SYSTEM_TEAMPROJECT": "p", "SYSTEM_DEFINITIONID": "9", "BUILD_BUILDID": "10"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(azure, "send", lock.http)


@pytest.mark.parametrize("lock, broken", [
    (FakeLock(runs=[(10, "stock-logi")]), True),                           # only this run
    (FakeLock(runs=[(10, "stock-logi"), (11, "other-app")]), True),        # another app is busy
    (FakeLock(runs=[(10, "stock-logi"), (9, "stock-logi")]), False),       # the owner may be alive
    (FakeLock(runs=[(10, "stock-logi"), (9, None)]), False),               # unknown app: careful
    (FakeLock(runs=[(10, "stock-logi"), (9, None)], details={9: "other-app"}), True),
    (FakeLock(devops=401), False),
    (FakeLock(lease="available"), False),
    (FakeLock(lease=None), False),
])
def test_only_the_lock_of_a_dead_run_is_released(cloud, monkeypatch, lock, broken):
    in_run_10(monkeypatch, lock)
    if lock.devops == 200:
        assert run("unlock") == 0
    else:
        with pytest.raises(azure.Refused):
            run("unlock")
    assert lock.broken == broken


@pytest.mark.parametrize("lock, goes_on", [
    (FakeLock(runs=[(10, "stock-logi")]), True),
    (FakeLock(runs=[(10, "stock-logi"), (9, "other-app")]), True),         # two teams at the same time
    (FakeLock(runs=[(10, "stock-logi"), (9, None)], details={9: "other-app"}), True),
    (FakeLock(runs=[(10, "stock-logi"), (11, "stock-logi")]), True),       # the newer one stops, not this one
    (FakeLock(runs=[(10, "stock-logi"), (9, "stock-logi")]), False),
    (FakeLock(runs=[(10, "stock-logi"), (9, None)], details={9: "stock-logi"}), False),
    (FakeLock(devops=401), False),
])
def test_one_run_per_app(cloud, monkeypatch, lock, goes_on):
    in_run_10(monkeypatch, lock)
    if goes_on:
        assert run("alone") == 0
    else:
        with pytest.raises(azure.Refused):
            run("alone")


@pytest.mark.parametrize("command", ["unlock", "alone"])
def test_by_hand_the_other_runs_are_not_checked(cloud, monkeypatch, command):
    monkeypatch.delenv("SYSTEM_ACCESSTOKEN", raising=False)
    assert run(command) == 0 and not cloud.calls


@pytest.mark.parametrize("cuts, works", [(0, True), (4, True), (5, False)])
def test_a_short_network_cut_is_not_a_failure(monkeypatch, cuts, works):
    tries = []

    class Answer:
        status, headers = 200, {}
        read = staticmethod(lambda: b"ok")
        __enter__ = lambda self: self
        __exit__ = lambda *_: None

    def urlopen(request, timeout):
        tries.append(1)
        if len(tries) <= cuts:
            raise azure.urllib.error.URLError("The handshake operation timed out")
        return Answer()

    monkeypatch.setattr(azure.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(azure, "RETRY_S", 0)
    if works:
        assert azure.send("GET", "https://example.com/a")[2] == b"ok"
    else:
        with pytest.raises(azure.Refused, match="No connection to example.com"):
            azure.send("GET", "https://example.com/a")
