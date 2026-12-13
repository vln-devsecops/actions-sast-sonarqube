"""scripts/bootstrap_dev_env.sh sets up a machine to run this repo's tests.

It checks the system prerequisites, creates a virtualenv, installs
requirements-dev.txt and verifies the tools actually run. These tests pin its
behaviour without the network: prerequisite reporting runs against a stub
PATH, the noexec-temp-dir detection reads a fake mounts file, and venv
creation runs with `--no-install`. (Its pip step is exercised by running the
script for real, which needs network.)
"""
import os
import shutil
import stat
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "bootstrap_dev_env.sh"
BASH = shutil.which("bash")
BASE_UTILS = ["sed", "id", "mkdir", "chmod", "grep", "dirname", "cat", "rm"]


def make_path(tmp_path, tools):
    """A directory of stub executables standing in for `tools`.

    python3 is the real interpreter (the script runs `python3 -c`/`-m venv`);
    everything else is a no-op script. Written under tmp_path, so this needs
    an exec-able temp dir, like the other fixtures in this suite.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # Basic utilities any machine has: link the real ones, so the stub PATH
    # only differs from a real one in the tools under test.
    for util in BASE_UTILS:
        real = shutil.which(util)
        if real:
            (bin_dir / util).symlink_to(real)
    for tool in tools:
        target = bin_dir / tool
        if tool == "python3":
            target.symlink_to(sys.executable)
        else:
            target.write_text("#!/bin/sh\nexit 0\n")
            target.chmod(target.stat().st_mode | stat.S_IXUSR)
    return bin_dir


def run(*args, path=None, env=None):
    full_env = {k: v for k, v in os.environ.items() if k not in {"TMPDIR", "BOOTSTRAP_MOUNTS_FILE"}}
    if path is not None:
        full_env["PATH"] = str(path)
    full_env.update(env or {})
    return subprocess.run([BASH, str(SCRIPT), *args], env=full_env, capture_output=True, text=True, timeout=120)


ALL_TOOLS = ["python3", "git", "curl", "jq"]


def test_help_describes_every_flag_and_exits_zero():
    result = run("--help")

    assert result.returncode == 0
    for flag in ("--check", "--system", "--venv-dir", "--no-install", "--run-tests"):
        assert flag in result.stdout


def test_an_unknown_flag_is_rejected():
    result = run("--bogus")

    assert result.returncode == 2
    assert "--bogus" in result.stderr


def test_check_reports_each_prerequisite_and_exits_zero_when_all_are_present(tmp_path):
    bin_dir = make_path(tmp_path, ALL_TOOLS)

    result = run("--check", path=bin_dir)

    assert result.returncode == 0, result.stderr
    for tool in ALL_TOOLS:
        assert tool in result.stdout


def test_check_exits_nonzero_naming_a_missing_required_tool_and_how_to_install_it(tmp_path):
    bin_dir = make_path(tmp_path, ["python3", "git", "curl"])  # no jq

    result = run("--check", path=bin_dir)

    assert result.returncode == 1
    assert "jq" in result.stdout + result.stderr
    assert "--system" in result.stdout + result.stderr


def test_a_missing_docker_is_only_a_warning_because_unit_tests_do_not_need_it(tmp_path):
    bin_dir = make_path(tmp_path, ALL_TOOLS)  # no docker

    result = run("--check", path=bin_dir)

    assert result.returncode == 0
    assert "docker" in result.stdout


def test_check_does_not_create_anything(tmp_path):
    bin_dir = make_path(tmp_path, ALL_TOOLS)
    venv = tmp_path / "should-not-exist"

    run("--check", "--venv-dir", str(venv), path=bin_dir)

    assert not venv.exists()


def test_a_noexec_temp_dir_is_detected_and_an_exec_able_one_suggested(tmp_path):
    bin_dir = make_path(tmp_path, ALL_TOOLS)
    mounts = tmp_path / "mounts"
    mounts.write_text("tmpfs /tmp tmpfs rw,nosuid,nodev,noexec,relatime 0 0\n/dev/sda1 / ext4 rw 0 0\n")

    result = run("--check", path=bin_dir, env={"BOOTSTRAP_MOUNTS_FILE": str(mounts), "TMPDIR": "/tmp/work"})

    assert "noexec" in result.stdout
    assert "export TMPDIR=" in result.stdout


def test_an_exec_able_temp_dir_gets_no_noexec_warning(tmp_path):
    bin_dir = make_path(tmp_path, ALL_TOOLS)
    mounts = tmp_path / "mounts"
    mounts.write_text("tmpfs /tmp tmpfs rw,nosuid,nodev,relatime 0 0\n/dev/sda1 / ext4 rw 0 0\n")

    result = run("--check", path=bin_dir, env={"BOOTSTRAP_MOUNTS_FILE": str(mounts), "TMPDIR": "/tmp/work"})

    assert "noexec" not in result.stdout


def test_the_longest_matching_mount_decides_noexec(tmp_path):
    # /var is noexec but /var/tmp is not: a TMPDIR under /var/tmp is fine.
    bin_dir = make_path(tmp_path, ALL_TOOLS)
    mounts = tmp_path / "mounts"
    mounts.write_text("/dev/a /var ext4 rw,noexec 0 0\n/dev/b /var/tmp ext4 rw 0 0\n")

    result = run("--check", path=bin_dir, env={"BOOTSTRAP_MOUNTS_FILE": str(mounts), "TMPDIR": "/var/tmp/x"})

    assert "noexec" not in result.stdout


def test_no_install_creates_a_working_virtualenv_and_exits_zero():
    # Under the repo (gitignored .pytest_cache), not tmp_path: the venv's own
    # python must be executable, which a noexec /tmp would forbid.
    venv = ROOT / ".pytest_cache" / f"bootstrap-venv-{uuid.uuid4().hex}"
    try:
        result = run("--no-install", "--venv-dir", str(venv), path=os.environ["PATH"])

        assert result.returncode == 0, result.stdout + result.stderr
        assert (venv / "bin" / "python").exists()
    finally:
        shutil.rmtree(venv, ignore_errors=True)


def test_dev_requirements_install_everything_the_documented_test_procedure_uses():
    lines = {line.split("#")[0].strip() for line in (ROOT / "requirements-dev.txt").read_text().splitlines()}
    names = {line.split(">")[0].split("=")[0].split("<")[0].strip().lower() for line in lines if line}

    # pytest + coverage for `pytest --cov`, shellcheck for `shellcheck scripts/*.sh`
    assert {"pytest", "pytest-cov", "shellcheck-py"} <= names


def test_virtualenv_directories_are_gitignored():
    ignored = (ROOT / ".gitignore").read_text().splitlines()

    assert ".venv/" in ignored


# --- sourcing --------------------------------------------------------------
#
# `source scripts/bootstrap_dev_env.sh` runs inside the caller's own shell, so
# it can leave TMPDIR pointing at an exec-able directory (an executed script
# can't change its parent's environment), but it must never exit that shell,
# change its options, or leave its helper functions behind.


def run_sourced(tmp_path, tail, *args, path, env=None):
    """Run `source SCRIPT args; <tail>` in a fresh bash and return the result."""
    full_env = {k: v for k, v in os.environ.items() if k not in {"TMPDIR", "BOOTSTRAP_MOUNTS_FILE"}}
    full_env["PATH"] = str(path)
    full_env["XDG_CACHE_HOME"] = str(tmp_path / "cache")
    full_env.update(env or {})
    quoted = " ".join(f"'{a}'" for a in args)
    return subprocess.run(
        [BASH, "-c", f"source '{SCRIPT}' {quoted}; rc=$?; {tail}"],
        env=full_env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def noexec_mounts(tmp_path):
    mounts = tmp_path / "mounts"
    mounts.write_text("tmpfs /tmp/work tmpfs rw,nosuid,nodev,noexec 0 0\n/dev/sda1 / ext4 rw 0 0\n")
    return {"BOOTSTRAP_MOUNTS_FILE": str(mounts), "TMPDIR": "/tmp/work/t"}


def test_sourcing_with_a_noexec_tmpdir_exports_an_exec_able_one_in_the_callers_shell(tmp_path):
    bin_dir = make_path(tmp_path, ALL_TOOLS)

    result = run_sourced(
        tmp_path, 'echo "TMPDIR=$TMPDIR"; test -d "$TMPDIR" && echo DIR_EXISTS',
        "--no-install", "--venv-dir", str(tmp_path / "v"), path=bin_dir, env=noexec_mounts(tmp_path),
    )

    assert result.returncode == 0, result.stderr
    assert f"TMPDIR={tmp_path}/cache/actions-sast-sonarqube-tmp" in result.stdout
    assert "DIR_EXISTS" in result.stdout


def test_sourcing_with_an_exec_able_tmpdir_leaves_it_alone(tmp_path):
    bin_dir = make_path(tmp_path, ALL_TOOLS)
    mounts = tmp_path / "mounts"
    mounts.write_text("/dev/sda1 / ext4 rw 0 0\n")

    result = run_sourced(
        tmp_path, 'echo "TMPDIR=$TMPDIR"',
        "--no-install", "--venv-dir", str(tmp_path / "v"), path=bin_dir,
        env={"BOOTSTRAP_MOUNTS_FILE": str(mounts), "TMPDIR": "/tmp/work/t"},
    )

    assert "TMPDIR=/tmp/work/t" in result.stdout


def test_sourcing_in_check_mode_changes_nothing_but_still_says_what_to_export(tmp_path):
    bin_dir = make_path(tmp_path, ALL_TOOLS)

    result = run_sourced(tmp_path, 'echo "TMPDIR=$TMPDIR"', "--check", path=bin_dir, env=noexec_mounts(tmp_path))

    assert "TMPDIR=/tmp/work/t" in result.stdout
    assert "export TMPDIR=" in result.stdout
    assert not (tmp_path / "cache").exists()


def test_sourcing_a_failing_check_returns_nonzero_without_killing_the_callers_shell(tmp_path):
    bin_dir = make_path(tmp_path, ["python3", "git", "curl"])  # no jq

    result = run_sourced(tmp_path, 'echo "rc=$rc"; echo STILL_ALIVE', "--check", path=bin_dir)

    assert "rc=1" in result.stdout
    assert "STILL_ALIVE" in result.stdout


def test_sourcing_help_and_a_bad_flag_return_without_killing_the_callers_shell(tmp_path):
    bin_dir = make_path(tmp_path, ALL_TOOLS)

    helped = run_sourced(tmp_path, 'echo "rc=$rc"; echo STILL_ALIVE', "--help", path=bin_dir)
    bad = run_sourced(tmp_path, 'echo "rc=$rc"; echo STILL_ALIVE', "--bogus", path=bin_dir)

    assert "rc=0" in helped.stdout and "STILL_ALIVE" in helped.stdout
    assert "rc=2" in bad.stdout and "STILL_ALIVE" in bad.stdout


def test_sourcing_does_not_change_the_callers_shell_options_or_leave_functions_behind(tmp_path):
    bin_dir = make_path(tmp_path, ALL_TOOLS)

    result = run_sourced(
        tmp_path,
        'echo "after=$-"; n=0; for f in $(compgen -A function); do [[ $f == bde_* ]] && n=$((n+1)); done; echo "leaked=$n"',
        "--check", path=bin_dir,
    ).stdout
    before = subprocess.run(
        [BASH, "-c", 'echo "before=$-"'], capture_output=True, text=True, env={"PATH": str(bin_dir)}
    ).stdout

    # `rc=$?;` in the harness adds no option flags, so the flag sets must match.
    assert before.split("=")[1].strip() == result.split("after=")[1].splitlines()[0]
    assert "leaked=0" in result
