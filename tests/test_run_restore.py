"""Specs for scripts/run_restore.sh - the optional `restore-command` step
(#82) that restores NuGet packages with nuget-auth-token BEFORE the scan
step, so the credential is not in the environment of build-command, `begin`,
`end` or the scan step's own processes.

Run for real under bash, with `dotnet` replaced by a fake on PATH that
records how it was invoked. What these pin:

* the command runs with `bash -c` from the confined project-base-dir,
  with NUGET_AUTH_TOKEN, and is never interpolated by the script;
* a failing command fails the step with a fixed failure-reason;
* project-base-dir is confined exactly like run_scan.sh does it, before
  the command runs (shared code: scripts/scan_common.sh);
* MSBuild node reuse is disabled for the command and build servers are
  shut down afterwards, without the token;
* nothing the command started is left running with the credential in its
  environment: such processes are killed and the step fails.
"""
import os
import shutil
import stat
import subprocess
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
RUN_RESTORE = REPO_ROOT / "scripts" / "run_restore.sh"
NUGET_TOKEN = "nuget-secret-token-0123456789"

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None or not Path("/proc/self/environ").exists(),
    reason="run_restore.sh specs need bash and a Linux /proc",
)

# Records every call (args + environment); `build-server shutdown` fails
# when FAKE_SHUTDOWN_FAILS is set.
FAKE_DOTNET = r"""#!/usr/bin/env bash
printf '%s\0' "$@" > "$FAKE_LOG_DIR/dotnet.args"
env > "$FAKE_LOG_DIR/dotnet.env"
if [[ "$1 $2" == "build-server shutdown" && -n "${FAKE_SHUTDOWN_FAILS:-}" ]]; then
  echo "fake shutdown failure" >&2
  exit 1
fi
exit 0
"""


def _write_exe(path, text):
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture
def harness(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_exe(bin_dir / "dotnet", FAKE_DOTNET)
    log_dir = tmp_path / "log"
    log_dir.mkdir()
    workspace = tmp_path / "workspace"
    project = workspace / "src"
    project.mkdir(parents=True)
    github_output = tmp_path / "github_output"
    github_output.write_text("")

    probe = subprocess.run(
        ["bash", "-c", "command -v dotnet"],
        env={"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"},
        capture_output=True,
        text=True,
    )
    if probe.stdout.strip() != str(bin_dir / "dotnet"):
        pytest.fail(f"fake dotnet in {bin_dir} does not shadow the real one (noexec temp dir?)")

    class Harness:
        pass

    h = Harness()
    h.tmp_path = tmp_path
    h.log_dir = log_dir
    h.workspace = workspace
    h.project = project
    h.github_output = github_output
    h.bin_dir = bin_dir
    h.env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "FAKE_LOG_DIR": str(log_dir),
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_OUTPUT": str(github_output),
        "GITHUB_WORKSPACE": str(workspace),
        "PROJECT_BASE_DIR": str(project),
        "NUGET_AUTH_TOKEN": NUGET_TOKEN,
        "RESTORE_COMMAND": f"echo restored > {log_dir}/restore.ran",
        # Keep the lingering-process wait short in specs.
        "RESTORE_LINGER_WAIT_SECONDS": "1",
    }

    def run(**overrides):
        env = dict(h.env)
        for key, value in overrides.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        return subprocess.run(["bash", str(RUN_RESTORE)], env=env, capture_output=True, text=True, timeout=60)

    def output(name):
        values = [
            line.split("=", 1)[1]
            for line in h.github_output.read_text().splitlines()
            if line.startswith(f"{name}=")
        ]
        return values[-1] if values else None

    def dotnet_args():
        path = log_dir / "dotnet.args"
        return path.read_bytes().decode().split("\0")[:-1] if path.exists() else None

    h.run = run
    h.output = output
    h.dotnet_args = dotnet_args
    return h


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A killed child of an exited shell may linger as a zombie until init
    # reaps it; a zombie holds no environment and runs nothing.
    try:
        return Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1][0] != "Z"
    except FileNotFoundError:
        return False


# --- happy path -------------------------------------------------------------------


def test_restore_runs_the_command_from_project_base_dir_with_the_token(harness):
    result = harness.run(RESTORE_COMMAND=f"pwd > {harness.log_dir}/restore.cwd; env > {harness.log_dir}/restore.env")
    assert result.returncode == 0, result.stderr + result.stdout
    assert (harness.log_dir / "restore.cwd").read_text().strip() == str(harness.project)
    env_text = (harness.log_dir / "restore.env").read_text()
    assert f"NUGET_AUTH_TOKEN={NUGET_TOKEN}" in env_text.splitlines()
    assert harness.output("failure-reason") is None


def test_restore_disables_msbuild_node_reuse_for_the_command(harness):
    # A reused MSBuild worker node started during restore would outlive it
    # with NUGET_AUTH_TOKEN in its environment, and build-command's build
    # would then run inside it.
    result = harness.run(RESTORE_COMMAND=f"env > {harness.log_dir}/restore.env")
    assert result.returncode == 0, result.stderr
    assert "MSBUILDDISABLENODEREUSE=1" in (harness.log_dir / "restore.env").read_text().splitlines()


def test_restore_command_is_not_shell_interpolated_by_the_script(harness):
    marker = harness.log_dir / "quoted"
    result = harness.run(RESTORE_COMMAND=f"printf '%s' \"$PWD\" '$HOME' > {marker}")
    assert result.returncode == 0, result.stderr
    assert marker.read_text() == f"{harness.project}$HOME"


def test_restore_never_echoes_the_token(harness):
    result = harness.run()
    assert result.returncode == 0, result.stderr
    assert NUGET_TOKEN not in result.stdout + result.stderr


def test_restore_shuts_down_build_servers_without_the_token(harness):
    result = harness.run()
    assert result.returncode == 0, result.stderr
    assert harness.dotnet_args() == ["build-server", "shutdown"]
    assert "NUGET_AUTH_TOKEN" not in (harness.log_dir / "dotnet.env").read_text()


def test_restore_build_server_shutdown_failure_is_a_warning_not_a_failure(harness):
    # The lingering-process check below is what actually verifies nothing
    # kept the credential; a shutdown that reports an error is not proof
    # that something did.
    result = harness.run(FAKE_SHUTDOWN_FAILS="1")
    assert result.returncode == 0, result.stderr
    assert "::warning::" in result.stdout


def test_restore_without_dotnet_on_path_skips_the_shutdown(harness):
    # A PATH of only the tools run_restore.sh uses: on GitHub's runners
    # `dotnet` shares /usr/bin with bash, so dropping PATH entries that
    # contain it would drop bash too.
    tools = harness.tmp_path / "tools-without-dotnet"
    tools.mkdir()
    for tool in ("bash", "env", "dirname", "od", "tr", "grep", "sleep", "cat"):
        found = shutil.which(tool)
        assert found, f"{tool} is needed for this spec"
        (tools / tool).symlink_to(found)
    result = harness.run(PATH=str(tools))
    assert result.returncode == 0, result.stderr
    assert harness.dotnet_args() is None


# --- fail-closed paths ----------------------------------------------------------------


def test_restore_without_a_command_fails(harness):
    result = harness.run(RESTORE_COMMAND="")
    assert result.returncode != 0
    assert harness.output("failure-reason") == "restore-command-required"


def test_restore_failing_command_fails_with_its_status(harness):
    result = harness.run(RESTORE_COMMAND="exit 3")
    assert result.returncode != 0
    assert harness.output("failure-reason") == "restore-command-failed"
    assert "status 3" in result.stderr


def test_restore_failure_still_shuts_down_build_servers(harness):
    # A failed restore can leave nodes behind just as well as a good one.
    result = harness.run(RESTORE_COMMAND="exit 3")
    assert result.returncode != 0
    assert harness.dotnet_args() == ["build-server", "shutdown"]


def test_restore_kills_and_fails_on_a_process_left_running_with_the_credential(harness):
    pid_file = harness.log_dir / "bg.pid"
    result = harness.run(RESTORE_COMMAND=f"sleep 300 >/dev/null 2>&1 & echo $! > {pid_file}")
    pid = int(pid_file.read_text())
    try:
        assert result.returncode != 0
        assert harness.output("failure-reason") == "restore-left-processes"
        assert str(pid) in result.stderr
        deadline = time.monotonic() + 5
        while _alive(pid) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not _alive(pid), "the lingering process still holds the credential"
    finally:
        if _alive(pid):
            os.kill(pid, 9)


def test_restore_waits_for_a_process_that_exits_on_its_own(harness):
    # A short-lived straggler (e.g. a node shutting down) is not a failure.
    result = harness.run(
        RESTORE_COMMAND="sleep 0.3 >/dev/null 2>&1 &",
        RESTORE_LINGER_WAIT_SECONDS="5",
    )
    assert result.returncode == 0, result.stderr
    assert harness.output("failure-reason") is None


def test_restore_ignores_unrelated_processes_holding_the_same_token(harness):
    # Another job on the same self-hosted host may hold the same secret;
    # only processes this restore started (tagged in their environment)
    # count.
    other = subprocess.Popen(
        ["sleep", "300"], env={"PATH": os.environ["PATH"], "NUGET_AUTH_TOKEN": NUGET_TOKEN}
    )
    try:
        result = harness.run()
        assert result.returncode == 0, result.stderr
        assert other.poll() is None, "an unrelated process was killed"
    finally:
        other.kill()
        other.wait()


def test_restore_refuses_project_base_dir_outside_workspace_before_running(harness):
    outside = harness.tmp_path / "outside"
    outside.mkdir()
    result = harness.run(PROJECT_BASE_DIR=str(outside))
    assert result.returncode != 0
    assert harness.output("failure-reason") == "project-base-dir-outside-workspace"
    assert not (harness.log_dir / "restore.ran").exists()


def test_restore_refuses_project_base_dir_outside_checkout_root_before_running(harness):
    sibling = harness.workspace / ".sast-sonarqube"
    sibling.mkdir()
    result = harness.run(PROJECT_BASE_DIR=str(sibling), CHECKOUT_ROOT=str(harness.project))
    assert result.returncode != 0
    assert harness.output("failure-reason") == "project-base-dir-outside-checkout"
    assert not (harness.log_dir / "restore.ran").exists()


def test_restore_refuses_a_missing_project_base_dir(harness):
    result = harness.run(PROJECT_BASE_DIR=str(harness.tmp_path / "nope"))
    assert result.returncode != 0
    assert harness.output("failure-reason") == "project-base-dir-missing"
