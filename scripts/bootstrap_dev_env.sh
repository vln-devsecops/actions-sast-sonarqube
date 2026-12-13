#!/usr/bin/env bash
# Bootstrap a machine - a fresh VM, a self-hosted runner, a laptop - to run
# this repo's tests: check the system prerequisites, create a virtualenv,
# install requirements-dev.txt (pytest, pytest-cov, shellcheck) into it, and
# verify the tools actually run.
#
# Not to be confused with bootstrap_sonarqube.sh, which creates an admin
# token on a running SonarQube.
#
# Usage: bootstrap_dev_env.sh [options]
#   --check          Report what is installed and what is missing; change
#                    nothing. Exits 1 if a required tool is missing.
#   --system         Install missing system packages with apt-get (Debian/
#                    Ubuntu; uses sudo unless already root). Without it, a
#                    missing package is reported with the command to run.
#   --venv-dir DIR   Where to create the virtualenv (default: <repo>/.venv).
#   --no-install     Create the virtualenv but skip pip and verification
#                    (for offline use).
#   --run-tests      After bootstrapping, run the unit tests and shellcheck.
#   -h, --help       Show this help.
#
# The unit tests fake `docker`, `curl` and `dotnet` with scripts written into
# pytest's temp directory. If that directory is on a `noexec` mount (a
# hardened /tmp), the fixtures fail on purpose rather than silently run the
# real docker. This script detects that and says which TMPDIR to use instead;
# --run-tests sets it for you. $BOOTSTRAP_MOUNTS_FILE (default /proc/mounts)
# is where the mount options are read from.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV_DIR="${REPO_ROOT}/.venv"
CHECK_ONLY=0
INSTALL_SYSTEM=0
SKIP_PIP=0
RUN_TESTS=0
MIN_PYTHON="3.10"

usage() {
  sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'
}

while (( $# > 0 )); do
  case "$1" in
    --check) CHECK_ONLY=1 ;;
    --system) INSTALL_SYSTEM=1 ;;
    --venv-dir)
      if (( $# < 2 )); then
        echo "--venv-dir needs a directory" >&2
        exit 2
      fi
      VENV_DIR="$2"
      shift
      ;;
    --no-install) SKIP_PIP=1 ;;
    --run-tests) RUN_TESTS=1 ;;
    -h | --help)
      usage
      exit 0
      ;;
    *)
      echo "unknown option: $1 (see --help)" >&2
      exit 2
      ;;
  esac
  shift
done

# --- system prerequisites ---------------------------------------------------

MISSING_REQUIRED=()
APT_PACKAGES=()

report() { printf '  %-8s %s\n' "$1" "$2"; }

require_tool() {
  local tool="$1" apt_package="$2"
  if command -v "$tool" > /dev/null 2>&1; then
    report ok "$tool"
  else
    report MISSING "$tool"
    MISSING_REQUIRED+=("$tool")
    APT_PACKAGES+=("$apt_package")
  fi
}

check_python() {
  if ! command -v python3 > /dev/null 2>&1; then
    report MISSING "python3"
    MISSING_REQUIRED+=("python3")
    APT_PACKAGES+=("python3" "python3-venv")
    return
  fi
  if ! python3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"; then
    report MISSING "python3 >= ${MIN_PYTHON} (found $(python3 -V 2>&1))"
    MISSING_REQUIRED+=("python3 >= ${MIN_PYTHON}")
    return
  fi
  # Debian/Ubuntu ship venv/ensurepip in a separate package.
  if ! python3 -c "import venv, ensurepip" > /dev/null 2>&1; then
    report MISSING "python3 venv module (python3-venv)"
    MISSING_REQUIRED+=("python3-venv")
    APT_PACKAGES+=("python3-venv")
    return
  fi
  report ok "python3 ($(python3 -V 2>&1))"
}

check_system() {
  MISSING_REQUIRED=()
  APT_PACKAGES=()
  echo "System prerequisites:"
  check_python
  require_tool git git
  require_tool curl curl
  require_tool jq jq
  if command -v docker > /dev/null 2>&1; then
    report ok "docker"
  else
    report warning "docker (optional: only the end-to-end run in docs/test-procedure.md needs it)"
  fi
}

install_system_packages() {
  if ! command -v apt-get > /dev/null 2>&1; then
    echo "apt-get not found: install ${MISSING_REQUIRED[*]} with your package manager." >&2
    return 1
  fi
  local sudo_cmd=()
  if [[ "$(id -u)" -ne 0 ]]; then
    sudo_cmd=(sudo)
  fi
  echo "Installing: ${APT_PACKAGES[*]}"
  "${sudo_cmd[@]}" apt-get update -qq
  "${sudo_cmd[@]}" apt-get install -y -qq "${APT_PACKAGES[@]}"
}

# --- noexec temp directory --------------------------------------------------

EXEC_TMPDIR="${XDG_CACHE_HOME:-${HOME:-/tmp}/.cache}/actions-sast-sonarqube-tmp"

# True if the mount holding $TMPDIR (default /tmp) is noexec. The longest
# matching mount point wins, so /var/tmp can be exec-able under a noexec /var.
tmp_is_noexec() {
  local mounts_file="${BOOTSTRAP_MOUNTS_FILE:-/proc/mounts}"
  local dir="${TMPDIR:-/tmp}"
  local best_len=-1 best_opts="" mnt opts
  [[ -r "$mounts_file" ]] || return 1
  while read -r _ mnt _ opts _; do
    if [[ "$mnt" == "/" || "$dir" == "$mnt" || "$dir" == "$mnt"/* ]]; then
      if (( ${#mnt} > best_len )); then
        best_len=${#mnt}
        best_opts="$opts"
      fi
    fi
  done < "$mounts_file"
  [[ ",${best_opts}," == *,noexec,* ]]
}

report_tmpdir() {
  if tmp_is_noexec; then
    echo
    echo "Temp directory ${TMPDIR:-/tmp} is mounted noexec. The run_scan tests write fake"
    echo "binaries there and must execute them, so run the tests with an exec-able one:"
    echo "  export TMPDIR=${EXEC_TMPDIR}"
    return 0
  fi
  return 1
}

# --- main -------------------------------------------------------------------

check_system

if (( ${#MISSING_REQUIRED[@]} > 0 )); then
  if (( CHECK_ONLY )); then
    echo
    echo "Missing: ${MISSING_REQUIRED[*]}"
    echo "Run: scripts/bootstrap_dev_env.sh --system   (or: sudo apt-get install -y ${APT_PACKAGES[*]:-<package>})"
    report_tmpdir || true
    exit 1
  fi
  if (( INSTALL_SYSTEM )); then
    install_system_packages
    check_system
  fi
  if (( ${#MISSING_REQUIRED[@]} > 0 )); then
    echo
    echo "Missing: ${MISSING_REQUIRED[*]}"
    echo "Re-run with --system to install them with apt-get, or: sudo apt-get install -y ${APT_PACKAGES[*]:-<package>}" >&2
    exit 1
  fi
fi

if (( CHECK_ONLY )); then
  report_tmpdir || true
  echo
  echo "All required tools are present."
  exit 0
fi

echo
echo "Virtualenv: ${VENV_DIR}"
if [[ -x "${VENV_DIR}/bin/python" ]]; then
  echo "  exists, reusing"
else
  python3 -m venv "${VENV_DIR}"
  echo "  created"
fi

if (( SKIP_PIP )); then
  echo "  --no-install: skipping pip and verification"
else
  echo "Installing requirements-dev.txt..."
  "${VENV_DIR}/bin/python" -m pip install --quiet --upgrade pip
  "${VENV_DIR}/bin/python" -m pip install --quiet -r "${REPO_ROOT}/requirements-dev.txt"

  echo "Verifying:"
  "${VENV_DIR}/bin/python" -m pytest --version 2>&1 | sed 's/^/  /'
  "${VENV_DIR}/bin/shellcheck" --version | sed -n '1,2p' | sed 's/^/  /'
fi

NOEXEC=0
if report_tmpdir; then
  NOEXEC=1
fi

if (( RUN_TESTS )); then
  if (( SKIP_PIP )); then
    echo "--run-tests needs the dev requirements; drop --no-install." >&2
    exit 2
  fi
  if (( NOEXEC )); then
    mkdir -p "${EXEC_TMPDIR}"
    export TMPDIR="${EXEC_TMPDIR}"
  fi
  echo
  echo "Running the unit tests and shellcheck..."
  (cd "${REPO_ROOT}" && "${VENV_DIR}/bin/python" -m pytest tests/ -q \
    && "${VENV_DIR}/bin/shellcheck" scripts/*.sh)
  echo "OK"
else
  echo
  echo "Ready. To run the tests:"
  echo "  source ${VENV_DIR}/bin/activate"
  echo "  pytest tests/ -v && shellcheck scripts/*.sh"
fi
