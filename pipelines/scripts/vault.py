"""Prints one secret of the Key Vault."""

import json
import os
import sys
import urllib.parse

from azure import Refused, login, send

VAULT = os.environ.get("KEY_VAULT", "")


def main(name):
    if not VAULT:
        raise Refused("KEY_VAULT is missing")
    url = f"https://{VAULT}.vault.azure.net/secrets/{urllib.parse.quote(name)}?api-version=7.4"
    status, _, content = send("GET", url, {"Authorization": f"Bearer {login('https://vault.azure.net')}"})
    if status != 200:
        raise Refused(f"The Key Vault answered HTTP {status}")
    print(json.loads(content)["value"])


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except Refused as problem:
        sys.exit(str(problem))
