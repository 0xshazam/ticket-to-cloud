"""Command line of the agent."""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import time
from pathlib import Path

from . import __version__, contract
from .boards import BoardsError
from .config import Config, ConfigError
from .llm import LLM, LLMError
from .log import event, register_secrets, setup
from .pipeline import FakePipeline, PipelineError, backend

FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "tickets.json"


def build_agent(config: Config, logger: logging.Logger):
    from .agent import Agent
    from .boards import Boards
    from .decisions import DecisionLog
    config.require(need_llm=True, need_azdo=True)
    heartbeat = Path(config.heartbeat_file) if config.heartbeat_file else None
    return Agent(Boards(config), LLM(config), backend(config), logger, DecisionLog(logger, config.log_dir), heartbeat,
                 resolved_delay_s=config.resolved_delay_s,
                 pause_file=Path(config.pause_file) if config.pause_file else None, leadership=leadership(config, logger),
                 runbook_url=config.runbook_url)


def leadership(config: Config, logger: logging.Logger):
    if not config.lock_url:
        return None
    from .lock import BlobLock, Leadership
    return Leadership(BlobLock(config.lock_url, config.lock_holder), logger)


def cmd_lock(config: Config) -> int:
    """Who holds the lock, without the token."""
    from .lock import BlobLock
    if not config.lock_url:
        print("LOCK_URL is not set: one agent, no lock")
        return 1
    print(json.dumps(BlobLock(config.lock_url, config.lock_holder).info()))
    return 0


def cmd_serve(config: Config, logger: logging.Logger) -> int:
    agent = build_agent(config, logger)
    event(logger, "agent.start", version=config.agent_version or "dev", code=__version__,
          fake_pipeline=config.fake_pipeline, pipeline=config.pipeline_name, resolved_delay_s=config.resolved_delay_s)

    def stop(signum, _frame):
        event(logger, "agent.stopping", signal=signal.Signals(signum).name, version=config.agent_version or "dev")
        agent.stopping.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, stop)
    if config.metrics_port:
        from .metrics import serve
        serve(agent, config.metrics_port)
        event(logger, "metrics.serving", port=config.metrics_port, path="/metrics")
    agent.serve(config.boards_poll_seconds)
    return 0


def cmd_once(ticket: int, config: Config, logger: logging.Logger) -> int:
    agent = build_agent(config, logger)
    done = agent.process(ticket)
    event(logger, "ticket.done", ticket=ticket, step=done)
    agent.pool.shutdown(wait=True)
    return 0


def cmd_eval(path: str, config: Config, logger: logging.Logger, min_score: int | None = None, pause_s: float = 0) -> int:
    """Each example ticket through the real LLM and the rules in code; prints a score."""
    from .text import html_to_text, language
    from .understand import read
    llm = LLM(config)
    tickets = json.loads(Path(path).read_text(encoding="utf-8"))
    passed = 0
    for t in tickets:
        text = f"Title: {t['title']}\n\n{html_to_text(t['description'])}"
        exp = t["expect"]
        try:
            d, info = read(llm, text, lang=language(text))
        except LLMError as exc:                      # counted as failed, the other tickets are still scored
            event(logger, "eval", logging.WARNING, ticket=t["id"], ok=False, error=str(exc)[:120])
            time.sleep(pause_s)
            continue
        want = "deploy" if exp["outcome"] == "deploy_or_queue" else exp["outcome"]
        ok = d.outcome == want
        ok = ok and all(d.fields.get(k) == exp[k] for k in ("app_name", "region", "team") if k in exp and want == "deploy")
        ok = ok and all(m in d.missing for m in exp.get("missing", []))
        if "reason" in exp and want == "ask":
            ok = ok and exp["reason"] in d.problems
        if "reason" in exp and want == "refuse":
            ok = ok and exp["reason"] == d.reason
        if "manipulation" in exp:
            ok = ok and exp["manipulation"] == d.manipulation
        passed += ok
        event(logger, "eval", ticket=t["id"], ok=ok, outcome=d.outcome, expected=want, fields=d.fields,
              missing=d.missing, problems=d.problems, reason=d.reason, manipulation=d.manipulation,
              lang=d.language, latency_ms=info["latency_ms"])
        time.sleep(pause_s)                          # stay under the provider's rate limit
    need = len(tickets) if min_score is None else min_score
    event(logger, "eval.score", passed=passed, total=len(tickets), required=need)
    return 0 if passed >= need else 3


def cmd_pause(config: Config, on: bool) -> int:
    """Pause switch, seen at the next pass."""
    if not config.pause_file:
        print("PAUSE_FILE (or LOG_DIR) is not set")
        return 1
    path = Path(config.pause_file)
    if on:
        path.write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) + "\n")
        print(f"paused: the agent starts nothing until 'hsagent resume' ({path})")
    else:
        path.unlink(missing_ok=True)
        print("resumed")
    return 0


def cmd_health(config: Config, max_age: int) -> int:
    if not config.heartbeat_file:
        print("HEARTBEAT_FILE is not set")
        return 1
    try:
        age = time.time() - int(Path(config.heartbeat_file).read_text().strip())
    except (OSError, ValueError):
        print("no heartbeat yet")
        return 1
    print(f"last pass {int(age)}s ago")
    return 0 if age <= max_age else 1


def cmd_check(config: Config, logger: logging.Logger) -> int:
    event(logger, "agent.start", version=__version__, fake_pipeline=config.fake_pipeline,
          pipeline=config.pipeline_name, missing_azdo=config.missing(need_azdo=True))
    info = LLM(config).ping()
    event(logger, "llm.ok", model=info["model"], latency_ms=info["latency_ms"], usage=info["usage"])
    return 0


def cmd_validate(kind: str, path: str, logger: logging.Logger) -> int:
    message = json.loads(Path(path).read_text(encoding="utf-8"))
    contract.validate(kind, message)
    event(logger, "contract.valid", kind=kind, file=path)
    return 0


def cmd_orphans(path: str, config: Config, logger: logging.Logger) -> int:
    """Exit 0: every app resource belongs to a ticket. Exit 4: orphans, one log line each."""
    from .agent import Agent
    from .boards import Boards
    from . import orphans
    config.require(need_azdo=True)
    text = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
    resources = orphans.load(text)
    agent = Agent(Boards(config), None, None, logger, None, workers=1)
    owners = orphans.owners_from_agent(agent)
    found = orphans.find_orphans(resources, owners)
    for o in found:
        event(logger, "orphan", logging.WARNING, **o)
    event(logger, "orphans.summary", resources=len(resources), apps_owned=sorted(owners), orphans=len(found))
    return 4 if found else 0


def cmd_run(args: argparse.Namespace, config: Config, logger: logging.Logger) -> int:
    request = contract.make_request(
        action=args.action, ticket_id=args.ticket, app_name=args.app, attempt=args.attempt,
        region=args.region, team=args.team,
    )
    event(logger, "request.built", **request)
    runner = FakePipeline(fail=args.fail) if args.fake else backend(config, fail=args.fail)
    result = runner.run(request, logger)
    event(logger, "result.read", status=result["status"], run_id=result["run_id"],
          failed_stage=result["failed_stage"], error=result["error"], duration_s=result["duration_s"])
    if result["status"] == "succeeded" and result["front_url"]:
        # Same two lines as on the ticket.
        print(f"FRONT_URL={result['front_url']}\nAPI_URL={result['api_url']}")
        return 0
    return 0 if result["status"] == "succeeded" else 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hsagent")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="watch Boards and handle tickets")
    o = sub.add_parser("once", help="handle one ticket once")
    o.add_argument("--ticket", type=int, required=True)
    e = sub.add_parser("eval", help="example tickets through the LLM and the rules")
    e.add_argument("file", nargs="?", default=str(FIXTURES))
    e.add_argument("--min-score", type=int, help="exit 3 below this number of good answers (default: all)")
    e.add_argument("--pause", type=float, default=0, help="seconds between two tickets (rate limit)")
    hc = sub.add_parser("health", help="exit 0 if the serve loop ran recently")
    hc.add_argument("--max-age", type=int, default=120)
    sub.add_parser("check", help="configuration and one LLM call")
    sub.add_parser("pause", help="pause switch: the agent starts nothing until resume")
    sub.add_parser("resume", help="end the pause")
    sub.add_parser("lock", help="who holds the lock of the active agent")
    v = sub.add_parser("validate", help="validate a contract message")
    v.add_argument("kind", choices=["request", "result"])
    v.add_argument("file")
    orph = sub.add_parser("orphans", help="resources of the group that no ticket owns (Azure JSON, file or -)")
    orph.add_argument("file", nargs="?", default="-")
    r = sub.add_parser("run", help="start the app pipeline and read result.json")
    r.add_argument("--ticket", type=int, required=True)
    r.add_argument("--app", required=True)
    r.add_argument("--action", default="deploy", choices=contract.ACTIONS)
    r.add_argument("--attempt", type=int, default=1)
    r.add_argument("--region", default=contract.ALLOWED_REGION)
    r.add_argument("--team", default="test")
    r.add_argument("--fake", action="store_true", help="use the local fake pipeline")
    r.add_argument("--fail", action="store_true", help="fake pipeline returns a failure")
    args = parser.parse_args(argv)

    config = Config.from_env()
    register_secrets(config.secrets())
    if args.cmd == "health":
        return cmd_health(config, args.max_age)
    if args.cmd == "lock":
        return cmd_lock(config)
    if args.cmd in ("pause", "resume"):
        return cmd_pause(config, args.cmd == "pause")
    logger = setup(config.log_level, config.log_dir)
    try:
        if args.cmd == "serve":
            return cmd_serve(config, logger)
        if args.cmd == "once":
            return cmd_once(args.ticket, config, logger)
        if args.cmd == "eval":
            return cmd_eval(args.file, config, logger, args.min_score, args.pause)
        if args.cmd == "check":
            return cmd_check(config, logger)
        if args.cmd == "validate":
            return cmd_validate(args.kind, args.file, logger)
        if args.cmd == "orphans":
            return cmd_orphans(args.file, config, logger)
        return cmd_run(args, config, logger)
    except (ConfigError, LLMError, PipelineError, BoardsError, contract.ContractError, OSError) as exc:
        event(logger, "error", logging.ERROR, kind=type(exc).__name__, detail=str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
