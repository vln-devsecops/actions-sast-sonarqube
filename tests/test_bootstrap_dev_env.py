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


def make_path(tmp_path, tools):
    """A directory of stub executables standing in for `tools`.

    python3 is the real interpreter (the script runs `python3 -c`/`-m venv`);
    everything else is a no-op script. Written under tmp_path, so this needs
    an exec-able temp dir, like the other fixtures in this suite.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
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
