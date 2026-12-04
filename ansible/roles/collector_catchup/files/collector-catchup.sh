#!/usr/bin/env bash
# Converge the OTel collector of an intermittently powered host once it boots.
#
# The otel_collector role COPIES the merged configuration onto a host at apply
# time; nothing on the host pulls it. A host that was off when a change merged
# therefore boots onto the old configuration. This runs on the control-node role
# host from a timer: for each `<host>=<user>` argument that answers ssh, it runs
# the committed `--tags otel_collector` apply, once per
# (boot id, collector commit, role commit). An unreachable host is skipped.
#
# `apply.disabled` in the state directory is the kill switch.
#
# Exit: 0 every host current or unreachable; 1 a resolve or an apply failed.
set -euo pipefail

STATE_DIR="${COLLECTOR_CATCHUP_STATE_DIR:-/var/lib/collector-catchup}"
CHECKOUT="${STATE_DIR}/checkout"
REPO_URL="${COLLECTOR_CATCHUP_REPO_URL:-https://github.com/livespec-ai/livespec-dev-tooling.git}"
BRANCH="${COLLECTOR_CATCHUP_BRANCH:-master}"
COLLECTOR_URL="${COLLECTOR_CATCHUP_COLLECTOR_URL:-https://github.com/thewoolleyman/otel-collector.git}"
SSH_CMD="${COLLECTOR_CATCHUP_SSH_CMD:-ssh -o BatchMode=yes -o ConnectTimeout=10}"
# The wrapper projects the ingest key the role may append. It is entered only for
# an apply, so a tick with nothing to do reads no credential.
APPLY_CMD="${COLLECTOR_CATCHUP_APPLY_CMD:-/usr/local/bin/with-livespec-env.sh -- just ansible-apply ansible/ci-pool.yml}"

say() { printf 'collector-catchup: %s\n' "$*"; }

if [ -e "${STATE_DIR}/apply.disabled" ]; then say "apply.disabled present; doing nothing"; exit 0; fi

# Reachability first: with every host off, a tick makes no network read beyond ssh.
reachable=()
for target in "$@"; do
  host="${target%%=*}"
  user="${target#*=}"
  if boot="$(${SSH_CMD} "${user}@${host}" cat /proc/sys/kernel/random/boot_id </dev/null 2>/dev/null)"; then
    reachable+=("${host} ${boot}")
  else
    say "${host} unreachable; skipped"
  fi
done
[ "${#reachable[@]}" -gt 0 ] || exit 0

mkdir -p "${STATE_DIR}/hosts"
if [ ! -d "${CHECKOUT}/.git" ]; then git clone --quiet "${REPO_URL}" "${CHECKOUT}"; fi
git -C "${CHECKOUT}" fetch --quiet origin "${BRANCH}"
git -C "${CHECKOUT}" checkout --quiet --detach FETCH_HEAD
role_commit="$(git -C "${CHECKOUT}" log -1 --format=%H -- ansible/roles/otel_collector ansible/ci-pool.yml ansible/inventory)"
collector_commit="$(git ls-remote -- "${COLLECTOR_URL}" refs/heads/main | cut -f1)"
[ -n "${collector_commit}" ] || { say "FAILED: the collector repository's main did not resolve"; exit 1; }

status=0
for entry in "${reachable[@]}"; do
  read -r host boot <<<"${entry}"
  key="${boot} ${collector_commit} ${role_commit}"
  marker="${STATE_DIR}/hosts/${host}"
  if [ "$(cat "${marker}" 2>/dev/null || true)" = "${key}" ]; then say "${host} current"; continue; fi
  say "${host}: applying collector ${collector_commit} (role ${role_commit})"
  rc=0
  output="$( cd "${CHECKOUT}" && ${APPLY_CMD} --tags otel_collector --limit "${host}" 2>&1 )" || rc=$?
  printf '%s\n' "${output}"
  # A play that selected nothing also exits 0, so the recap has to name the host.
  if [ "${rc}" -eq 0 ] && grep -q -E "^${host}[[:space:]]*:[[:space:]]+ok=[1-9][0-9]*[[:space:]].*unreachable=0[[:space:]]+failed=0[[:space:]]" <<<"${output}"; then
    printf '%s\n' "${key}" >"${marker}"
    say "${host}: converged"
  else
    say "FAILED: ${host}: apply exit ${rc}; retried at the next tick"
    status=1
  fi
done
exit "${status}"
