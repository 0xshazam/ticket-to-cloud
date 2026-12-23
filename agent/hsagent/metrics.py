"""Prometheus metrics of the agent on :9108/metrics, without any extra library."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HELP = {
    "hsagent_active": "1 if this agent acts (it holds the lock, or runs alone), 0 on standby",
    "hsagent_last_pass_timestamp_seconds": "Unix time of the last move of the main loop",
    "hsagent_app_up": "1 if the app answers /health with its database, 0 if not. Only apps that should run",
    "hsagent_oldest_ticket_without_url_seconds": "Age of the oldest open request still without URLs, 0 if none",
}


def render(agent) -> str:
    """Text format of Prometheus. A standby agent only says that it is alive and on standby."""
    active = 1 if agent.active is not False else 0
    lines = []

    def gauge(name, samples):
        lines.extend([f"# HELP {name} {HELP[name]}", f"# TYPE {name} gauge"])
        lines.extend(f"{name}{labels} {value}" for labels, value in samples)

    gauge("hsagent_active", [("", active)])
    gauge("hsagent_last_pass_timestamp_seconds", [("", f"{agent.last_pass:.0f}")])
    apps = sorted(agent.app_up.items()) if active else []
    gauge("hsagent_app_up", [(f'{{app="{app}"}}', up) for app, up in apps])
    gauge("hsagent_oldest_ticket_without_url_seconds", [("", int(agent.oldest_without_url()))] if active else [])
    return "\n".join(lines) + "\n"


def serve(agent, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.split("?")[0] != "/metrics":
                self.send_error(404)
                return
            body = render(agent).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):          # no access log: the agent log stays readable
            pass

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, name="metrics", daemon=True).start()
    return server
