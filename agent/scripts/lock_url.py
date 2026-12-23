"""Writes LOCK_URL (container "agent" + a 7-day SAS token) into ~/.boxbox/agent.env, prints only its expiry."""

import base64
import datetime as dt
import hashlib
import hmac
import os
import re
import sys
import urllib.parse
from pathlib import Path

import requests

CONTAINER, VERSION = "agent", "2021-08-06"
PERMISSIONS = "rcw"            # read, create the blob, write (lease, metadata), in the order Azure requires; one container only
DAYS = 6.9                     # Azure allows 7 days at most for a token signed by a role (account keys are off)


def settings(path: Path) -> dict:
    values = {}
    for line in path.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip('"')
    return values


def main() -> int:
    home = Path.home() / ".boxbox"
    azure, target = settings(home / "azure.env"), home / "agent.env"
    account = azure["STORAGE_ACCOUNT"]
    token = requests.post(f"https://login.microsoftonline.com/{azure['ARM_TENANT_ID']}/oauth2/v2.0/token", data={
        "grant_type": "client_credentials", "client_id": azure["ARM_CLIENT_ID"],
        "client_secret": azure["ARM_CLIENT_SECRET"], "scope": "https://storage.azure.com/.default"}, timeout=30)
    token.raise_for_status()
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    start, expiry = now - dt.timedelta(minutes=5), now + dt.timedelta(days=DAYS)
    iso = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    r = requests.post(f"https://{account}.blob.core.windows.net/?restype=service&comp=userdelegationkey",
                      headers={"Authorization": "Bearer " + token.json()["access_token"], "x-ms-version": VERSION},
                      data=f"<?xml version='1.0' encoding='utf-8'?><KeyInfo><Start>{iso(start)}</Start>"
                           f"<Expiry>{iso(expiry)}</Expiry></KeyInfo>", timeout=30)
    r.raise_for_status()
    key = {k: re.search(f"<{k}>([^<]*)</{k}>", r.text).group(1)
           for k in ("SignedOid", "SignedTid", "SignedStart", "SignedExpiry", "SignedService", "SignedVersion", "Value")}
    fields = [PERMISSIONS, iso(start), iso(expiry), f"/blob/{account}/{CONTAINER}", key["SignedOid"], key["SignedTid"],
              key["SignedStart"], key["SignedExpiry"], key["SignedService"], key["SignedVersion"],
              "", "", "", "", "https", VERSION, "c", "", "", "", "", "", "", ""]
    sig = base64.b64encode(hmac.new(base64.b64decode(key["Value"]), "\n".join(fields).encode(), hashlib.sha256).digest())
    query = urllib.parse.urlencode({
        "sp": PERMISSIONS, "st": iso(start), "se": iso(expiry), "skoid": key["SignedOid"], "sktid": key["SignedTid"],
        "skt": key["SignedStart"], "ske": key["SignedExpiry"], "sks": key["SignedService"], "skv": key["SignedVersion"],
        "spr": "https", "sv": VERSION, "sr": "c", "sig": sig.decode()})
    url = f"https://{account}.blob.core.windows.net/{CONTAINER}?{query}"

    lines = [l for l in target.read_text().splitlines() if not l.startswith("LOCK_URL=")] if target.exists() else []
    old = os.umask(0o077)
    try:
        target.write_text("\n".join(lines + [f"LOCK_URL={url}"]) + "\n")
    finally:
        os.umask(old)
    target.chmod(0o600)
    print(f"LOCK_URL written to {target}, expires {iso(expiry)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
