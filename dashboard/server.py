"""Local read-only Inventaire monitor."""
import http.client
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import model
from azure import Azure, SourceError, settings
from model import build, event, parse_item, samples, ticket

HOST, PORT = "127.0.0.1", 8765
ROOT = Path(__file__).parent
FILES = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"),
         "/app.js": ("app.js", "application/javascript"), "/scene.svg": ("scene.svg", "image/svg+xml")}
started = int(time.time())
sources = {}
links = {}
lock = threading.Lock()


class Boards:
    def __init__(self, azure):
        self.azure = azure
        self.cache = {}
        self.pool = ThreadPoolExecutor(4)

    def history(self, tid):
        return sorted((e for c in self.azure.comments(tid) if (e := event(c))), key=lambda e: e["at"])

    def read(self):
        requests, incidents, pending = [], [], {}
        for raw in self.azure.items():
            item = parse_item(raw)
            if not item:
                continue
            if item["incident"]:
                incidents.append(item)
                continue
            tid = item["id"]
            key = (raw.get("rev"), item["changed"])
            if self.cache.get(tid, (None,))[0] != key:
                pending[tid] = (key, self.pool.submit(self.history, tid))
            requests.append(item)
        missing = []
        for tid, (key, job) in pending.items():
            try:
                self.cache[tid] = (key, job.result())
            except Exception:
                missing.append(tid)
        self.cache = {t["id"]: self.cache[t["id"]] for t in requests if t["id"] in self.cache}
        return dict(tickets=[ticket(t, self.cache.get(t["id"], (None, []))[1]) for t in requests],
                    incidents=incidents, missing=missing)


def agent():
    conn = http.client.HTTPConnection("127.0.0.1", 9108, timeout=2)
    try:
        conn.request("GET", "/metrics")
        r = conn.getresponse()
        if r.status != 200:
            raise SourceError("Unavailable")
        lines = r.read(256000).decode().splitlines()
        gauges = {k: float(v) for k, v in (line.split() for line in lines
                  if line.startswith(("hsagent_active ", "hsagent_last_pass_timestamp_seconds ")))}
        apps = {m[1]: int(m[2]) for line in lines
                if (m := re.fullmatch(r'hsagent_app_up\{app="([a-z0-9-]+)"\} ([01])', line))}
        return dict(active=gauges["hsagent_active"] == 1, last=int(gauges["hsagent_last_pass_timestamp_seconds"]), apps=apps)
    finally:
        conn.close()


def poll(name, read, interval):
    failures = 0
    while True:
        try:
            value = read()
            with lock:
                sources[name] = dict(at=time.time(), data=value, error=None)
            failures = 0
        except Exception as exc:
            failures = min(3, failures + 1)
            with lock:
                current = sources.setdefault(name, dict(at=None, data=None))
                current["error"] = str(exc) if isinstance(exc, SourceError) else type(exc).__name__
        time.sleep(interval * (1 if name == "agent" else min(6, 2 ** failures)))


def snapshot():
    with lock:
        data = {key: value.copy() for key, value in sources.items()}
    boards = data.get("boards", {}).get("data")
    runs = data.get("runs", {}).get("data")
    metrics = samples(boards["tickets"], runs) if boards is not None and runs is not None else None
    return json.dumps(dict(started=started, now=time.time(), links=links, sources=data, samples=metrics),
                      allow_nan=False, separators=(",", ":")).encode()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("Host") != f"{HOST}:{PORT}" or self.headers.get("Sec-Fetch-Site") == "cross-site":
            self.send_error(403)
            return
        path = self.path.partition("?")[0]
        if path == "/api":
            content, mime = snapshot(), "application/json"
        elif path in FILES and (ROOT / FILES[path][0]).is_file():
            file, mime = FILES[path]
            content = (ROOT / file).read_bytes()
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, *args):
        pass


def main():
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    try:
        values = settings()
        pipeline = int(values["APP_PIPELINE_ID"])
    except (OSError, ValueError) as problem:
        raise SystemExit(f"Check ~/.boxbox/dashboard.env. {problem}") from None
    azure = Azure(values)
    model.OWNER = model.fingerprint(values["AGENT_ACCOUNT_ID"])
    links.update(project="https://dev.azure.com" + azure.project.removesuffix("_apis/"), pipeline=pipeline,
                 docs=values.get("DOCS_URL", ""))
    readers = [
        ("boards", Boards(azure).read, 9),
        ("runs", lambda: [build(r) for r in azure.builds(definitions=pipeline)], 12),
        ("runners", lambda: [dict(name=r["name"], status=r["status"], enabled=r["enabled"])
                            for r in azure.runners()], 25),
        ("agent", agent, 6)]
    for args in readers:
        threading.Thread(target=poll, args=args, daemon=True).start()
    print(f"Inventaire at http://{HOST}:{PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
