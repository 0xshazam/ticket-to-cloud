#!/usr/bin/env bash
# Saves, restores, pauses, repairs and deletes one app.
set -euo pipefail
umask 077
export PATH=$HOME/.local/bin:$PATH # Ansible, also when started by the runner service

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
scripts=$root/pipelines/scripts
# shellcheck source=/dev/null
if [ -z "${ARM_CLIENT_SECRET:-}" ] && [ -f ~/.boxbox/azure.env ]; then set -a; . ~/.boxbox/azure.env; set +a; fi
export ANSIBLE_CONFIG=$root/ansible/ansible.cfg

app=${REQ_APP_NAME:-}
work=$(mktemp -d -p "${AGENT_TEMPDIRECTORY:-${TMPDIR:-/tmp}}")
restore=${REQ_RESTORE_FROM:-}
restore=${restore//[[:space:]]/} # the agent sends one space when there is nothing to restore
if [ "$restore" = none ]; then restore=; fi
export LOCAL_DIR=$work
ip=
undo=()

azure() { python3 "$scripts/azure.py" "$@"; }
# Gives a value to the next pipeline steps.
share() { if [ -n "${TF_BUILD:-}" ]; then echo "##vso[task.setvariable variable=$1]$2"; fi; }
stage() {
    echo "--- $1"
    if [ -n "${TF_BUILD:-}" ]; then python3 "$scripts/contract.py" stage "$1"; fi
}
# Without "=", ansible reads -o.
on_vm() {
    "$@" -i "$ip," -u boxbox --private-key "$work/key" \
        "--ssh-common-args=-o UserKnownHostsFile=$work/known_hosts -o StrictHostKeyChecking=accept-new"
}

# Undo after a failure, last change first.
leave() {
    local status=$? step
    trap - EXIT
    set +e
    if [ "$status" != 0 ]; then
        for ((step = ${#undo[@]} - 1; step >= 0; step--)); do ${undo[step]}; done
    fi
    rm -rf "$work"
    exit "$status"
}
trap leave EXIT

start_api() {
    echo "Starting the API again"
    on_vm ansible all --become -m ansible.builtin.command -a "systemctl start inventaire"
}

connect() {
    ip=$(azure address)
    azure open-ssh "$(curl -4 -fsS --max-time 10 --retry 5 --retry-all-errors https://api.ipify.org)"
    python3 "$scripts/vault.py" "$app-ssh-key" >"$work/key"
}

save() {
    connect
    undo+=(start_api)
    on_vm ansible-playbook "$root/ansible/backup.yml"
    backup=$(azure upload "$work/db.dump" "$(cat "$work/fingerprint")")
    echo "Saved and checked: $backup ($(cut -d- -f1 "$work/fingerprint") items)"
    azure prune || echo "The old backups could not be deleted. The new one is safe."
}

answers() {
    echo "Waiting for http://$ip"
    curl -fsS -o /dev/null --max-time 5 --retry 40 --retry-delay 3 --retry-all-errors "http://$ip/health" 2>/dev/null ||
        { echo "The app does not answer"; exit 1; }
}
online() {
    ip=$(azure address)
    answers
    "$scripts/app.sh" test
    share APP_ADDRESS "$ip"
}

state() {
    vm=$(azure state)
    echo "VM: $vm"
}
need_vm() { if [ "$vm" = absent ]; then echo "This app has no VM any more: it needs a new deployment"; exit 1; fi; }

case ${1:-} in
backup)
    stage backup
    state
    if [ "$vm" != running ]; then echo "The app is not running: nothing to do"; exit 1; fi
    save
    start_api
    undo=()
    answers
    share BACKUP_PATH "$backup"
    ;;
check | restore)
    if [ -z "$restore" ]; then
        echo "No backup to restore"
        exit 0
    fi
    stage restore
    FINGERPRINT=$(azure download "$restore" "$work/db.dump")
    export FINGERPRINT
    if [ "$1" = check ]; then
        echo "The backup $restore is ready"
        exit 0
    fi
    state
    need_vm
    connect
    on_vm ansible-playbook "$root/ansible/restore.yml"
    echo "Restored and checked: $restore (${FINGERPRINT%%-*} items)"
    ;;
stop)
    stage terraform
    state
    need_vm
    azure stop
    ;;
start)
    stage terraform
    state
    need_vm
    azure start
    stage test
    online
    ;;
repair)
    stage ansible
    state
    need_vm
    if [ "$vm" = stopped ]; then azure start; fi
    azure open-ssh "$(curl -4 -fsS --max-time 10 --retry 5 --retry-all-errors https://api.ipify.org)"
    REQ_TEAM=$(azure team)
    export REQ_TEAM
    undo+=("$scripts/app.sh rollback" "stage rollback")
    "$scripts/app.sh" ansible
    stage test
    online
    ;;
destroy)
    if [ "${REQ_BACKUP:-}" = false ] || [ "${REQ_BACKUP:-}" = False ]; then
        stage terraform
        azure owner
        "$scripts/app.sh" destroy
        exit 0
    fi
    stage backup
    state
    if [ "$vm" = absent ]; then
        backup=$(azure latest)
        echo "Nothing to save. Last backup: ${backup:-none}"
    else
        if [ "$vm" = stopped ]; then
            undo+=("azure stop")
            azure start
        fi
        save
    fi
    stage terraform
    REQ_BACKUP=false "$scripts/app.sh" destroy
    undo=()
    share BACKUP_PATH "$backup"
    ;;
latest)
    azure latest
    exit 0
    ;;
*)
    echo "Usage: lifecycle.sh backup|restore|stop|start|repair|destroy|check|latest"
    exit 2
    ;;
esac
echo "Done: $1"
