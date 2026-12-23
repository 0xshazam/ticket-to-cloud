"""agent.sh: never two agents, and a bad version gives its place back to the previous one."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts" / "agent.sh"
pytestmark = pytest.mark.skipif(os.name == "nt" or not shutil.which("bash"), reason="needs Linux")

# A small Docker: one file per container, which contains "running IMAGE" or "stopped IMAGE".
DOCKER = r"""#!/bin/bash
cd "$STATE"; echo "$*" >>log
two() { [ "$(grep -l running c-* 2>/dev/null | wc -l)" -le 1 ] || echo "TWO AGENTS" >>log; }
case $1 in
info) [ -z "$NO_DOCKER" ] ;;
build) [ -z "$BAD_BUILD" ] ;;
inspect) [ -f "c-$4" ] || exit 1
    case $3 in *Running*) grep -q running "c-$4" && echo true || echo false ;; *) echo "${HEALTH:-healthy}" ;; esac ;;
rename) [ -f "c-$2" ] && [ ! -f "c-$3" ] && mv "c-$2" "c-$3" ;;
stop) sed -i s/running/stopped/ "c-${@: -1}" ;;
start) sed -i s/stopped/running/ "c-$2"; two ;;
rm) rm "c-${@: -1}" ;;
run) echo "running ${@: -1}" >"c-$4"; two ;;
esac
"""


@pytest.fixture
def deploy(tmp_path):
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "docker").write_text(DOCKER)
    (tools / "git").write_text('#!/bin/bash\n[ -z "$NOT_IN_MAIN" ]\n')
    (tools / "sleep").write_text("#!/bin/bash\n")
    for tool in tools.iterdir():
        tool.chmod(0o755)
    (tmp_path / "agent.env").write_text("")

    def run(agent="running hsagent:v1.0", **more):
        if agent:
            (tmp_path / "c-hsagent").write_text(agent)
        env = {"PATH": f"{tools}:/usr/bin:/bin", "HOME": str(tmp_path), "STATE": str(tmp_path), "VERSION": "v1.1",
               "AGENT_SETTINGS": str(tmp_path / "agent.env"), "HEALTH_TRIES": "3"} | more
        done = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=20)
        log = (tmp_path / "log").read_text() if (tmp_path / "log").exists() else ""
        assert "TWO AGENTS" not in log
        return done, {p.name[2:]: p.read_text().strip() for p in tmp_path.glob("c-*")}

    return run


def test_update(deploy):
    done, containers = deploy()
    assert done.returncode == 0, done.stdout + done.stderr
    assert containers == {"hsagent": "running hsagent:v1.1"}


@pytest.mark.parametrize("agent", ["", "stopped hsagent:v1.0"])
def test_never_starts_an_agent_that_was_not_running(deploy, agent):
    done, containers = deploy(agent)
    assert done.returncode == 0 and "none was started" in done.stdout
    assert "running" not in "".join(containers.values())


@pytest.mark.parametrize("health", ["unhealthy", "starting"])
def test_bad_version_gives_its_place_back(deploy, health):
    done, containers = deploy(HEALTH=health)
    assert done.returncode == 1
    assert containers == {"hsagent": "running hsagent:v1.0"}


@pytest.mark.parametrize("problem", [
    {"BAD_BUILD": "1"}, {"NOT_IN_MAIN": "1"}, {"VERSION": "main"}, {"VERSION": "v1;ls"}, {"AGENT_SETTINGS": "/none"},
])
def test_the_running_agent_is_not_touched(deploy, problem):
    done, containers = deploy(**problem)
    assert done.returncode == 1 and containers == {"hsagent": "running hsagent:v1.0"}


@pytest.mark.parametrize("works", [True, False])
def test_laptop_with_minikube(deploy, tmp_path, works):
    (tmp_path / "c-boxbox").write_text("running minikube")
    platform = tmp_path / "bin" / "platform"
    platform.write_text(f'#!/bin/bash\necho "$*" >"$STATE/platform"\n{"true" if works else "false"}\n')
    platform.chmod(0o755)
    done, containers = deploy("", PLATFORM=str(platform))
    assert (done.returncode == 0) == works
    assert (tmp_path / "platform").read_text().split() == ["update", "v1.1"]
    assert "hsagent" not in containers


def test_laptop_without_docker(deploy):
    done, _ = deploy("", NO_DOCKER="1")
    assert done.returncode == 0 and "no agent was updated" in done.stdout
