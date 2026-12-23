#!/usr/bin/env bash
# Runs the agent and its monitoring in Minikube on this laptop.
set -euo pipefail
umask 077
export PATH=$HOME/.local/bin:$PATH

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
home=$HOME/.boxbox
cluster=boxbox
mkdir -p "$home"
export KUBECONFIG=$home/kubeconfig TF_DATA_DIR=$home/platform-terraform TF_IN_AUTOMATION=1 MINIKUBE_IN_STYLE=false

# Choices of this laptop, kept between two starts.
LAPTOP='' AGENT=off AGENT_VERSION='' MEMORY=2400
# shellcheck source=/dev/null
if [ -f "$home/platform.env" ]; then . "$home/platform.env"; fi
LAPTOP=${LAPTOP:-$(hostname)}
save() { printf 'LAPTOP=%q\nAGENT=%q\nAGENT_VERSION=%q\nMEMORY=%q\n' "$LAPTOP" "$AGENT" "$AGENT_VERSION" "$MEMORY" >"$home/platform.env"; }

die() { echo "$*" >&2; exit 1; }
k() { minikube -p $cluster kubectl -- "$@"; }
running() { [ "$(docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null)" = true ]; }
setting() { sed -n "s/^$2=//p" "$home/$1" 2>/dev/null | tail -1 | tr -d '\r'; }

# Says what is missing, never a value.
check() {
    local missing='' tool name
    for tool in docker minikube terraform curl python3; do
        command -v $tool >/dev/null || missing+=" $tool"
    done
    if [ "${1:-$AGENT}" = on ]; then
        for name in OPENAI_BASE_URL OPENAI_API_KEY OPENAI_MODEL AZDO_ORG_URL AZDO_PROJECT AZDO_PAT LOCK_URL; do
            [ -n "$(setting agent.env $name)" ] || missing+=" agent.env:$name"
        done
        # Two agents without the lock would answer the same ticket twice.
        ! running hsagent || die "An agent already runs in Docker here: stop it first (docker rm -f hsagent)"
    fi
    for name in TELEGRAM_BOT_TOKEN TELEGRAM_CHAT_ID; do
        [ -n "$(setting telegram.env $name)" ] || missing+=" telegram.env:$name"
    done
    [ -z "$missing" ] || die "Missing:$missing (settings are in $home)"
    docker info >/dev/null 2>&1 || die "Docker does not answer: start it first"
}

image() {
    docker build --quiet --provenance=false -f "$root/agent/Dockerfile" -t "hsagent:$1" "$root" >/dev/null
    docker save "hsagent:$1" | docker exec -i $cluster docker load >/dev/null
    echo "Image hsagent:$1 is in Minikube"
}

# Secrets go from ~/.boxbox to Kubernetes, never through Terraform or Git.
secrets() {
    local space
    if [ ! -s "$home/grafana.env" ]; then
        echo "GRAFANA_PASSWORD=$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')" >"$home/grafana.env"
    fi
    for space in agent monitoring; do
        k create namespace $space --dry-run=client -o yaml | k apply --server-side -f - >/dev/null
    done
    put() { k -n "$1" create secret generic "$2" "${@:3}" --dry-run=client -o yaml | k apply --server-side --force-conflicts -f - >/dev/null; }
    touch "$home/agent.env"
    { grep -E '^[A-Z_]+=.' "$home/agent.env" || true; } | tr -d '\r' | put agent agent --from-env-file=/dev/stdin
    setting telegram.env TELEGRAM_BOT_TOKEN | tr -d '\n' | put monitoring telegram --from-file=token=/dev/stdin
    setting grafana.env GRAFANA_PASSWORD | tr -d '\n' | put monitoring grafana --from-literal=user=admin --from-file=password=/dev/stdin
}

apply() {
    terraform -chdir="$root/terraform/platform" init -input=false -no-color -reconfigure \
        -backend-config="path=$home/platform.tfstate" >/dev/null
    TF_VAR_kubeconfig=$KUBECONFIG TF_VAR_laptop=$LAPTOP TF_VAR_agent_version=$AGENT_VERSION \
        TF_VAR_agent_enabled=$([ "$AGENT" = on ] && echo true || echo false) \
        TF_VAR_settings_hash=$(sha256sum "$home/agent.env" | cut -c1-16) \
        TF_VAR_telegram_chat_id=$(setting telegram.env TELEGRAM_CHAT_ID) \
        TF_VAR_runbook_url=$(setting agent.env RUNBOOK_URL) \
        terraform -chdir="$root/terraform/platform" apply -input=false -no-color -auto-approve -compact-warnings
}

case ${1:-} in
check)
    check
    echo "Ready: tools, settings and Docker are here"
    ;;
up)
    check
    minikube start -p $cluster --driver=docker --cpus=2 --memory="${MEMORY}mb" --kubernetes-version=v1.34.0
    AGENT_VERSION=${VERSION:-$(git -C "$root" describe --tags --always)}
    image "$AGENT_VERSION"
    secrets
    apply
    save
    echo "The platform runs on $LAPTOP. Agent: $AGENT"
    ;;
agent)
    [[ ${2:-} =~ ^(on|off)$ ]] || die "Usage: platform.sh agent on|off"
    check "$2"
    AGENT=$2
    secrets
    apply
    save
    echo "Agent of $LAPTOP: $AGENT"
    ;;
update)
    # Started by agent.sh on a version tag.
    AGENT_VERSION=${2:?version}
    check
    image "$AGENT_VERSION"
    secrets
    apply
    save
    echo "Version $AGENT_VERSION is installed. Agent: $AGENT"
    ;;
status)
    k get pods -A --field-selector=metadata.namespace!=kube-system
    docker stats --no-stream --format 'Memory of Minikube: {{.MemUsage}}' $cluster
    if [ "$AGENT" = on ]; then k -n agent exec deploy/agent -- python -m hsagent lock; fi
    ;;
open)
    k -n monitoring port-forward svc/grafana 3000:80 >/dev/null &
    k -n monitoring port-forward svc/stack-prometheus 9090 >/dev/null &
    k -n monitoring port-forward svc/stack-alertmanager 9093 >/dev/null &
    trap 'kill $(jobs -p) 2>/dev/null' EXIT
    echo "Grafana http://localhost:3000 (read only. To edit: admin, password in $home/grafana.env)"
    echo "Prometheus http://localhost:9090   Alertmanager http://localhost:9093   Ctrl+C to close"
    wait
    ;;
down)
    minikube stop -p $cluster
    ;;
delete)
    minikube delete -p $cluster
    rm -rf "$home"/platform.tfstate* "$TF_DATA_DIR" "$KUBECONFIG"
    ;;
*)
    echo "Usage: platform.sh check | up | agent on|off | update VERSION | status | open | down | delete"
    exit 2
    ;;
esac
