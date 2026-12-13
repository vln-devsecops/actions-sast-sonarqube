"""The root `bootstrap` script, per the org's repo-bootstrap-standard.

A human sources it (`source ./bootstrap`) and gets a shell that is ready to
use: .env loaded, .venv created and *activated*, requirements-dev.txt
installed, and a usable TMPDIR. Automation (CI, an LLM agent) runs it as a
script instead (`./bootstrap`, optionally `--run-tests`) - a script can't
change its parent shell, so that path does the setup and says so.

These tests pin both behaviours without the network: prerequisite reporting
runs against a stub PATH, the noexec-temp-dir detection reads a fake mounts
file, and venv creation runs with `--no-install`. Each test works in a
throwaway copy of the repo root, so the .env the script may create never
lands in the real checkout. (Its pip step is exercised by running the script
for real, which needs network.)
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
BASH = shutil.which("bash")
BASE_UTILS = ["sed", "id", "mkdir", "chmod", "grep", "dirname", "cat", "rm", "cp"]
ALL_TOOLS = ["python3", "git", "curl", "jq"]
REPO_FILES = ["bootstrap", "dot-env", "requirements.txt", "requirements-dev.txt"]


@pytest.fixture
def repo(tmp_path):
    """A throwaway repo root holding the real bootstrap, dot-env and requirements."""
    root = tmp_path / "repo"
    root.mkdir()
    for name in REPO_FILES:
        shutil.copy2(ROOT / name, root / name)
    return root


def make_path(tmp_path, tools):
    """A directory of stub executables standing in for `tools`.

    python3 is the real interpreter (the script runs `python3 -c`/`-m venv`);
    the rest are no-op scripts. The basic utilities any machine has are the
    real ones, so the stub PATH only differs in the tools under test.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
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


def clean_env(extra=None):
    env = {k: v for k, v in os.environ.items() if k not in {"TMPDIR", "BOOTSTRAP_MOUNTS_FILE", "VIRTUAL_ENV"}}
    env.update(extra or {})
    return env


def run(repo, *args, path=None, env=None):
    """Run `./bootstrap args` as a script."""
    full_env = clean_env(env)
    if path is not None:
        full_env["PATH"] = str(path)
    return subprocess.run(
        [BASH, str(repo / "bootstrap"), *args], env=full_env, capture_output=True, text=True, timeout=120
    )


def run_sourced(repo, tail, *args, path, env=None):
    """Run `source ./bootstrap args; rc=$?; <tail>` in a fresh bash."""
    full_env = clean_env(env)
    full_env["PATH"] = str(path)
    full_env["XDG_CACHE_HOME"] = str(repo.parent / "cache")
    quoted = " ".join(f"'{a}'" for a in args)
    return subprocess.run(
        [BASH, "-c", f"source '{repo / 'bootstrap'}' {quoted}; rc=$?; {tail}"],
        env=full_env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def noexec_mounts(repo):
    mounts = repo.parent / "mounts"
    mounts.write_text("tmpfs /tmp/work tmpfs rw,nosuid,nodev,noexec 0 0\n/dev/sda1 / ext4 rw 0 0\n")
    return {"BOOTSTRAP_MOUNTS_FILE": str(mounts), "TMPDIR": "/tmp/work/t"}


def exec_venv_dir():
    """A venv location whose python can be executed (a noexec /tmp forbids it)."""
    return ROOT / ".pytest_cache" / f"bootstrap-venv-{uuid.uuid4().hex}"


# --- repo conventions the standard requires --------------------------------


def test_the_bootstrap_script_sits_at_the_repo_root_and_is_executable():
    assert (ROOT / "bootstrap").is_file()
    assert os.access(ROOT / "bootstrap", os.X_OK)


def test_a_dot_env_template_sits_at_the_repo_root_and_dot_env_and_venv_are_gitignored():
    ignored = (ROOT / ".gitignore").read_text().splitlines()

    assert (ROOT / "dot-env").is_file()
    assert ".env" in ignored
    assert ".venv/" in ignored


def test_dev_requirements_install_everything_the_documented_test_procedure_uses():
    lines = {line.split("#")[0].strip() for line in (ROOT / "requirements-dev.txt").read_text().splitlines()}
    names = {line.split(">")[0].split("=")[0].split("<")[0].strip().lower() for line in lines if line}

    # pytest + coverage for `pytest --cov`, shellcheck for `shellcheck scripts/*.sh`
    assert {"pytest", "pytest-cov", "shellcheck-py"} <= names


# --- running it as a script (automation, LLM agents) -----------------------


def test_help_describes_every_flag_and_exits_zero(repo):
    result = run(repo, "--help")

    assert result.returncode == 0
    for flag in ("--check", "--system", "--venv-dir", "--no-install", "--run-tests"):
        assert flag in result.stdout


def test_an_unknown_flag_is_rejected(repo):
    result = run(repo, "--bogus")

    assert result.returncode == 2
    assert "--bogus" in result.stderr


def test_check_reports_each_prerequisite_and_exits_zero_when_all_are_present(repo):
    bin_dir = make_path(repo.parent, ALL_TOOLS)

    result = run(repo, "--check", path=bin_dir)

    assert result.returncode == 0, result.stderr
    for tool in ALL_TOOLS:
        assert tool in result.stdout


def test_check_exits_nonzero_naming_a_missing_required_tool_and_how_to_install_it(repo):
    bin_dir = make_path(repo.parent, ["python3", "git", "curl"])  # no jq

    result = run(repo, "--check", path=bin_dir)

    assert result.returncode == 1
    assert "jq" in result.stdout + result.stderr
    assert "--system" in result.stdout + result.stderr


def test_a_missing_docker_is_only_a_warning_because_unit_tests_do_not_need_it(repo):
    bin_dir = make_path(repo.parent, ALL_TOOLS)  # no docker

    result = run(repo, "--check", path=bin_dir)

    assert result.returncode == 0
    assert "docker" in result.stdout


def test_missing_tools_without_a_terminal_are_reported_not_prompted_for(repo):
    # No tty here: the script must not block on an install prompt.
    bin_dir = make_path(repo.parent, ["python3", "git", "curl"])  # no jq

    result = run(repo, "--no-install", "--venv-dir", str(repo.parent / "v"), path=bin_dir)

    assert result.returncode == 1
    assert "jq" in result.stdout + result.stderr
    assert not (repo.parent / "v").exists()


def test_check_creates_nothing_not_even_dot_env(repo):
    bin_dir = make_path(repo.parent, ALL_TOOLS)
    venv = repo.parent / "should-not-exist"

    run(repo, "--check", "--venv-dir", str(venv), path=bin_dir)

    assert not venv.exists()
    assert not (repo / ".env").exists()


def test_a_missing_dot_env_is_created_from_the_template_when_there_is_no_terminal(repo):
    bin_dir = make_path(repo.parent, ALL_TOOLS)

    result = run(repo, "--no-install", "--venv-dir", str(exec_venv_dir()), path=os.environ["PATH"])

    assert result.returncode == 0, result.stdout + result.stderr
    assert (repo / ".env").read_text() == (repo / "dot-env").read_text()
    assert bin_dir  # stub PATH unused here: real venv creation needs the real PATH


def test_an_existing_dot_env_is_left_alone(repo):
    (repo / ".env").write_text("MY_SETTING=1\n")

    run(repo, "--no-install", "--venv-dir", str(exec_venv_dir()), path=os.environ["PATH"])

    assert (repo / ".env").read_text() == "MY_SETTING=1\n"


def test_no_dot_env_and_no_template_fails_with_a_clear_message(repo):
    (repo / "dot-env").unlink()

    result = run(repo, "--no-install", "--venv-dir", str(exec_venv_dir()), path=os.environ["PATH"])

    assert result.returncode == 1
    assert "dot-env" in result.stdout + result.stderr


def test_no_install_creates_a_working_virtualenv_and_exits_zero(repo):
    venv = exec_venv_dir()
    try:
        result = run(repo, "--no-install", "--venv-dir", str(venv), path=os.environ["PATH"])

        assert result.returncode == 0, result.stdout + result.stderr
        assert (venv / "bin" / "python").exists()
    finally:
        shutil.rmtree(venv, ignore_errors=True)


def test_run_as_a_script_it_says_sourcing_is_how_to_get_the_environment_in_your_shell(repo):
    venv = exec_venv_dir()
    try:
        result = run(repo, "--no-install", "--venv-dir", str(venv), path=os.environ["PATH"])

        assert "source ./bootstrap" in result.stdout
    finally:
        shutil.rmtree(venv, ignore_errors=True)


def test_a_noexec_temp_dir_is_detected_and_an_exec_able_one_suggested(repo):
    bin_dir = make_path(repo.parent, ALL_TOOLS)

    result = run(repo, "--check", path=bin_dir, env=noexec_mounts(repo))

    assert "noexec" in result.stdout
    assert "export TMPDIR=" in result.stdout


def test_an_exec_able_temp_dir_gets_no_noexec_warning(repo):
    bin_dir = make_path(repo.parent, ALL_TOOLS)
    mounts = repo.parent / "mounts"
    mounts.write_text("tmpfs /tmp tmpfs rw,nosuid,nodev,relatime 0 0\n/dev/sda1 / ext4 rw 0 0\n")

    result = run(repo, "--check", path=bin_dir, env={"BOOTSTRAP_MOUNTS_FILE": str(mounts), "TMPDIR": "/tmp/work"})

    assert "noexec" not in result.stdout


def test_the_longest_matching_mount_decides_noexec(repo):
    # /var is noexec but /var/tmp is not: a TMPDIR under /var/tmp is fine.
    bin_dir = make_path(repo.parent, ALL_TOOLS)
    mounts = repo.parent / "mounts"
    mounts.write_text("/dev/a /var ext4 rw,noexec 0 0\n/dev/b /var/tmp ext4 rw 0 0\n")

    result = run(repo, "--check", path=bin_dir, env={"BOOTSTRAP_MOUNTS_FILE": str(mounts), "TMPDIR": "/var/tmp/x"})

    assert "noexec" not in result.stdout


# --- sourcing it (a human's normal workflow) -------------------------------
#
# `source ./bootstrap` runs inside the caller's own shell, so it can leave the
# shell ready to use: .env loaded, .venv activated, TMPDIR fixed. It must
# also never exit that shell, change its options, or leave helpers behind.


def test_sourcing_activates_the_virtualenv_in_the_callers_shell(repo):
    venv = exec_venv_dir()
    try:
        result = run_sourced(
            repo, 'echo "VIRTUAL_ENV=$VIRTUAL_ENV"; echo "PY=$(command -v python)"',
            "--no-install", "--venv-dir", str(venv), path=os.environ["PATH"],
        )

        assert result.returncode == 0, result.stderr
        assert f"VIRTUAL_ENV={venv}" in result.stdout
        assert f"PY={venv}/bin/python" in result.stdout
    finally:
        shutil.rmtree(venv, ignore_errors=True)


def test_sourcing_twice_reuses_and_reactivates_the_existing_virtualenv(repo):
    venv = exec_venv_dir()
    try:
        result = run_sourced(
            repo, f'source "{repo}/bootstrap" --no-install --venv-dir "{venv}"; echo "VIRTUAL_ENV=$VIRTUAL_ENV"',
            "--no-install", "--venv-dir", str(venv), path=os.environ["PATH"],
        )

        assert "exists, reusing" in result.stdout
        assert f"VIRTUAL_ENV={venv}" in result.stdout
    finally:
        shutil.rmtree(venv, ignore_errors=True)


def test_sourcing_loads_dot_env_into_the_callers_shell_as_exported_variables(repo):
    venv = exec_venv_dir()
    (repo / ".env").write_text("SAST_TEST_SETTING=from-dot-env\n")
    try:
        result = run_sourced(
            repo, 'echo "SETTING=$SAST_TEST_SETTING"; bash -c \'echo "CHILD=$SAST_TEST_SETTING"\'',
            "--no-install", "--venv-dir", str(venv), path=os.environ["PATH"],
        )

        assert "SETTING=from-dot-env" in result.stdout
        assert "CHILD=from-dot-env" in result.stdout  # exported, not just set
    finally:
        shutil.rmtree(venv, ignore_errors=True)


def test_sourcing_with_a_noexec_tmpdir_exports_an_exec_able_one_in_the_callers_shell(repo):
    venv = exec_venv_dir()
    try:
        result = run_sourced(
            repo, 'echo "TMPDIR=$TMPDIR"; test -d "$TMPDIR" && echo DIR_EXISTS',
            "--no-install", "--venv-dir", str(venv), path=os.environ["PATH"], env=noexec_mounts(repo),
        )

        assert result.returncode == 0, result.stderr
        assert f"TMPDIR={repo.parent}/cache/actions-sast-sonarqube-tmp" in result.stdout
        assert "DIR_EXISTS" in result.stdout
    finally:
        shutil.rmtree(venv, ignore_errors=True)


def test_sourcing_with_an_exec_able_tmpdir_leaves_it_alone(repo):
    venv = exec_venv_dir()
    mounts = repo.parent / "mounts"
    mounts.write_text("/dev/sda1 / ext4 rw 0 0\n")
    try:
        result = run_sourced(
            repo, 'echo "TMPDIR=$TMPDIR"',
            "--no-install", "--venv-dir", str(venv), path=os.environ["PATH"],
            env={"BOOTSTRAP_MOUNTS_FILE": str(mounts), "TMPDIR": "/tmp/work/t"},
        )

        assert "TMPDIR=/tmp/work/t" in result.stdout
    finally:
        shutil.rmtree(venv, ignore_errors=True)


def test_sourcing_in_check_mode_changes_nothing_but_still_says_what_to_export(repo):
    bin_dir = make_path(repo.parent, ALL_TOOLS)

    result = run_sourced(repo, 'echo "TMPDIR=$TMPDIR"; echo "VENV=${VIRTUAL_ENV:-none}"', "--check", path=bin_dir, env=noexec_mounts(repo))

    assert "TMPDIR=/tmp/work/t" in result.stdout
    assert "VENV=none" in result.stdout
    assert "export TMPDIR=" in result.stdout
    assert not (repo.parent / "cache").exists()
    assert not (repo / ".env").exists()


def test_sourcing_a_failing_check_returns_nonzero_without_killing_the_callers_shell(repo):
    bin_dir = make_path(repo.parent, ["python3", "git", "curl"])  # no jq

    result = run_sourced(repo, 'echo "rc=$rc"; echo STILL_ALIVE', "--check", path=bin_dir)

    assert "rc=1" in result.stdout
    assert "STILL_ALIVE" in result.stdout


def test_sourcing_help_and_a_bad_flag_return_without_killing_the_callers_shell(repo):
    bin_dir = make_path(repo.parent, ALL_TOOLS)

    helped = run_sourced(repo, 'echo "rc=$rc"; echo STILL_ALIVE', "--help", path=bin_dir)
    bad = run_sourced(repo, 'echo "rc=$rc"; echo STILL_ALIVE', "--bogus", path=bin_dir)

    assert "rc=0" in helped.stdout and "STILL_ALIVE" in helped.stdout
    assert "rc=2" in bad.stdout and "STILL_ALIVE" in bad.stdout


def test_sourcing_does_not_change_the_callers_shell_options_or_leave_functions_behind(repo):
    bin_dir = make_path(repo.parent, ALL_TOOLS)

    result = run_sourced(
        repo,
        'echo "after=$-"; n=0; for f in $(compgen -A function); do [[ $f == _bootstrap_* ]] && n=$((n+1)); done; echo "leaked=$n"',
        "--check", path=bin_dir,
    ).stdout
    before = subprocess.run(
        [BASH, "-c", 'echo "before=$-"'], capture_output=True, text=True, env={"PATH": str(bin_dir)}
    ).stdout

    assert before.split("=")[1].strip() == result.split("after=")[1].splitlines()[0]
    assert "leaked=0" in result
