# shellcheck shell=bash
# Shared by run_scan.sh and run_restore.sh (both sourced, never run on
# their own): the failure-reason reporting and the PROJECT_BASE_DIR
# confinement, so the restore step (which runs before the scan, with the
# NuGet credential) refuses exactly the directories the scan would.
#
# FAIL_SUMMARY_LABEL: what the job-summary heading calls the failed step
# (default "SonarQube scan").

# fail <reason-code> <message>: print the message, record the reason code
# as the `failure-reason` step output (and in the job summary), exit 1.
# The code is a fixed token chosen by this script, never caller text, so
# callers - ci.yml's bad cases in particular - can assert *why* the scan
# failed, not just that it did.
fail() {
  local reason="$1" message="$2"
  echo "$message" >&2
  if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
    echo "failure-reason=${reason}" >> "$GITHUB_OUTPUT"
  fi
  if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
    echo "### ${FAIL_SUMMARY_LABEL:-SonarQube scan} failed: \`${reason}\`" >> "$GITHUB_STEP_SUMMARY"
  fi
  exit 1
}

# _dir_is_under <dir> <root>: both already physically resolved (pwd -P) -
# true when <dir> equals <root> or is a descendant of it. A root of "/"
# is a special case: "$root/*" would otherwise expand to the glob "//*",
# which (being two leading slashes, not one) matches no normal absolute
# path - so every directory would be wrongly reported as outside a "/"
# root, when everything is in fact under it.
_dir_is_under() {
  local dir="$1" root="$2"
  [[ "$root" == "/" || "$dir" == "$root" || "$dir" == "$root"/* ]]
}

# confine_project_base_dir: fail unless PROJECT_BASE_DIR is an existing
# directory inside GITHUB_WORKSPACE (when set) and CHECKOUT_ROOT (when
# set), both resolved physically. Sets ABS_PROJECT_BASE_DIR (and
# ABS_WORKSPACE / ABS_CHECKOUT_ROOT when those are checked).
confine_project_base_dir() {
  if [[ ! -d "$PROJECT_BASE_DIR" ]]; then
    fail project-base-dir-missing "PROJECT_BASE_DIR '${PROJECT_BASE_DIR}' does not exist or is not a directory."
  fi
  # Resolve to the physical path (pwd -P), so what gets bind-mounted below is
  # exactly the directory that was checked, not a symbolic link to it.
  ABS_PROJECT_BASE_DIR="$(cd "$PROJECT_BASE_DIR" && pwd -P)"

  # Confine PROJECT_BASE_DIR, resolved physically the same way (pwd -P), so
  # a checked-out symlink that resolves somewhere this job doesn't mean to
  # scan is refused rather than silently mounted and scanned. Two checks,
  # both applied when their input is set - CHECKOUT_ROOT narrows the
  # boundary, it does not replace GITHUB_WORKSPACE's:
  #
  #   GITHUB_WORKSPACE (today's behaviour, unchanged for every caller):
  #   PROJECT_BASE_DIR must resolve inside the whole job workspace. Outside
  #   Actions (e.g. a manual local run), with GITHUB_WORKSPACE unset, there
  #   is no workspace to confine to, so this check is skipped.
  #
  #   CHECKOUT_ROOT (optional, unset for a direct action user by default):
  #   an additional, narrower boundary - set by a caller whose own checkout
  #   isn't the only thing under GITHUB_WORKSPACE (the reusable workflows
  #   check the caller's own code out into ./src, with this action's own
  #   source and the fallback baseline checkout as further siblings - see
  #   .github/workflows/sonar-pr.yml and sonar-baseline.yml). A symbolic
  #   link inside the caller's checkout that resolves to another directory
  #   in the same workspace (this action's source or the baseline checkout)
  #   would pass a workspace-wide check; CHECKOUT_ROOT, set to the caller's
  #   own checkout root (./src for the PR head and baseline scans,
  #   ./.baseline-checkout for the fallback baseline scan), catches that.
  #   Since it only narrows the boundary, a CHECKOUT_ROOT that itself
  #   resolves outside GITHUB_WORKSPACE (e.g. via a symlink, or a relative
  #   path like "..") still leaves the workspace check in force.
  #
  # Either way this runs before the cli/dotnet split, so both scanner modes
  # (and dotnet mode's build-command, which runs from this directory) are
  # confined the same way.
  if [[ -n "${GITHUB_WORKSPACE:-}" ]]; then
    if ! ABS_WORKSPACE="$(cd "$GITHUB_WORKSPACE" && pwd -P)"; then
      fail workspace-inaccessible "GITHUB_WORKSPACE '${GITHUB_WORKSPACE}' is not an accessible directory."
    fi
    if ! _dir_is_under "$ABS_PROJECT_BASE_DIR" "$ABS_WORKSPACE"; then
      fail project-base-dir-outside-workspace "PROJECT_BASE_DIR '${PROJECT_BASE_DIR}' resolves to '${ABS_PROJECT_BASE_DIR}', outside GITHUB_WORKSPACE '${ABS_WORKSPACE}'."
    fi
  fi
  if [[ -n "${CHECKOUT_ROOT:-}" ]]; then
    if ! ABS_CHECKOUT_ROOT="$(cd "$CHECKOUT_ROOT" && pwd -P)"; then
      fail checkout-root-inaccessible "CHECKOUT_ROOT '${CHECKOUT_ROOT}' is not an accessible directory."
    fi
    if ! _dir_is_under "$ABS_PROJECT_BASE_DIR" "$ABS_CHECKOUT_ROOT"; then
      fail project-base-dir-outside-checkout "PROJECT_BASE_DIR '${PROJECT_BASE_DIR}' resolves to '${ABS_PROJECT_BASE_DIR}', outside CHECKOUT_ROOT '${ABS_CHECKOUT_ROOT}'."
    fi
  fi
}
