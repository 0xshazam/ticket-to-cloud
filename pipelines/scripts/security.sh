#!/usr/bin/env bash
# Security checks of our code.
set -euo pipefail

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
out=${AGENT_TEMPDIRECTORY:-/tmp}/security
checks="secrets terraform ansible scripts dependencies image"

GITLEAKS=zricethezav/gitleaks:v8.30.0@sha256:691af3c7c5a48b16f187ce3446d5f194838f91238f27270ed36eef6359a574d9
TERRAFORM=hashicorp/terraform:1.15.1@sha256:c89ed543266c8756e04791fd68eaa45063c91f802a793c0df6cb522ee435ba2d
CHECKOV=bridgecrew/checkov:3.4.10@sha256:89a4c477508225cdc3ed8a23d15c7e0d9d3029bc8ae192b7f113a6ff5f210c94
TRIVY=aquasec/trivy:0.76.2@sha256:8f6bb947dbc528902e11f2f5be52f7b519f6a39d5d148f41166f2040499768fb

tool() { docker run --rm -v "$root:/code:ro" -w /code "$@"; }
# Only serious flaws that have a fix.
trivy() { docker run --rm "$@" --severity HIGH,CRITICAL --ignore-unfixed --exit-code 1 --no-progress; }

# Reads the whole Git history.
check_secrets() { tool "$GITLEAKS" git --redact --no-banner --verbose .; }

check_terraform() {
    docker run --rm -v "$root/terraform:/source:ro" -v "$root/kubernetes:/kubernetes:ro" --entrypoint sh "$TERRAFORM" -euc '
        terraform fmt -check -diff -recursive /source
        cp -r /source /work
        for part in app foundation platform; do
            terraform -chdir=/work/$part init -backend=false -input=false -no-color >/dev/null
            terraform -chdir=/work/$part validate -no-color
        done'
    tool "$CHECKOV" -d terraform --framework terraform --compact --quiet
}

check_ansible() {
    python3 -m venv "$out/lint"
    "$out/lint/bin/pip" install --quiet ansible-core==2.21.7 ansible-lint==26.11.1
    export PATH=$out/lint/bin:$PATH
    ansible-galaxy collection install -r "$root/ansible/requirements.yml" >/dev/null
    cd "$root/ansible"
    ansible-lint --offline --nocolor
}

check_scripts() { shellcheck "$root"/pipelines/scripts/*.sh; }

check_dependencies() {
    local libraries status=0
    for libraries in .venv .venv-agent; do
        echo "--- $libraries"
        trivy -v "$root/$libraries:/scan:ro" -v "$out/trivy:/root/.cache/trivy" "$TRIVY" rootfs --scanners vuln /scan || status=1
    done
    return $status
}

check_image() {
    docker build --quiet -f "$root/agent/Dockerfile" -t agent-check "$root"
    docker save agent-check -o "$out/image.tar"
    trivy -v "$out/image.tar:/image.tar:ro" -v "$out/trivy-image:/root/.cache/trivy" "$TRIVY" image \
        --scanners vuln,secret --input /image.tar
}

case ${1:-} in
start)
    rm -rf "$out"
    mkdir -p "$out"
    for name in $checks; do
        # shellcheck disable=SC2016 # "$0" "$1" "$2" belong to the inner script
        setsid nohup bash -c 'if "$0" run "$1" >"$2/$1.log" 2>&1; then echo 0; else echo 1; fi >"$2/$1.tmp"; mv "$2/$1.tmp" "$2/$1.code"' \
            "$0" "$name" "$out" >/dev/null 2>&1 </dev/null &
    done
    echo "Started: $checks"
    ;;
run)
    [[ " $checks " == *" $2 "* ]] || exit 2
    "check_$2"
    ;;
result)
    [[ " $checks " == *" ${2:-} "* ]] || { echo "Unknown check"; exit 2; }
    for _ in $(seq 300); do
        if [ -f "$out/$2.code" ]; then
            cat "$out/$2.log"
            exit "$(cat "$out/$2.code")"
        fi
        sleep 1
    done
    cat "$out/$2.log" 2>/dev/null || true
    echo "No answer after 5 minutes: counted as a failure"
    exit 1
    ;;
*)
    echo "Usage: security.sh start | result secrets|terraform|ansible|scripts|dependencies|image"
    exit 2
    ;;
esac
