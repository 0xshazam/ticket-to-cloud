#!/usr/bin/env bash
# Checks the rights of AZDO_PAT.
set -u
: "${AZDO_ORG_URL:?set AZDO_ORG_URL}" "${AZDO_PROJECT:?set AZDO_PROJECT}" "${AZDO_PAT:?set AZDO_PAT}"
ORG="${AZDO_ORG_URL%/}"; PRJ="$ORG/$AZDO_PROJECT/_apis"; V="api-version=7.1"
fail=0

code() {  # code METHOD URL [CONTENT_TYPE BODY]
  local args=(-s -o /dev/null -w '%{http_code}' -X "$1" "$2")
  [ $# -ge 4 ] && args+=(-H "Content-Type: $3" --data "$4")
  printf 'user = ":%s"\n' "$AZDO_PAT" | curl -K - "${args[@]}"
}
expect() {  # expect LABEL WANT GOT
  local ok=no
  case "$2" in allow) [ "$3" = 200 ] && ok=yes ;; deny) [[ "$3" =~ ^(401|403|203)$ ]] && ok=yes ;; esac
  printf '%-4s %-38s HTTP %s (want %s)\n' "$([ $ok = yes ] && echo OK || echo FAIL)" "$1" "$3" "$2"
  [ $ok = yes ] || fail=1
}

expect "Work Items: read (WIQL query)" allow \
  "$(code POST "$PRJ/wit/wiql?$V" application/json '{"query":"SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = @project"}')"
expect "Work Items: write (dry run, no save)" allow \
  "$(code POST "$PRJ/wit/workitems/\$Task?validateOnly=true&$V" application/json-patch+json '[{"op":"add","path":"/fields/System.Title","value":"token check"}]')"
expect "Build: read (list pipelines)" allow "$(code GET "$PRJ/pipelines?$V")"
expect "Code: must be refused" deny "$(code GET "$PRJ/git/repositories?$V")"
expect "Agent Pools: must be refused" deny "$(code GET "$ORG/_apis/distributedtask/pools?$V")"
echo "Build: execute is checked by the first real run of app.yml."
echo "(HTTP 302 everywhere = token invalid, expired, or for another organisation.)"
[ $fail = 0 ] && echo "Token OK for the agent." || echo "Token NOT right: fix its scopes."
exit $fail
