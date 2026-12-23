#!/usr/bin/env bash
# Updates the AI agent of this laptop to VERSION.
set -euo pipefail

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
name=${AGENT_CONTAINER:-hsagent}
settings=${AGENT_SETTINGS:-$HOME/.boxbox/agent.env}
previous=$name-previous
version=${VERSION:-}

[[ $version =~ ^v[0-9]+(\.[0-9]+)*(-[a-z0-9]+)?$ ]] || { echo "VERSION is missing or not valid"; exit 1; }
if ! git -C "$root" merge-base --is-ancestor HEAD origin/main; then
    echo "$version is not in main: only checked code is deployed"
    exit 1
fi
if ! docker info >/dev/null 2>&1; then
    echo "##vso[task.logissue type=warning]Docker does not answer on this laptop: no agent was updated here"
    exit 0
fi

docker build --quiet -f "$root/agent/Dockerfile" -t "$name:$version" "$root"

running() { [ "$(docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null)" = true ]; }
if running boxbox; then # this laptop uses Minikube
    "${PLATFORM:-$root/pipelines/scripts/platform.sh}" update "$version"
    if ! running "$name"; then exit 0; fi
fi
if ! running "$name"; then
    echo "The image $name:$version is ready. No agent runs on this laptop, so none was started."
    exit 0
fi
[ -f "$settings" ] || { echo "$settings is missing: the running agent was not touched"; exit 1; }

# The previous agent comes back after a failure.
come_back() {
    trap - EXIT
    echo "The new version does not work: the previous one comes back"
    docker logs --tail 20 "$name" 2>&1 || true
    docker rm -f "$name" >/dev/null 2>&1 || true
    docker rename "$previous" "$name"
    docker start "$name"
    exit 1
}

docker rm "$previous" >/dev/null 2>&1 || true
docker rename "$name" "$previous"
trap come_back EXIT
docker stop -t 30 "$previous" >/dev/null # the agent finds its tickets again after a restart
docker run -d --name "$name" --restart unless-stopped --env-file "$settings" \
    -e AGENT_VERSION="$version" -p 127.0.0.1:9108:9108 -v hsagent-logs:/var/log/hsagent "$name:$version"

for _ in $(seq "${HEALTH_TRIES:-60}"); do
    health=$(docker inspect -f '{{.State.Health.Status}}' "$name")
    if [ "$health" != starting ]; then break; fi
    sleep 2
done
[ "$health" = healthy ]

trap - EXIT
docker rm "$previous" >/dev/null
echo "The agent now runs $version"
