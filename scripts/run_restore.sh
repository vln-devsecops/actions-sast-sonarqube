#!/usr/bin/env bash
# Run the caller's restore-command (scanner-mode: dotnet only) in its own
# action step, BEFORE the scan step, so the private-feed credential
# (NUGET_AUTH_TOKEN, from the nuget-auth-token input) is not in the
# environment of build-command, `begin`, `end` or the scan step's own
# processes. See action.yml's restore-command input and #82.
#
# What this does and does not protect:
#   - Code that only runs at BUILD time no longer gets the credential:
#     NuGet package build tasks and .props/.targets (NuGet leaves package
#     imports out of the restore evaluation), analyzers, source
#     generators, the compiler, test or packaging steps build-command runs,
#     and anything that reads a parent process's environment during the
#     build (/proc/<pid>/environ) - the scan step never had the token.
#   - Code that runs during RESTORE still gets it: restore evaluates the
#     repository's own MSBuild files (Directory.Build.props/targets, custom
#     targets hooked into restore) and resolves MSBuild project SDKs. On a
#     pull request that is the pull request's code. restore-command
#     narrows the exposure; it is not a sandbox.
#
# After the command, this script:
#   1. shuts down dotnet build servers (MSBuild, Razor, VBCSCompiler),
#      without the token - the command itself runs with
#      MSBUILDDISABLENODEREUSE=1 so MSBuild worker nodes exit with it;
#   2. checks that nothing the command started is still running: every
#      process it started inherits a random marker variable, and any
#      process still holding that marker after RESTORE_LINGER_WAIT_SECONDS
#      would carry the credential into the build. Those are killed and
#      the step fails (restore-left-processes). The marker, not the token
#      value, is what is matched, so another job on the same self-hosted
#      host that holds the same secret is never matched or killed. (A
#      process that scrubs its own environment is not detected - this
#      catches leftovers, it does not defend against hostile restore code.)
#
# Required env: PROJECT_BASE_DIR, RESTORE_COMMAND (run with `bash -c` from
#               PROJECT_BASE_DIR, never interpolated into this script)
# Optional env: NUGET_AUTH_TOKEN (passed to the command by inheritance),
#               GITHUB_WORKSPACE, CHECKOUT_ROOT (PROJECT_BASE_DIR is
#               confined exactly as run_scan.sh does it - scan_common.sh),
#               RESTORE_LINGER_WAIT_SECONDS (default 10)
set -euo pipefail

SCRIPTS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FAIL_SUMMARY_LABEL="Restore (restore-command)"
# shellcheck source=scan_common.sh
source "${SCRIPTS_DIR}/scan_common.sh"

: "${PROJECT_BASE_DIR:?PROJECT_BASE_DIR is required}"
RESTORE_COMMAND="${RESTORE_COMMAND:-}"
RESTORE_LINGER_WAIT_SECONDS="${RESTORE_LINGER_WAIT_SECONDS:-10}"

if [[ -z "$RESTORE_COMMAND" ]]; then
  fail restore-command-required "run_restore.sh needs a restore-command (RESTORE_COMMAND is empty)."
fi
# Not an action input (specs shorten it); anything but a whole number of
# seconds falls back to the default.
if [[ ! "$RESTORE_LINGER_WAIT_SECONDS" =~ ^[0-9]+$ ]]; then
  RESTORE_LINGER_WAIT_SECONDS=10
fi

confine_project_base_dir

MARKER_NAME="SAST_RESTORE_MARKER"
MARKER_VALUE="$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')"

echo "Running restore-command in ${ABS_PROJECT_BASE_DIR}..."
restore_status=0
(cd "$ABS_PROJECT_BASE_DIR" && env "${MARKER_NAME}=${MARKER_VALUE}" MSBUILDDISABLENODEREUSE=1 bash -c "$RESTORE_COMMAND") || restore_status=$?

# Whether or not the restore worked: a failed restore can leave servers
# and nodes behind just as well as a good one.
if command -v dotnet > /dev/null 2>&1; then
  if ! env -u NUGET_AUTH_TOKEN dotnet build-server shutdown; then
    # Not fatal on its own: the marker check below verifies directly that
    # nothing the restore started is still running.
    echo "::warning::dotnet build-server shutdown reported an error; checking for leftover processes anyway."
  fi
fi

# _marked_pids: PIDs of processes whose environment holds this run's
# marker. /proc/<pid>/environ entries are NUL-separated; -z -x -F matches
# one whole entry exactly. Unreadable entries (other users' processes) and
# processes that exit mid-scan are skipped silently (-s). This script, its
# parent and grep itself never have the marker - it only went to the
# command's own environment.
_marked_pids() {
  local file
  { grep -l -s -z -x -F "${MARKER_NAME}=${MARKER_VALUE}" /proc/[0-9]*/environ || true; } |
    while IFS= read -r file; do
      file="${file#/proc/}"
      echo "${file%/environ}"
    done
}

deadline=$(( SECONDS + RESTORE_LINGER_WAIT_SECONDS ))
leftover="$(_marked_pids)"
while [[ -n "$leftover" ]] && (( SECONDS < deadline )); do
  sleep 0.2
  leftover="$(_marked_pids)"
done

if [[ -n "$leftover" ]]; then
  described=()
  for pid in $leftover; do
    # comm (the program name) only, never the command line: a command
    # line can carry the credential itself.
    described+=("${pid} ($(cat "/proc/${pid}/comm" 2>/dev/null || echo exited))")
    kill -KILL "$pid" 2>/dev/null || true
  done
  fail restore-left-processes "restore-command left processes running with the NuGet credential in their environment (killed now): ${described[*]}. They would have carried the credential into the build. Make restore-command wait for everything it starts (no '&', no daemons)."
fi

if (( restore_status != 0 )); then
  fail restore-command-failed "restore-command exited with status ${restore_status}."
fi
echo "restore-command finished; nothing it started is still running."
