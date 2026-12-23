#!/usr/bin/env bash
# Creates, installs, tests and deletes one app.
set -euo pipefail
umask 077
export PATH=$HOME/.local/bin:$PATH # Terraform and Ansible, also when started by the runner service

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
# shellcheck source=/dev/null
if [ -z "${ARM_CLIENT_SECRET:-}" ] && [ -f ~/.boxbox/azure.env ]; then set -a; . ~/.boxbox/azure.env; set +a; fi

app=${REQ_APP_NAME:-}
[[ $app =~ ^[a-z][a-z0-9-]{1,18}[a-z0-9]$ ]] || { echo "REQ_APP_NAME is missing or not valid"; exit 1; }

work=${AGENT_TEMPDIRECTORY:-$HOME/.boxbox/work}/$app
mkdir -p "$work" "$HOME/.terraform.d/plugin-cache"
export TF_DATA_DIR=$work/terraform TF_IN_AUTOMATION=1 TF_PLUGIN_CACHE_DIR=$HOME/.terraform.d/plugin-cache
export ANSIBLE_CONFIG=$root/ansible/ansible.cfg

tf() { terraform -chdir="$root/terraform/app" "$@"; }
# A dead run must not block the app. If the check fails, Terraform still waits for the lock.
unlock() { python3 "$root/pipelines/scripts/azure.py" unlock || true; }
init() {
    tf init -input=false -no-color -reconfigure -backend-config="key=apps/$app.tfstate" \
        -backend-config="storage_account_name=${STORAGE_ACCOUNT:?}" >/dev/null
}
address() { tf output -raw public_ip; }

terraform_variables() {
    export TF_VAR_app_name=$app TF_VAR_ticket_id=${REQ_TICKET_ID:?} TF_VAR_team=${REQ_TEAM:-}
    export TF_VAR_resource_group_name=${RESOURCE_GROUP:?} TF_VAR_key_vault_name=${KEY_VAULT:?}
    TF_VAR_runner_ip=$(curl -4 -fsS --max-time 10 --retry 5 --retry-all-errors https://api.ipify.org)
    export TF_VAR_runner_ip
}

# Number of resources this app already has.
managed() {
    tf state pull | python3 -c '
import json, sys
text = sys.stdin.read().strip()
print(sum(r["mode"] == "managed" for r in json.loads(text)["resources"]) if text else 0)'
}

# Gives a value to the next pipeline steps.
share() { if [ -n "${TF_BUILD:-}" ]; then echo "##vso[task.setvariable variable=$1]$2"; fi; }

case ${1:-} in
terraform)
    python3 "$root/pipelines/scripts/azure.py" owner # an app of another ticket is never changed
    init
    terraform_variables
    existing=$(managed)
    if [ "$existing" = 0 ]; then share APP_IS_NEW true; fi
    unlock
    tf apply -input=false -no-color -auto-approve -lock-timeout=60s
    ip=$(address)
    share APP_ADDRESS "$ip"
    ;;
ansible)
    init
    ip=$(address)
    rm -f "$work/previous"
    curl -fsS --max-time 5 "http://$ip/health" 2>/dev/null |
        python3 -c 'import json, sys; print(json.load(sys.stdin)["version"])' >"$work/previous" 2>/dev/null || true
    trap 'rm -f "$work/key" "$work/known_hosts"' EXIT
    python3 "$root/pipelines/scripts/vault.py" "$app-ssh-key" >"$work/key"
    DB_PASSWORD=$(python3 "$root/pipelines/scripts/vault.py" "$app-db-password")
    APP_VERSION=$(git -C "$root" rev-parse --short HEAD)
    APP_LABEL=$app${REQ_TEAM:+ - $REQ_TEAM}
    export DB_PASSWORD APP_VERSION APP_LABEL
    ansible-playbook "$root/ansible/site.yml" -i "$ip," -u boxbox --private-key "$work/key" \
        --ssh-common-args "-o UserKnownHostsFile=$work/known_hosts -o StrictHostKeyChecking=accept-new"
    ;;
test)
    init
    python3 "$root/pipelines/scripts/smoke.py" "http://$(address)"
    ;;
rollback)
    version=$(cat "$work/previous" 2>/dev/null || true)
    if [ -z "$version" ]; then echo "No earlier version worked: nothing to put back"; exit 0; fi
    # Only a commit of our own history.
    if ! [[ $version =~ ^[0-9a-f]{7,40}$ ]] || ! git -C "$root" merge-base --is-ancestor "$version" HEAD; then
        echo "The earlier version is not in our history: not put back"
        exit 1
    fi
    echo "The new version failed. Putting back $version"
    old=$work/old
    git -C "$root" worktree remove --force "$old" 2>/dev/null || rm -rf "$old"
    git -C "$root" worktree prune
    git -C "$root" worktree add --quiet --detach "$old" "$version"
    "$old/pipelines/scripts/app.sh" ansible
    git -C "$root" worktree remove --force "$old"
    "$root/pipelines/scripts/app.sh" test
    echo "Version $version is back"
    ;;
address)
    init
    address
    echo
    ;;
destroy)
    if [ "${REQ_BACKUP:-}" = true ] || [ "${REQ_BACKUP:-}" = True ]; then
        echo "A backup was asked: use lifecycle.sh destroy. Nothing was deleted"
        exit 1
    fi
    init
    terraform_variables
    unlock
    tf destroy -input=false -no-color -auto-approve -lock-timeout=60s
    rm -rf "$work"
    ;;
*)
    echo "Usage: app.sh terraform|ansible|test|rollback|address|destroy"
    exit 2
    ;;
esac
