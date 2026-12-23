"""app.sh refuses what it cannot do, before it touches Azure."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts" / "app.sh"
pytestmark = pytest.mark.skipif(os.name == "nt" or not shutil.which("bash"), reason="needs Linux")


def run(tmp_path, command, **env):
    base = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "REQ_APP_NAME": "stock-logi", "REQ_TICKET_ID": "42"}
    return subprocess.run(["bash", str(SCRIPT), command], env=base | env, capture_output=True, text=True, timeout=20)


@pytest.mark.parametrize("command", ["stop", "start", "repair", "restore"])
def test_actions_of_lifecycle_sh_are_never_a_false_success(tmp_path, command):
    assert run(tmp_path, command).returncode != 0


@pytest.mark.parametrize("value", ["true", "True"])
def test_never_deletes_when_a_backup_was_asked(tmp_path, value):
    done = run(tmp_path, "destroy", REQ_BACKUP=value)
    assert done.returncode == 1 and "Nothing was deleted" in done.stdout


def test_an_app_of_another_ticket_is_never_changed(tmp_path):
    """The owner check comes before Terraform: here it fails, and Terraform is never reached."""
    tools = tmp_path / ".local" / "bin"
    tools.mkdir(parents=True)
    for name, text in {"python3": 'echo "$2" >&2; exit 1', "terraform": "echo reached-terraform >&2"}.items():
        (tools / name).write_text(f"#!/bin/sh\n{text}\n")
        (tools / name).chmod(0o755)
    done = run(tmp_path, "terraform")
    assert done.returncode == 1 and "owner" in done.stderr and "reached-terraform" not in done.stderr


@pytest.mark.parametrize("name", ["", "My App", "a;ls", "-rf"])
def test_bad_name_is_refused(tmp_path, name):
    assert run(tmp_path, "destroy", REQ_APP_NAME=name).returncode == 1


def test_rollback_does_nothing_when_no_version_worked_before(tmp_path):
    done = run(tmp_path, "rollback")
    assert done.returncode == 0 and "nothing to put back" in done.stdout


@pytest.mark.parametrize("version", ["dev", "$(id)", "--help", "0" * 40])
def test_rollback_only_runs_code_of_our_history(tmp_path, version):
    """The version is read on the VM: it must never choose which code runs on our laptop."""
    work = tmp_path / ".boxbox" / "work" / "stock-logi"
    work.mkdir(parents=True)
    (work / "previous").write_text(version)
    done = run(tmp_path, "rollback")
    assert done.returncode == 1 and "not put back" in done.stdout
