"""Tests the app from outside."""

import json
import sys
import urllib.error
import urllib.request


def call(url, method="GET", body=None):
    data = json.dumps(body).encode() if body else None
    request = urllib.request.Request(url, data, {"Content-Type": "application/json"}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, ""


def check(label, ok):
    print(("OK   " if ok else "FAIL ") + label)
    if not ok:
        sys.exit(1)


def main(base):
    status, page = call(base + "/")
    check("website", status == 200 and "config.js" in page)
    status, config = call(base + "/config.js")
    check("website uses the API of its own address", status == 200 and 'API_URL = ""' in config)
    status, health = call(base + "/health")
    check(f"health {health}", status == 200 and json.loads(health)["database"] == "ok")

    items = base + "/api/items"
    status, created = call(items, "POST", {"name": "smoke-test", "quantity": 1, "price": 1.5})
    check("create an item", status == 201)
    item = f"{items}/{json.loads(created)['id']}"
    try:
        check("read it", call(item)[0] == 200)
        status, changed = call(item, "PUT", {"name": "smoke-test", "quantity": 2, "price": 1.5})
        check("change it", status == 200 and json.loads(changed)["quantity"] == 2)
    finally:
        deleted = call(item, "DELETE")[0]
    check("delete it", deleted == 204 and call(item)[0] == 404)


if __name__ == "__main__":
    main(sys.argv[1].rstrip("/"))
