import json
import logging

from hsagent import log


def test_secrets_are_masked(capsys):
    log.register_secrets(["supersecretvalue123"])
    logger = log.setup("INFO")
    log.event(logger, "llm.call", header="Bearer supersecretvalue123")
    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert "supersecretvalue123" not in json.dumps(line)
    assert line["header"] == "Bearer ***"
