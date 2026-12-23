import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest


class _Health:
    status_code = 200

    @staticmethod
    def json():
        return {"status": "ok", "database": "ok"}


@pytest.fixture(autouse=True)
def no_network_for_app_checks(monkeypatch):
    """Apps of the tests have fake addresses: their /health answers ok without any network."""
    from hsagent.agent import Agent
    monkeypatch.setattr(Agent, "http_get", staticmethod(lambda url, timeout: _Health()))
