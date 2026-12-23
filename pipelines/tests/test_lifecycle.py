"""lifecycle.sh: the order of the steps. Above all, nothing is deleted without a backup."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts" / "lifecycle.sh"
pytestmark = pytest.mark.skipif(os.name == "nt" or not shutil.which("bash"), reason="needs Linux")

NAME = "stock-logi_42_20261220T100000Z.dump"
# Each fake tool writes its call in a log. FAIL names the one that fails.
FAKE = """#!/bin/bash
echo "{label} $*" >>"$LOG"
case "{label} $*" in "$FAIL"*) [ -z "$FAIL" ] || exit 1 ;; esac
{answer}
"""
AZURE = """case $1 in state) echo "$VM";; address) echo 203.0.113.10;; team) echo logistique;;
latest) echo "$LATEST";; upload) echo "%s";; download) echo 3-abc;; esac""" % NAME
PLAYBOOK = 'case "$*" in *backup.yml*) echo dump >"$LOCAL_DIR/db.dump"; echo 3-abc >"$LOCAL_DIR/fingerprint";; esac'


@pytest.fixture
def lifecycle(tmp_path):
    scripts, tools = tmp_path / "repo/pipelines/scripts", tmp_path / "bin"
    scripts.mkdir(parents=True)
    tools.mkdir()
    shutil.copy(SCRIPT, scripts)

    def fake(path, label, answer=""):
        path.write_text(FAKE.format(label=label, answer=answer))
        path.chmod(0o755)

    fake(scripts / "app.sh", "app")
    fake(tools / "azure", "azure", AZURE)
    fake(tools / "ansible-playbook", "playbook", PLAYBOOK)
    fake(tools / "ansible", "ansible")
    fake(tools / "curl", "curl", 'case "$*" in *ipify*) echo 198.51.100.7;; esac')
    (tools / "python3").write_text('#!/bin/bash\ncase $1 in *azure.py) shift; exec azure "$@";; *vault.py) echo key;;'
                                   ' *contract.py) echo "stage $3" >>"$LOG";; esac\n')
    (tools / "python3").chmod(0o755)

    def run(command, fail="", vm="running", latest="", **more):
        log = tmp_path / "log"
        log.write_text("")
        env = {"PATH": f"{tools}:/usr/bin:/bin", "HOME": str(tmp_path), "TMPDIR": str(tmp_path), "LOG": str(log),
               "FAIL": fail, "VM": vm, "LATEST": latest, "TF_BUILD": "True", "ARM_CLIENT_SECRET": "x",
               "REQ_APP_NAME": "stock-logi", "REQ_TICKET_ID": "42"} | more
        done = subprocess.run(["bash", str(scripts / "lifecycle.sh"), command], env=env, capture_output=True,
                              text=True, timeout=30)
        assert not list(tmp_path.glob("tmp.*")), "the copy and the key must be deleted from the runner"
        return done, log.read_text().splitlines()

    return run


def position(calls, start):
    return next((i for i, call in enumerate(calls) if call.startswith(start)), None)


def test_destroy_saves_then_deletes(lifecycle):
    done, calls = lifecycle("destroy")
    assert done.returncode == 0, done.stderr
    assert position(calls, "azure upload") < position(calls, "app destroy")
    assert f"variable=BACKUP_PATH]{NAME}" in done.stdout
    assert position(calls, "ansible all") is None, "the API stays closed between the backup and the deletion"


@pytest.mark.parametrize("fail", ["azure state", "azure address", "azure open-ssh", "playbook", "azure upload"])
def test_no_backup_no_deletion(lifecycle, fail):
    done, calls = lifecycle("destroy", fail=fail)
    assert done.returncode != 0
    assert position(calls, "app destroy") is None
    assert "BACKUP_PATH" not in done.stdout


@pytest.mark.parametrize("fail", ["playbook", "azure upload", "app destroy"])
def test_the_app_comes_back_after_a_failure(lifecycle, fail):
    _, calls = lifecycle("destroy", fail=fail)
    restart = calls[position(calls, "ansible all")]
    assert "systemctl start inventaire" in restart
    assert "--ssh-common-args=-o" in restart, "found on a real VM: ansible refuses it without ="


def test_old_backups_never_block(lifecycle):
    done, calls = lifecycle("destroy", fail="azure prune")
    assert done.returncode == 0 and position(calls, "app destroy")


def test_destroy_wakes_a_stopped_app(lifecycle):
    done, calls = lifecycle("destroy", vm="stopped")
    assert done.returncode == 0
    assert position(calls, "azure start") < position(calls, "playbook") < position(calls, "app destroy")
    assert position(calls, "azure stop") is None


def test_a_stopped_app_is_stopped_again_after_a_failure(lifecycle):
    _, calls = lifecycle("destroy", vm="stopped", fail="azure upload")
    assert position(calls, "ansible all") < position(calls, "azure stop")


def test_second_attempt_still_gives_the_backup(lifecycle):
    done, calls = lifecycle("destroy", vm="absent", latest=NAME)
    assert done.returncode == 0 and position(calls, "app destroy")
    assert f"variable=BACKUP_PATH]{NAME}" in done.stdout


def test_backup_alone_keeps_the_app_running(lifecycle):
    done, calls = lifecycle("backup")
    assert done.returncode == 0 and position(calls, "ansible all") > position(calls, "azure upload")
    assert position(calls, "app destroy") is None


def test_stop_and_start(lifecycle):
    done, calls = lifecycle("stop")
    assert done.returncode == 0 and calls[-1].startswith("azure stop")
    done, calls = lifecycle("start", vm="stopped")
    assert position(calls, "azure start") < position(calls, "app test")
    assert "variable=APP_ADDRESS]203.0.113.10" in done.stdout


def test_start_fails_if_the_app_does_not_work(lifecycle):
    done, _ = lifecycle("start", vm="stopped", fail="app test")
    assert done.returncode != 0 and "APP_ADDRESS" not in done.stdout


def test_repair_installs_then_tests(lifecycle):
    done, calls = lifecycle("repair", vm="stopped")
    assert done.returncode == 0
    assert position(calls, "azure start") < position(calls, "app ansible") < position(calls, "app test")


@pytest.mark.parametrize("command", ["stop", "start", "repair", "restore"])
def test_a_lost_vm_is_never_replaced_silently(lifecycle, command):
    done, calls = lifecycle(command, vm="absent", REQ_RESTORE_FROM=NAME)
    assert done.returncode != 0 and not [c for c in calls if c.startswith("app ")]


def test_restore(lifecycle):
    done, calls = lifecycle("restore", REQ_RESTORE_FROM=NAME)
    assert done.returncode == 0 and "Restored and checked" in done.stdout
    assert position(calls, f"azure download {NAME}") < position(calls, "playbook")


def test_stages_are_those_of_the_contract(lifecycle):
    for command in ("restore", "stop", "start", "repair", "destroy"):
        _, calls = lifecycle(command, REQ_RESTORE_FROM=NAME)
        stages = [c.split()[1] for c in calls if c.startswith("stage")]
        assert stages and set(stages) <= {"terraform", "ansible", "test", "backup", "restore"}


def test_latest_prints_only_the_name(lifecycle):
    done, _ = lifecycle("latest", latest=NAME)
    assert done.stdout.strip() == NAME


@pytest.mark.parametrize("value", [" ", "", "none"])
@pytest.mark.parametrize("command", ["check", "restore"])
def test_nothing_to_restore(lifecycle, command, value):
    """The agent sends one space when there is no backup: this is not an error (ticket 168)."""
    done, calls = lifecycle(command, REQ_RESTORE_FROM=value)
    assert done.returncode == 0 and calls == []


def test_the_backup_is_checked_before_a_vm_is_created(lifecycle):
    done, calls = lifecycle("check", vm="absent", REQ_RESTORE_FROM=NAME)
    assert done.returncode == 0 and calls == ["stage restore", f"azure download {NAME} {calls[1].split()[-1]}"]
    assert lifecycle("check", REQ_RESTORE_FROM=NAME, fail="azure download")[0].returncode != 0


@pytest.mark.parametrize("value", ["True", "true", ""])
def test_backup_unless_clearly_refused(lifecycle, value):
    _, calls = lifecycle("destroy", REQ_BACKUP=value)
    assert position(calls, "azure upload") < position(calls, "app destroy")


@pytest.mark.parametrize("value", ["False", "false"])
def test_destroy_without_backup(lifecycle, value):
    done, calls = lifecycle("destroy", REQ_BACKUP=value)
    assert done.returncode == 0 and calls == ["stage terraform", "azure owner", "app destroy"]
    _, calls = lifecycle("destroy", REQ_BACKUP=value, fail="azure owner")
    assert position(calls, "app destroy") is None


def test_pipeline_calls_every_action():
    pipeline = (SCRIPT.parents[1] / "app.yml").read_text()
    for call in ("lifecycle.sh check", "lifecycle.sh restore", "lifecycle.sh destroy", "lifecycle.sh ${{ parameters.action }}"):
        assert call in pipeline
    assert pipeline.index("lifecycle.sh check") < pipeline.index("app.sh terraform") < pipeline.index("app.sh ansible")
    assert pipeline.index("app.sh ansible") < pipeline.index("lifecycle.sh restore") < pipeline.index("app.sh test")


def test_scripts_can_be_started():
    """Windows hides this mode, so we read Git."""
    files = subprocess.run(["git", "ls-files", "-s", "*.sh"], cwd=SCRIPT.parent, capture_output=True, text=True, check=True)
    assert "lifecycle.sh" in files.stdout
    assert [line for line in files.stdout.splitlines() if not line.startswith("100755")] == []
