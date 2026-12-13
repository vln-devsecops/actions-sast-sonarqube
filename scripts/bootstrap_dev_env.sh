#!/usr/bin/env bash
# Bootstrap a machine - a fresh VM, a self-hosted runner, a laptop - to run
# this repo's tests: check the system prerequisites, create a virtualenv,
# install requirements-dev.txt (pytest, pytest-cov, shellcheck) into it, and
# verify the tools actually run.
#
# Not to be confused with bootstrap_sonarqube.sh, which creates an admin
# token on a running SonarQube.
#
# Usage: bootstrap_dev_env.sh [options]        (run it)
#        source scripts/bootstrap_dev_env.sh [options]   (source it)
#   --check          Report what is installed and what is missing; change
#                    nothing. Returns 1 if a required tool is missing.
#   --system         Install missing system packages with apt-get (Debian/
#                    Ubuntu; uses sudo unless already root). Without it, a
#                    missing package is reported with the command to run.
#   --venv-dir DIR   Where to create the virtualenv (default: <repo>/.venv).
#   --no-install     Create the virtualenv but skip pip and verification
#                    (for offline use).
#   --run-tests      After bootstrapping, run the unit tests and shellcheck.
#   -h, --help       Show this help.
#
# Sourcing vs running. The unit tests fake `docker`, `curl` and `dotnet` with
# scripts written into pytest's temp directory. If that directory is on a
# `noexec` mount (a hardened /tmp), the fixtures fail on purpose rather than
# silently run the real docker. A script that is merely run can't change its
# parent shell's environment, so it can only print the TMPDIR to use (and
# --run-tests sets it for the tests it runs). Sourced, it exports TMPDIR in
# your shell, pointing at an exec-able directory under ~/.cache, so a plain
# `pytest tests/` works afterwards. It does not remount /tmp: a noexec /tmp
# is usually deliberate hardening, and this needs only a different TMPDIR.
# Sourced, it also never exits your shell, changes your shell options, or
# leaves its helper functions behind. $BOOTSTRAP_MOUNTS_FILE (default
# /proc/mounts) is where mount options are read from.
# --- end of usage ---

bde_usage() {
  sed -n '2,/^# --- end of usage ---$/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'
}

bde_report() { printf '  %-8s %s\n' "$1" "$2"; }

# Helpers below read and update variables that bde_main declares `local`:
# bash's dynamic scoping makes them visible to everything bde_main calls.

bde_require_tool() {
  local tool="$1" apt_package="$2"
  if command -v "$tool" > /dev/null 2>&1; then
    bde_report ok "$tool"
  else
    bde_report MISSING "$tool"
    missing_required+=("$tool")
    apt_packages+=("$apt_package")
  fi
}

bde_check_python() {
  if ! command -v python3 > /dev/null 2>&1; then
    bde_report MISSING "python3"
    missing_required+=("python3")
    apt_packages+=("python3" "python3-venv")
    return 0
  fi
  if ! python3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"; then
    bde_report MISSING "python3 >= 3.10 (found $(python3 -V 2>&1))"
    missing_required+=("python3 >= 3.10")
    return 0
  fi
  # Debian/Ubuntu ship venv/ensurepip in a separate package.
  if ! python3 -c "import venv, ensurepip" > /dev/null 2>&1; then
    bde_report MISSING "python3 venv module (python3-venv)"
    missing_required+=("python3-venv")
    apt_packages+=("python3-venv")
    return 0
  fi
  bde_report ok "python3 ($(python3 -V 2>&1))"
}

bde_check_system() {
  missing_required=()
  apt_packages=()
  echo "System prerequisites:"
  bde_check_python
  bde_require_tool git git
  bde_require_tool curl curl
  bde_require_tool jq jq
  if command -v docker > /dev/null 2>&1; then
    bde_report ok "docker"
  else
    bde_report warning "docker (optional: only the end-to-end run in docs/test-procedure.md needs it)"
  fi
}

bde_install_system_packages() {
  if ! command -v apt-get > /dev/null 2>&1; then
    echo "apt-get not found: install ${missing_required[*]} with your package manager." >&2
    return 1
  fi
  local sudo_cmd=()
  if [[ "$(id -u)" -ne 0 ]]; then
    sudo_cmd=(sudo)
  fi
  echo "Installing: ${apt_packages[*]}"
  "${sudo_cmd[@]}" apt-get update -qq || return 1
  "${sudo_cmd[@]}" apt-get install -y -qq "${apt_packages[@]}" || return 1
}

# True if the mount holding the given directory is noexec. The longest
# matching mount point wins, so /var/tmp can be exec-able under a noexec /var.
bde_dir_is_noexec() {
  local dir="$1"
  local mounts_file="${BOOTSTRAP_MOUNTS_FILE:-/proc/mounts}"
  local best_len=-1 best_opts="" mnt opts
  [[ -r "$mounts_file" ]] || return 1
  while read -r _ mnt _ opts _; do
    if [[ "$mnt" == "/" || "$dir" == "$mnt" || "$dir" == "$mnt"/* ]]; then
      if ((${#mnt} > best_len)); then
        best_len=${#mnt}
        best_opts="$opts"
      fi
    fi
  done < "$mounts_file"
  [[ ",${best_opts}," == *,noexec,* ]]
}

# Handle a noexec TMPDIR. Sourced (and not --check), point TMPDIR at an
# exec-able directory in the caller's shell; otherwise just say what to do.
# Returns 0 if TMPDIR was noexec (whether or not it was fixed), 1 if fine.
bde_handle_tmpdir() {
  bde_dir_is_noexec "${TMPDIR:-/tmp}" || return 1
  echo
  if ((sourced && !check_only)); then
    if bde_dir_is_noexec "$exec_tmpdir"; then
      echo "Temp directory ${TMPDIR:-/tmp} is mounted noexec, and so is ${exec_tmpdir}." >&2
      echo "Point TMPDIR at a directory on an exec-able mount." >&2
      return 0
    fi
    mkdir -p "$exec_tmpdir" && chmod 700 "$exec_tmpdir" || return 0
    export TMPDIR="$exec_tmpdir"
    echo "Temp directory was mounted noexec; TMPDIR is now ${exec_tmpdir} in this shell"
    echo "(the run_scan tests need to execute the fake binaries they write there)."
  else
    echo "Temp directory ${TMPDIR:-/tmp} is mounted noexec. The run_scan tests write fake"
    echo "binaries there and must execute them, so run the tests with an exec-able one:"
    echo "  export TMPDIR=${exec_tmpdir}"
    echo "(or source this script instead of running it, and it will set it for you)"
  fi
  return 0
}

bde_main() {
  local sourced="$1"
  shift
  local repo_root venv_dir exec_tmpdir
  local self_dir="${BASH_SOURCE[0]%/*}"
  [[ "${BASH_SOURCE[0]}" == */* ]] || self_dir="."
  repo_root="$(cd "${self_dir}/.." && pwd)" || return 1
  venv_dir="${repo_root}/.venv"
  exec_tmpdir="${XDG_CACHE_HOME:-${HOME:-/tmp}/.cache}/actions-sast-sonarqube-tmp"
  local check_only=0 install_system=0 skip_pip=0 run_tests=0
  local -a missing_required=() apt_packages=()

  while (($# > 0)); do
    case "$1" in
      --check) check_only=1 ;;
      --system) install_system=1 ;;
      --venv-dir)
        if (($# < 2)); then
          echo "--venv-dir needs a directory" >&2
          return 2
        fi
        venv_dir="$2"
        shift
        ;;
      --no-install) skip_pip=1 ;;
      --run-tests) run_tests=1 ;;
      -h | --help)
        bde_usage
        return 0
        ;;
      *)
        echo "unknown option: $1 (see --help)" >&2
        return 2
        ;;
    esac
    shift
  done

  bde_check_system

  if ((${#missing_required[@]} > 0)); then
    if ((check_only)); then
      echo
      echo "Missing: ${missing_required[*]}"
      echo "Run: scripts/bootstrap_dev_env.sh --system   (or: sudo apt-get install -y ${apt_packages[*]:-<package>})"
      bde_handle_tmpdir || true
      return 1
    fi
    if ((install_system)); then
      bde_install_system_packages || return 1
      bde_check_system
    fi
    if ((${#missing_required[@]} > 0)); then
      echo
      echo "Missing: ${missing_required[*]}"
      echo "Re-run with --system to install them with apt-get, or: sudo apt-get install -y ${apt_packages[*]:-<package>}" >&2
      return 1
    fi
  fi

  if ((check_only)); then
    bde_handle_tmpdir || true
    echo
    echo "All required tools are present."
    return 0
  fi

  echo
  echo "Virtualenv: ${venv_dir}"
  if [[ -x "${venv_dir}/bin/python" ]]; then
    echo "  exists, reusing"
  else
    python3 -m venv "${venv_dir}" || return 1
    echo "  created"
  fi

  if ((skip_pip)); then
    echo "  --no-install: skipping pip and verification"
  else
    echo "Installing requirements-dev.txt..."
    "${venv_dir}/bin/python" -m pip install --quiet --upgrade pip || return 1
    "${venv_dir}/bin/python" -m pip install --quiet -r "${repo_root}/requirements-dev.txt" || return 1

    echo "Verifying:"
    "${venv_dir}/bin/python" -m pytest --version 2>&1 | sed 's/^/  /'
    "${venv_dir}/bin/shellcheck" --version | sed -n '1,2p' | sed 's/^/  /'
  fi

  local tmp_was_noexec=0
  if bde_handle_tmpdir; then
    tmp_was_noexec=1
  fi

  if ((run_tests)); then
    if ((skip_pip)); then
      echo "--run-tests needs the dev requirements; drop --no-install." >&2
      return 2
    fi
    # A subshell, so the TMPDIR it may need doesn't leak into the caller's.
    echo
    echo "Running the unit tests and shellcheck..."
    (
      if ((tmp_was_noexec)); then
        mkdir -p "${exec_tmpdir}" && export TMPDIR="${exec_tmpdir}"
      fi
      cd "${repo_root}" || exit 1
      "${venv_dir}/bin/python" -m pytest tests/ -q && "${venv_dir}/bin/shellcheck" scripts/*.sh
    ) || return 1
    echo "OK"
  else
    echo
    echo "Ready. To run the tests:"
    echo "  source ${venv_dir}/bin/activate"
    echo "  pytest tests/ -v && shellcheck scripts/*.sh"
  fi
}

# Sourced, this runs in the caller's shell, so it must not leave anything
# behind: unset every helper (and this function itself), keeping the result
# code in a local that dies with the function.
bde_cleanup() {
  local rc="$1"
  unset -f bde_usage bde_report bde_require_tool bde_check_python bde_check_system \
    bde_install_system_packages bde_dir_is_noexec bde_handle_tmpdir bde_main bde_cleanup
  return "$rc"
}

# Entry point. Sourced: no shell-wide options (an errexit would close the
# caller's terminal on the first failing command) and report through the
# return code. Run: strict mode, and exit with the code.
if [[ "${BASH_SOURCE[0]}" != "${0}" ]]; then
  bde_main 1 "$@"
  bde_cleanup $?
  return $?
else
  set -euo pipefail
  bde_main 0 "$@"
  exit $?
fi
