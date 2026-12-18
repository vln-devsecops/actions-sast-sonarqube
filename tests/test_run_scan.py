"""Specs for scripts/run_scan.sh, run for real under bash with `docker`,
`curl`, `dotnet` and `dotnet-sonarscanner` replaced by fakes on PATH that
record how they were invoked. Covers mode selection and input validation,
the `cli` invocation staying byte-for-byte what it was before `dotnet`
mode existed (regression), and the `dotnet` begin/build/end sequence and
its fail-closed paths. Live behaviour against a real SonarQube is covered
by ci.yml's dotnet jobs and docs/test-procedure.md.

The second half ("project-base-dir handling", from #55/#57) uses its own,
smaller docker stub that only records arguments and then fails the scan,
to check what run_scan.sh would mount and whether it gets that far at
all: the GITHUB_WORKSPACE confinement and the project.settings override."""
import json
import os
import platform
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
RUN_SCAN = REPO_ROOT / "scripts" / "run_scan.sh"
SCANNER_IMAGE = "sonarsource/sonar-scanner-cli:12.0.0.0000_7.1"
TOKEN = "squ_faketoken0123456789"
HOST = "http://localhost:9000"

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("jq") is None,
    reason="run_scan.sh specs need bash and jq",
)

FAKE_DOCKER = r"""#!/usr/bin/env bash
set -euo pipefail
if [[ "$1" == "compose" ]]; then
  if [[ "$*" == *"ps -a -q sonarqube"* ]]; then
    # FAKE_SONARQUBE_PS_FAILS: the compose `ps` lookup itself fails
    # (e.g. docker/compose broken), as opposed to succeeding with no
    # matching container.
    if [[ -n "${FAKE_SONARQUBE_PS_FAILS:-}" ]]; then
      echo "fake docker compose ps failure" >&2
      exit 1
    fi
    # FAKE_SONARQUBE_PS_OUTPUT unset/empty (the default): no matching
    # compose container at all - this harness has no real compose stack,
    # so the scanner falls back to the host network. A test that wants the
    # "found" path sets this to one container id (or two, newline-joined,
    # for the "ambiguous" case).
    if [[ -n "${FAKE_SONARQUBE_PS_OUTPUT:-}" ]]; then
      printf '%s\n' "$FAKE_SONARQUBE_PS_OUTPUT"
    fi
    exit 0
  fi
  echo "sonarqube:26.8.0.126808-community"
  echo "__IMAGE__"
  exit 0
fi
if [[ "$1" == "inspect" ]]; then
  if [[ -n "${FAKE_SONARQUBE_INSPECT_FAILS:-}" ]]; then
    echo "fake docker inspect failure" >&2
    exit 1
  fi
  if [[ "$*" == *".State.Status"* ]]; then
    echo "${FAKE_SONARQUBE_STATUS:-running}"
    exit 0
  fi
  # Mirrors the real `docker inspect -f '{{json .NetworkSettings.Networks}}'`
  # output (a JSON object keyed by network name), since run_scan.sh pipes
  # this through a real `jq -r 'keys[]'` to extract them.
  json="{"
  first=true
  for net in ${FAKE_SONAR_NETWORKS:-fake-network}; do
    if [[ "$first" == true ]]; then first=false; else json+=","; fi
    json+="\"${net}\":{}"
  done
  json+="}"
  echo "$json"
  exit 0
fi
if [[ "$1" == "run" ]]; then
  printf '%s\0' "$@" > "$FAKE_LOG_DIR/docker-run.args"
  prev=""
  for arg in "$@"; do
    if [[ "$prev" == "-v" && "$arg" == *":/tmp/sonar-cache" ]]; then
      cache="${arg%:/tmp/sonar-cache}"
      mkdir -p "$cache/scannerwork"
      echo "ceTaskId=CLI-TASK" > "$cache/scannerwork/report-task.txt"
    fi
    prev="$arg"
  done
  if [[ -n "${FAKE_DOCKER_RUN_FAIL:-}" ]]; then
    echo "ERROR Error during SonarScanner Engine execution"
    exit 2
  fi
  echo "INFO  EXECUTION SUCCESS"
  exit 0
fi
echo "unexpected docker call: $*" >&2
exit 99
""".replace("__IMAGE__", SCANNER_IMAGE)

FAKE_CURL = r"""#!/usr/bin/env bash
echo "$*" >> "$FAKE_LOG_DIR/curl.calls"
echo '{"task":{"status":"SUCCESS"}}'
"""

# `dotnet tool install <id> --version <v> --tool-path <dir>` drops the fake
# scanner below into <dir>, the way the real one would.
FAKE_DOTNET = r"""#!/usr/bin/env bash
set -euo pipefail
printf '%s\0' "$@" > "$FAKE_LOG_DIR/dotnet-tool.args"
env > "$FAKE_LOG_DIR/dotnet-tool.env"
if [[ "$1 $2" != "tool install" ]]; then
  echo "unexpected dotnet call: $*" >&2
  exit 99
fi
tool_path=""
prev=""
for arg in "$@"; do
  [[ "$prev" == "--tool-path" ]] && tool_path="$arg"
  prev="$arg"
done
mkdir -p "$tool_path"
cp "$FAKE_SCANNER_SRC" "$tool_path/dotnet-sonarscanner"
chmod +x "$tool_path/dotnet-sonarscanner"
"""

# Mimics the files the real dotnet-sonarscanner 12.1.0 leaves behind (see
# tests/test_check_dotnet_projects.py) according to FAKE_END_MODE:
#   ok        one project, built and analyzed
#   partial   ok + an out/<n>/ dir with no ProjectInfo.xml (build failed)
#   duplicate ok + a project `end` dropped (WARNING ... will not be analyzed)
#   fail      `end` exits 1
#   noreport  `end` exits 0 but writes no report-task.txt
FAKE_SCANNER = r"""#!/usr/bin/env bash
set -euo pipefail
step="$1"
printf '%s\0' "$@" > "$FAKE_LOG_DIR/scanner-$step.args"
pwd > "$FAKE_LOG_DIR/scanner-$step.cwd"
env > "$FAKE_LOG_DIR/scanner-$step.env"
if [[ "$step" == "begin" ]]; then
  [[ "${FAKE_BEGIN_MODE:-ok}" == "fail" ]] && { echo "begin failed" >&2; exit 1; }
  mkdir -p .sonarqube/conf
  echo "Pre-processing succeeded."
  exit 0
fi
mode="${FAKE_END_MODE:-ok}"
[[ "$mode" == "fail" ]] && { echo "Post-processing failed. Exit code: 1"; exit 1; }
if [[ "$mode" == "noanalyzable" ]]; then
  echo "No analyzable projects were found. SonarQube analysis will not be performed."
  echo "Post-processing failed. Exit code: 1"
  exit 1
fi
out=.sonarqube/out
mkdir -p "$out/0" "$out/.sonar" .sonarqube/conf/0
# The real listing starts with a UTF-8 BOM; Program.cs is the only file the
# "build" compiled.
printf '\xef\xbb\xbf%s\n' "$PWD/Program.cs" > .sonarqube/conf/0/FilesToAnalyze.txt
cat > "$out/0/ProjectInfo.xml" <<XML
<?xml version="1.0" encoding="utf-8"?>
<ProjectInfo xmlns="http://www.sonarsource.com/msbuild/integration/2015/1">
  <ProjectName>Tiny.Core</ProjectName>
  <ProjectGuid>742e96f3-4aee-28a3-3120-ce8630155aa7</ProjectGuid>
  <FullPath>/w/Tiny.Core/Tiny.Core.csproj</FullPath>
  <IsExcluded>false</IsExcluded>
  <AnalysisResultFiles><AnalysisResultFile Id="FilesToAnalyze" Location="$PWD/.sonarqube/conf/0/FilesToAnalyze.txt" /></AnalysisResultFiles>
</ProjectInfo>
XML
if [[ "$mode" == "perfile" ]]; then
  # Program.cs excluded per file (<Compile Update><SonarQubeExclude>):
  # gone from FilesToAnalyze, still in the analyzer's file-metadata.pb.
  sed -i 's#<AnalysisResultFiles>.*</AnalysisResultFiles>#<AnalysisResultFiles />#' "$out/0/ProjectInfo.xml"
  mkdir -p "$out/0/output-cs"
  python3 - "$PWD/Program.cs" "$out/0/output-cs/file-metadata.pb" <<'PY'
import sys
def varint(n):
    out = bytearray()
    while True:
        out.append((n & 0x7F) | (0x80 if n > 0x7F else 0))
        n >>= 7
        if not n:
            return bytes(out)
path = sys.argv[1].encode()
msg = b"\x0a" + varint(len(path)) + path + b"\x1a\x05utf-8"
open(sys.argv[2], "wb").write(varint(len(msg)) + msg)
PY
fi
if [[ "$mode" == "excluded" ]]; then
  mkdir -p "$out/1"
  cat > "$out/1/ProjectInfo.xml" <<'XML'
<?xml version="1.0" encoding="utf-8"?>
<ProjectInfo xmlns="http://www.sonarsource.com/msbuild/integration/2015/1">
  <ProjectName>Excluded</ProjectName>
  <ProjectGuid>467f10aa-28ab-8c29-d665-51bb75b75902</ProjectGuid>
  <FullPath>/w/Excluded/Excluded.csproj</FullPath>
  <IsExcluded>true</IsExcluded>
</ProjectInfo>
XML
  echo "21:03:51.291  The exclude flag has been set so the project will not be analyzed. Project file: /w/Excluded/Excluded.csproj"
fi
echo '{"scannerProperties":[{"key":"sonar.modules","value":"742E96F3-4AEE-28A3-3120-CE8630155AA7"}]}' > "$out/ScannerEngineInput.json"
if [[ "$mode" == "badjson" ]]; then
  # Makes check_dotnet_projects.py crash (json.load) before it decides.
  echo '{not json' > "$out/ScannerEngineInput.json"
fi
if [[ "$mode" == "partial" ]]; then
  mkdir -p "$out/1"
fi
if [[ "$mode" == "duplicate" ]]; then
  echo 'WARNING: Duplicate ProjectGuid: "0". The project will not be analyzed. Project file: "/w/B/B.csproj"'
fi
if [[ "$mode" != "noreport" ]]; then
  echo "ceTaskId=DOTNET-TASK" > "$out/.sonar/report-task.txt"
fi
echo "ANALYSIS SUCCESSFUL"
"""


def _write_exe(path, text):
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture
def harness(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_exe(bin_dir / "docker", FAKE_DOCKER)
    _write_exe(bin_dir / "curl", FAKE_CURL)
    _write_exe(bin_dir / "dotnet", FAKE_DOTNET)
    fake_scanner = tmp_path / "fake-dotnet-sonarscanner"
    _write_exe(fake_scanner, FAKE_SCANNER)

    log_dir = tmp_path / "log"
    log_dir.mkdir()
    runner_temp = tmp_path / "runner_temp"
    runner_temp.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    (project / "Program.cs").write_text("class P {}\n")
    github_output = tmp_path / "github_output"
    github_output.write_text("")

    # The fakes must shadow the real binaries - on a host whose temp dir is
    # mounted noexec they silently wouldn't, and the "fake" scan would run
    # the real docker. Point TMPDIR (or pytest --basetemp) at an exec-able
    # directory there.
    probe = subprocess.run(
        ["bash", "-c", "command -v docker; docker compose config --images"],
        env={"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"},
        capture_output=True,
        text=True,
    )
    if SCANNER_IMAGE not in probe.stdout:
        pytest.fail(f"fake docker in {bin_dir} is not executable (noexec temp dir?): {probe.stdout}{probe.stderr}")

    class Harness:
        pass

    h = Harness()
    h.tmp_path = tmp_path
    h.log_dir = log_dir
    h.project = project
    h.runner_temp = runner_temp
    h.github_output = github_output
    h.env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "FAKE_LOG_DIR": str(log_dir),
        "FAKE_SCANNER_SRC": str(fake_scanner),
        "RUNNER_TEMP": str(runner_temp),
        "GITHUB_OUTPUT": str(github_output),
        "SONAR_HOST_URL": HOST,
        "SONAR_TOKEN": TOKEN,
        "PROJECT_KEY": "my-key",
        "PROJECT_BASE_DIR": str(project),
        "COMPOSE_FILE": str(REPO_ROOT / "docker-compose.ephemeral.yml"),
        "SAST_CONFIG_FILE": str(project / ".sastrc"),
        "SAST_IGNORE_FILE": str(project / ".sastignore"),
    }

    def run(**overrides):
        env = dict(h.env)
        for key, value in overrides.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        return subprocess.run(["bash", str(RUN_SCAN)], env=env, capture_output=True, text=True, timeout=60)

    def args(name):
        path = log_dir / name
        if not path.exists():
            return None
        return path.read_bytes().decode().split("\0")[:-1]

    h.run = run
    h.args = args
    return h


def _normalize_cache_mount(args):
    return [re.sub(r"sonar-scanner-cache\.[A-Za-z0-9]+", "sonar-scanner-cache.XXXXXX", a) for a in args]


def _expected_cli_args(h, extra=(), network=("--network", "host"), container_host_url=HOST):
    # network/container_host_url default to the host-network fallback (no
    # compose "sonarqube" container found - see FAKE_DOCKER's "ps -a -q
    # sonarqube" default). Pass network=("--network", "<name>") and
    # container_host_url="http://sonarqube:9000" for the "joined the
    # compose network" scenario instead.
    return [
        "run",
        "--rm",
        *network,
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "-e",
        f"SONAR_HOST_URL={container_host_url}",
        "-e",
        f"SONAR_TOKEN={TOKEN}",
        "-e",
        "HOME=/tmp",
        "-e",
        "SONAR_USER_HOME=/tmp/sonar-cache",
        "-v",
        f"{h.project}:/usr/src:ro",
        "-v",
        f"{h.runner_temp}/sonar-scanner-cache.XXXXXX:/tmp/sonar-cache",
        "-w",
        "/usr/src",
        SCANNER_IMAGE,
        "-Dsonar.projectKey=my-key",
        "-Dsonar.projectBaseDir=/usr/src",
        "-Dsonar.working.directory=/tmp/sonar-cache/scannerwork",
        "-Dproject.settings=/tmp/sonar-cache/empty-sonar-project.properties",
        *extra,
    ]


# --- cli mode: regression ------------------------------------------------------


def test_cli_default_invocation_is_unchanged(harness):
    # No new inputs set at all (SCANNER_MODE/BUILD_COMMAND/... absent), and
    # this harness has no real compose "sonarqube" container for the
    # default sonar-host-url to find (FAKE_DOCKER's "ps -a -q sonarqube"
    # default) - the scanner falls back to the host network, with a
    # deprecation warning, exactly as it always has. The project mount is
    # still `:ro` and sonar.working.directory still moved off it either
    # way - see _expected_cli_args.
    result = harness.run()
    assert result.returncode == 0, result.stderr
    assert _normalize_cache_mount(harness.args("docker-run.args")) == _expected_cli_args(harness)
    assert harness.args("dotnet-tool.args") is None
    assert "Compute engine task succeeded." in result.stdout
    assert "::warning::" in result.stdout and "deprecated" in result.stdout


def test_cli_explicit_mode_matches_default(harness):
    result = harness.run(SCANNER_MODE="cli", BUILD_COMMAND="", IMPORT_ROSLYN_ISSUES="false")
    assert result.returncode == 0, result.stderr
    assert _normalize_cache_mount(harness.args("docker-run.args")) == _expected_cli_args(harness)


def test_cli_invocation_with_sastrc_and_scm_disabled_is_unchanged(harness):
    (harness.project / ".sastrc").write_text('tests:\n  paths: ["tests"]\n')
    (harness.project / ".sastignore").write_text("vendor/\n")
    result = harness.run(SCM_DISABLED="true")
    assert result.returncode == 0, result.stderr
    assert _normalize_cache_mount(harness.args("docker-run.args")) == _expected_cli_args(
        harness,
        extra=[
            "-Dsonar.scm.disabled=true",
            "-Dsonar.exclusions=**/vendor/**",
            "-Dsonar.sources=.",
            "-Dsonar.tests=.",
            "-Dsonar.test.inclusions=tests/**",
        ],
    )


def test_cli_rejects_a_build_command(harness):
    # A build-command in cli mode would be silently ignored - and the
    # caller would believe their C# was built and analyzed.
    result = harness.run(SCANNER_MODE="cli", BUILD_COMMAND="dotnet build")
    assert result.returncode != 0
    assert "build-command is only used with scanner-mode: dotnet" in result.stderr
    assert harness.args("docker-run.args") is None


def test_unknown_scanner_mode_fails(harness):
    result = harness.run(SCANNER_MODE="msbuild")
    assert result.returncode != 0
    assert "scanner-mode must be 'cli' or 'dotnet'" in result.stderr
    assert harness.args("docker-run.args") is None


# --- cli mode: scanner container network (sonar-host-url, compose lookup) ------


def test_cli_joins_compose_network_when_sonarqube_container_is_found(harness):
    result = harness.run(FAKE_SONARQUBE_PS_OUTPUT="fake-container-id", FAKE_SONAR_NETWORKS="fake-network")
    assert result.returncode == 0, result.stderr
    assert _normalize_cache_mount(harness.args("docker-run.args")) == _expected_cli_args(
        harness, network=("--network", "fake-network"), container_host_url="http://sonarqube:9000"
    )
    assert "::warning::" not in result.stdout


def test_cli_joins_compose_network_when_host_url_uses_the_allocated_port(harness):
    # Per-run stacks publish SonarQube on SONAR_HOST_PORT; the scanner must
    # still join the compose network (not fall back to host networking).
    result = harness.run(
        SONAR_HOST_PORT="45123",
        SONAR_HOST_URL="http://localhost:45123",
        FAKE_SONARQUBE_PS_OUTPUT="fake-container-id",
        FAKE_SONAR_NETWORKS="fake-network",
    )
    assert result.returncode == 0, result.stderr
    assert _normalize_cache_mount(harness.args("docker-run.args")) == _expected_cli_args(
        harness, network=("--network", "fake-network"), container_host_url="http://sonarqube:9000"
    )
    assert "::warning::" not in result.stdout


def test_cli_default_port_url_is_not_the_stack_url_when_a_different_port_is_allocated(harness):
    result = harness.run(
        SONAR_HOST_PORT="45123",
        FAKE_SONARQUBE_PS_OUTPUT="fake-container-id",
        FAKE_SONAR_NETWORKS="fake-network",
    )
    assert result.returncode == 0, result.stderr
    assert "::warning::" in result.stdout and "deprecated" in result.stdout


def test_cli_non_default_sonar_host_url_falls_back_with_a_warning(harness):
    custom = "http://127.0.0.1:9000"
    # A compose container IS "found" here (FAKE_SONARQUBE_PS_OUTPUT set),
    # but sonar-host-url isn't the default, so run_scan.sh must not even
    # look - the compose lookup is for the default URL only.
    result = harness.run(
        SONAR_HOST_URL=custom, FAKE_SONARQUBE_PS_OUTPUT="fake-container-id", FAKE_SONAR_NETWORKS="fake-network"
    )
    assert result.returncode == 0, result.stderr
    assert _normalize_cache_mount(harness.args("docker-run.args")) == _expected_cli_args(
        harness, network=("--network", "host"), container_host_url=custom
    )
    assert "::warning::" in result.stdout and "deprecated" in result.stdout


@pytest.mark.parametrize(
    "overrides,reason",
    [
        ({"FAKE_SONARQUBE_PS_OUTPUT": "fake-container-id", "FAKE_SONARQUBE_STATUS": "exited"}, "sonarqube-service-not-running"),
        ({"FAKE_SONARQUBE_PS_OUTPUT": "fake-container-id", "FAKE_SONARQUBE_STATUS": "restarting"}, "sonarqube-service-not-running"),
        ({"FAKE_SONARQUBE_PS_OUTPUT": "fake-container-id", "FAKE_SONAR_NETWORKS": "net-one net-two"}, "sonarqube-network-ambiguous"),
        ({"FAKE_SONARQUBE_PS_OUTPUT": "fake-container-id-1\nfake-container-id-2"}, "sonarqube-service-ambiguous"),
        ({"FAKE_SONARQUBE_PS_FAILS": "1"}, "sonarqube-lookup-failed"),
        ({"FAKE_SONARQUBE_PS_OUTPUT": "fake-container-id", "FAKE_SONARQUBE_INSPECT_FAILS": "1"}, "sonarqube-service-not-running"),
    ],
)
def test_cli_sonarqube_lookup_errors_fail_closed_with_a_reason(harness, overrides, reason):
    result = harness.run(**overrides)
    assert result.returncode != 0
    assert _output(harness, "failure-reason") == reason
    assert harness.args("docker-run.args") is None


def test_cli_sonarqube_ps_failure_does_not_silently_fall_back(harness):
    """A failing `docker compose ps` must not look like "no container
    found" - that would silently turn host networking back on instead of
    surfacing the broken lookup."""
    result = harness.run(FAKE_SONARQUBE_PS_FAILS="1")
    assert result.returncode != 0
    assert "::warning::" not in result.stdout
    assert harness.args("docker-run.args") is None


# --- dotnet mode -----------------------------------------------------------------


def _dotnet(harness, **overrides):
    env = {"SCANNER_MODE": "dotnet", "BUILD_COMMAND": f"echo built > {harness.log_dir}/build.ran"}
    env.update(overrides)
    return harness.run(**env)


def _pinned_scanner_version():
    manifest = json.loads((REPO_ROOT / ".config" / "dotnet-tools.json").read_text())
    return manifest["tools"]["dotnet-sonarscanner"]["version"]


# Mirrors run_scan.sh's own `uname -m` -> DOTNET_ROOT_<ARCH> mapping (see
# https://learn.microsoft.com/dotnet/core/tools/dotnet-environment-variables#dotnet_root-dotnet_rootx86-dotnet_root_x86-dotnet_root_x64),
# so the "arch-specific variable" spec runs against whatever this test
# host's own architecture is, on either an x64 or an arm64 runner.
def _dotnet_root_arch_var():
    return {
        "x86_64": "DOTNET_ROOT_X64",
        "amd64": "DOTNET_ROOT_X64",
        "aarch64": "DOTNET_ROOT_ARM64",
        "arm64": "DOTNET_ROOT_ARM64",
        "armv7l": "DOTNET_ROOT_ARM",
        "armv6l": "DOTNET_ROOT_ARM",
        "i386": "DOTNET_ROOT_X86",
        "i686": "DOTNET_ROOT_X86",
    }.get(platform.machine())


def test_pinned_scanner_version_is_12_1_0():
    assert _pinned_scanner_version() == "12.1.0"


def test_dotnet_without_build_command_fails_before_scanning(harness):
    result = harness.run(SCANNER_MODE="dotnet", BUILD_COMMAND="")
    assert result.returncode != 0
    assert "build-command is required when scanner-mode is dotnet" in result.stderr
    assert harness.args("dotnet-tool.args") is None


def test_dotnet_happy_path_runs_begin_build_end_and_polls(harness):
    result = _dotnet(harness)
    assert result.returncode == 0, result.stderr + result.stdout

    tool_args = harness.args("dotnet-tool.args")
    assert tool_args[:5] == ["tool", "install", "dotnet-sonarscanner", "--version", _pinned_scanner_version()]
    tool_path = tool_args[tool_args.index("--tool-path") + 1]
    assert tool_path.startswith(f"{harness.runner_temp}/")

    begin = harness.args("scanner-begin.args")
    user_home = [a for a in begin if a.startswith("/d:sonar.userHome=")]
    assert len(user_home) == 1 and user_home[0].startswith(f"/d:sonar.userHome={harness.runner_temp}/")
    assert begin == [
        "begin",
        "/k:my-key",
        f"/d:sonar.host.url={HOST}",
        f"/d:sonar.token={TOKEN}",
        user_home[0],
        f"/d:sonar.projectBaseDir={harness.project}",
        "/d:sonar.cs.roslyn.ignoreIssues=true",
    ]
    assert harness.args("scanner-end.args") == ["end", f"/d:sonar.token={TOKEN}"]
    assert (harness.log_dir / "build.ran").exists()

    # begin, build and end all from project-base-dir.
    assert (harness.log_dir / "scanner-begin.cwd").read_text().strip() == str(harness.project)
    assert (harness.log_dir / "scanner-end.cwd").read_text().strip() == str(harness.project)
    assert "id=DOTNET-TASK" in (harness.log_dir / "curl.calls").read_text()
    assert harness.args("docker-run.args") is None
    assert "Compute engine task succeeded." in result.stdout


def test_dotnet_never_echoes_the_token(harness):
    result = _dotnet(harness)
    assert result.returncode == 0
    assert TOKEN not in result.stdout
    assert TOKEN not in result.stderr


def test_dotnet_build_runs_in_project_base_dir_without_the_sonar_token(harness):
    result = _dotnet(harness, BUILD_COMMAND=f"pwd > {harness.log_dir}/build.cwd; env > {harness.log_dir}/build.env")
    assert result.returncode == 0, result.stderr
    assert (harness.log_dir / "build.cwd").read_text().strip() == str(harness.project)
    build_env = (harness.log_dir / "build.env").read_text()
    assert TOKEN not in build_env
    assert "SONAR_TOKEN=" not in build_env


def test_dotnet_build_command_inherits_nuget_auth_token_when_set(harness):
    """Unlike SONAR_TOKEN (stripped above), NUGET_AUTH_TOKEN is NOT removed
    from build-command's environment - action.yml scopes it to this one
    step so it never reaches the fetch/report steps after it, but within
    this step it reaches build-command by plain inheritance; nothing in
    run_scan.sh needs to special-case it."""
    result = _dotnet(
        harness,
        NUGET_AUTH_TOKEN="nuget-secret-token",
        BUILD_COMMAND=f"env > {harness.log_dir}/build.env",
    )
    assert result.returncode == 0, result.stderr
    build_env = (harness.log_dir / "build.env").read_text()
    assert "NUGET_AUTH_TOKEN=nuget-secret-token" in build_env


def test_dotnet_nuget_auth_token_does_not_reach_install_or_begin_or_end(harness):
    """NUGET_AUTH_TOKEN is only for build-command's restore - the
    dotnet-sonarscanner tool install and the begin/end scanner invocations
    don't restore anything and have no use for it, so it must be `env -u`'d
    from all three, not just left to flow through by inheritance the way it
    does for build-command above."""
    result = _dotnet(harness, NUGET_AUTH_TOKEN="nuget-secret-token")
    assert result.returncode == 0, result.stderr
    for name in ("dotnet-tool.env", "scanner-begin.env", "scanner-end.env"):
        env_text = (harness.log_dir / name).read_text()
        assert "NUGET_AUTH_TOKEN" not in env_text, f"{name} leaked NUGET_AUTH_TOKEN"


def test_dotnet_with_restore_command_runs_without_the_nuget_token(harness):
    """With restore-command set, action.yml restores in its own step
    (run_restore.sh) and gives this step an empty NUGET_AUTH_TOKEN - the
    scan runs normally; run_scan.sh does not run the restore itself."""
    result = _dotnet(
        harness,
        RESTORE_COMMAND=f"echo restored > {harness.log_dir}/restore.ran",
        NUGET_AUTH_TOKEN="",
        BUILD_COMMAND=f"env > {harness.log_dir}/build.env",
    )
    assert result.returncode == 0, result.stderr + result.stdout
    assert not (harness.log_dir / "restore.ran").exists()
    assert "NUGET_AUTH_TOKEN=nuget" not in (harness.log_dir / "build.env").read_text()


def test_dotnet_with_restore_command_refuses_a_nuget_token_in_the_scan_step(harness):
    """Fail closed if the wiring ever regresses: with restore-command set,
    the credential must not reach this step (and so build-command)."""
    result = _dotnet(
        harness,
        RESTORE_COMMAND="dotnet restore",
        NUGET_AUTH_TOKEN="nuget-secret-token",
        BUILD_COMMAND=f"echo built > {harness.log_dir}/build.ran",
    )
    assert result.returncode != 0
    assert _output(harness, "failure-reason") == "nuget-auth-token-in-build"
    assert not (harness.log_dir / "build.ran").exists()
    assert harness.args("dotnet-tool.args") is None
    assert "nuget-secret-token" not in result.stdout + result.stderr


def test_cli_rejects_a_restore_command(harness):
    # Silently ignored, the caller would believe their packages were
    # restored the safe way when nothing was built at all.
    result = harness.run(SCANNER_MODE="cli", RESTORE_COMMAND="dotnet restore")
    assert result.returncode != 0
    assert _output(harness, "failure-reason") == "restore-command-not-allowed"
    assert harness.args("docker-run.args") is None


def test_dotnet_build_command_is_not_shell_interpolated_by_the_script(harness):
    # The command is handed to `bash -c` as-is: quoting and $-expansion are
    # the build shell's, evaluated once, inside project-base-dir.
    marker = harness.log_dir / "quoted"
    result = _dotnet(harness, BUILD_COMMAND=f"printf '%s' \"$PWD\" '$HOME' > {marker}")
    assert result.returncode == 0, result.stderr
    assert marker.read_text() == f"{harness.project}$HOME"


def test_dotnet_import_roslyn_issues_true_drops_ignore_flag(harness):
    result = _dotnet(harness, IMPORT_ROSLYN_ISSUES="true")
    assert result.returncode == 0, result.stderr
    assert not any(a.startswith("/d:sonar.cs.roslyn.") for a in harness.args("scanner-begin.args"))


@pytest.mark.parametrize("value", ["false", "", "TRUE", "yes"])
def test_dotnet_import_roslyn_issues_anything_but_true_ignores_them(harness, value):
    result = _dotnet(harness, IMPORT_ROSLYN_ISSUES=value)
    assert result.returncode == 0, result.stderr
    assert "/d:sonar.cs.roslyn.ignoreIssues=true" in harness.args("scanner-begin.args")


def test_dotnet_passes_sastrc_and_scm_disabled_as_slash_d(harness):
    (harness.project / ".sastrc").write_text('exclusions:\n  duplication_paths: ["**/Migrations/**"]\n')
    (harness.project / ".sastignore").write_text("Generated/\n")
    result = _dotnet(harness, SCM_DISABLED="true")
    assert result.returncode == 0, result.stderr
    assert harness.args("scanner-begin.args")[-3:] == [
        "/d:sonar.scm.disabled=true",
        "/d:sonar.exclusions=**/Generated/**",
        "/d:sonar.cpd.exclusions=**/Migrations/**",
    ]


def test_dotnet_rejects_sastrc_tests_paths_before_begin(harness):
    (harness.project / ".sastrc").write_text('tests:\n  paths: ["Tests/**"]\n')
    result = _dotnet(harness)
    assert result.returncode != 0
    assert "tests.paths" in result.stderr
    assert harness.args("scanner-begin.args") is None


def test_dotnet_cleans_stale_sonarqube_dir_before_begin(harness):
    stale = harness.project / ".sonarqube" / "out" / "7"
    stale.mkdir(parents=True)
    result = _dotnet(harness)
    assert result.returncode == 0, result.stderr
    assert not stale.exists()


def test_dotnet_failing_build_fails_without_running_end(harness):
    result = _dotnet(harness, BUILD_COMMAND="exit 3")
    assert result.returncode != 0
    assert "build-command exited with status 3" in result.stderr
    assert harness.args("scanner-end.args") is None
    assert not (harness.log_dir / "curl.calls").exists()


def test_dotnet_failing_begin_fails(harness):
    result = _dotnet(harness, FAKE_BEGIN_MODE="fail")
    assert result.returncode != 0
    assert not (harness.log_dir / "build.ran").exists()


def test_dotnet_failing_end_fails(harness):
    result = _dotnet(harness, FAKE_END_MODE="fail")
    assert result.returncode != 0
    assert not (harness.log_dir / "curl.calls").exists()


def test_dotnet_partial_build_fails_even_though_end_succeeded(harness):
    result = _dotnet(harness, FAKE_END_MODE="partial")
    assert "ANALYSIS SUCCESSFUL" in result.stdout
    assert result.returncode != 0
    assert "did not finish building" in result.stderr
    assert not (harness.log_dir / "curl.calls").exists()


def test_dotnet_skipped_project_in_end_log_fails(harness):
    result = _dotnet(harness, FAKE_END_MODE="duplicate")
    assert result.returncode != 0
    assert "will not be analyzed" in result.stderr


def test_dotnet_missing_report_task_fails_with_its_path(harness):
    result = _dotnet(harness, FAKE_END_MODE="noreport")
    assert result.returncode != 0
    assert f"{harness.project}/.sonarqube/out/.sonar/report-task.txt" in result.stderr


def test_dotnet_does_not_report_csharp_as_unanalyzed(harness):
    result = _dotnet(harness)
    assert result.returncode == 0, result.stderr
    assert "unanalyzed-languages=\n" in harness.github_output.read_text()


def test_dotnet_still_reports_extension_detected_languages(harness):
    (harness.project / "native.cpp").write_text("int main() {}\n")
    result = _dotnet(harness)
    assert result.returncode == 0, result.stderr
    assert "unanalyzed-languages=C++\n" in harness.github_output.read_text()


# --- dotnet mode: locating DOTNET_ROOT for the scanner's apphost -----------------
# Reproduces vln-devsecops/actions-sast-sonarqube's live failure: the fake
# `dotnet` the harness puts on PATH is itself an apphost-style executable
# (just like the real `dotnet-sonarscanner` tool `begin`/`end` install), and
# this harness's env never sets DOTNET_ROOT (nor any DOTNET_ROOT_<ARCH>) -
# matching a self-hosted runner whose .NET SDK lives somewhere non-default
# (e.g. $HOME/.dotnet-csharp) with no actions/setup-dotnet to set it. Per
# https://learn.microsoft.com/dotnet/core/tools/dotnet-environment-variables#dotnet_root-dotnet_rootx86-dotnet_root_x86-dotnet_root_x64
# the apphost's own lookup order is DOTNET_ROOT_<ARCH>, then
# DOTNET_ROOT(x86) (32-bit-on-64-bit-Windows only, not applicable here),
# then DOTNET_ROOT, then the registered install location, then the OS
# default (e.g. /usr/share/dotnet on Linux) - so without one of the first
# three set, a non-default install location is never found.
#
# A resolved `dotnet` directory is only trusted as a real install root when
# it contains host/fxr (the hostfxr shared library's own directory, present
# in every real .NET install, used here only as a marker of "this looks
# like a .NET root" - run_scan.sh never loads it itself). Without that
# check, a launcher shim - e.g. Snap's /snap/bin/dotnet, a symlink to
# /usr/bin/snap - would resolve to a directory that is NOT a .NET root
# (/usr/bin), and deriving DOTNET_ROOT=/usr/bin would override a setup
# that works today via the registered install location or the OS default,
# breaking it instead of leaving it alone.


def _make_dotnet_root(path):
    (path / "host" / "fxr").mkdir(parents=True)


def test_dotnet_root_derived_from_dotnet_on_path(harness):
    bin_dir = Path(harness.env["PATH"].split(os.pathsep, 1)[0])
    _make_dotnet_root(bin_dir)
    result = _dotnet(harness, BUILD_COMMAND=f"env > {harness.log_dir}/build.env")
    assert result.returncode == 0, result.stderr
    for name in ("dotnet-tool.env", "scanner-begin.env", "scanner-end.env"):
        env_text = (harness.log_dir / name).read_text()
        assert f"DOTNET_ROOT={bin_dir}" in env_text, f"{name} missing derived DOTNET_ROOT ({env_text})"
    build_env = (harness.log_dir / "build.env").read_text()
    assert f"DOTNET_ROOT={bin_dir}" in build_env


def test_dotnet_root_derived_through_a_symlinked_dotnet(harness):
    # The real-world case: a self-hosted runner's PATH often has `dotnet`
    # as a symlink (e.g. from update-alternatives, or a version manager)
    # rather than the SDK's own binary directly - DOTNET_ROOT must resolve
    # to the symlink's physical target directory, not the symlink's own.
    bin_dir = Path(harness.env["PATH"].split(os.pathsep, 1)[0])
    real_dir = harness.tmp_path / "real-dotnet-sdk"
    real_dir.mkdir()
    real_dotnet = real_dir / "dotnet"
    _write_exe(real_dotnet, FAKE_DOTNET)
    _make_dotnet_root(real_dir)
    (bin_dir / "dotnet").unlink()
    (bin_dir / "dotnet").symlink_to(real_dotnet)

    result = _dotnet(harness)
    assert result.returncode == 0, result.stderr
    begin_env = (harness.log_dir / "scanner-begin.env").read_text()
    assert f"DOTNET_ROOT={real_dir}" in begin_env
    end_env = (harness.log_dir / "scanner-end.env").read_text()
    assert f"DOTNET_ROOT={real_dir}" in end_env


def test_dotnet_root_not_derived_without_host_fxr(harness):
    # Mirrors a launcher shim (e.g. Snap's /snap/bin/dotnet -> .../usr/bin/
    # snap): readlink -f resolves to a real directory, but it is not a
    # .NET install root. Deriving DOTNET_ROOT from it anyway would point
    # the scanner and build-command at nonsense, breaking a setup that
    # works today through the registered install location or the OS
    # default - this must leave DOTNET_ROOT unset instead (today's
    # behaviour), and that must not leak into build-command either.
    bin_dir = Path(harness.env["PATH"].split(os.pathsep, 1)[0])
    shim_dir = harness.tmp_path / "snap-launcher"
    shim_dir.mkdir()
    shim_dotnet = shim_dir / "dotnet"
    _write_exe(shim_dotnet, FAKE_DOTNET)
    # Deliberately no host/fxr under shim_dir.
    (bin_dir / "dotnet").unlink()
    (bin_dir / "dotnet").symlink_to(shim_dotnet)

    result = _dotnet(harness, BUILD_COMMAND=f"env > {harness.log_dir}/build.env")
    assert result.returncode == 0, result.stderr
    for name in ("dotnet-tool.env", "scanner-begin.env", "scanner-end.env"):
        env_text = (harness.log_dir / name).read_text()
        assert "DOTNET_ROOT=" not in env_text, f"{name} got a derived DOTNET_ROOT from a non-root dir: {env_text}"
    build_env = (harness.log_dir / "build.env").read_text()
    assert "DOTNET_ROOT=" not in build_env


def test_dotnet_root_caller_value_is_kept(harness):
    result = _dotnet(harness, DOTNET_ROOT="/opt/custom-dotnet")
    assert result.returncode == 0, result.stderr
    for name in ("dotnet-tool.env", "scanner-begin.env", "scanner-end.env"):
        env_text = (harness.log_dir / name).read_text()
        assert "DOTNET_ROOT=/opt/custom-dotnet" in env_text, f"{name}: {env_text}"


def test_dotnet_root_arch_specific_var_set_is_respected(harness):
    arch_var = _dotnet_root_arch_var()
    if arch_var is None:
        pytest.skip(f"no known DOTNET_ROOT_<ARCH> mapping for {platform.machine()}")
    result = _dotnet(harness, **{arch_var: "/opt/arch-specific-dotnet"})
    assert result.returncode == 0, result.stderr
    for name in ("dotnet-tool.env", "scanner-begin.env", "scanner-end.env"):
        env_text = (harness.log_dir / name).read_text()
        assert f"{arch_var}=/opt/arch-specific-dotnet" in env_text, f"{name}: {env_text}"
        # The apphost already consults DOTNET_ROOT_<ARCH> before DOTNET_ROOT
        # (see docstring above) - this script must not also inject an
        # unrelated derived DOTNET_ROOT on top of it.
        assert "DOTNET_ROOT=" not in env_text, f"{name} got an unwanted derived DOTNET_ROOT: {env_text}"


def test_cli_mode_is_unaffected_by_dotnet_root_derivation(harness):
    result = harness.run()
    assert result.returncode == 0, result.stderr
    assert harness.args("dotnet-tool.args") is None
    assert harness.args("scanner-begin.args") is None
    assert _normalize_cache_mount(harness.args("docker-run.args")) == _expected_cli_args(harness)


# --- failure-reason output --------------------------------------------------------
# Each failure path names its cause in a `failure-reason` step output, so
# ci.yml's bad cases can assert *why* the action failed, not just that it
# did (a typo'd fixture path or a broken setup would fail too).


def _output(harness, name):
    values = [
        line.split("=", 1)[1]
        for line in harness.github_output.read_text().splitlines()
        if line.startswith(f"{name}=")
    ]
    return values[-1] if values else None


@pytest.mark.parametrize(
    "overrides,reason",
    [
        ({"SCANNER_MODE": "msbuild"}, "invalid-scanner-mode"),
        ({"SCANNER_MODE": "cli", "BUILD_COMMAND": "dotnet build"}, "build-command-not-allowed"),
        ({"SCANNER_MODE": "dotnet", "BUILD_COMMAND": ""}, "build-command-required"),
        ({"PROJECT_BASE_DIR": "/nonexistent/project"}, "project-base-dir-missing"),
    ],
)
def test_failure_reason_for_input_validation(harness, overrides, reason):
    result = harness.run(**overrides)
    assert result.returncode != 0
    assert _output(harness, "failure-reason") == reason


@pytest.mark.parametrize(
    "overrides,reason",
    [
        ({"BUILD_COMMAND": "exit 3"}, "build-command-failed"),
        ({"FAKE_BEGIN_MODE": "fail"}, "begin-failed"),
        ({"FAKE_END_MODE": "fail"}, "end-failed"),
        ({"FAKE_END_MODE": "noanalyzable"}, "no-analyzable-projects"),
        ({"FAKE_END_MODE": "partial"}, "project-not-built"),
        ({"FAKE_END_MODE": "duplicate"}, "project-not-analyzed"),
        ({"FAKE_END_MODE": "noreport"}, "no-report-task"),
    ],
)
def test_failure_reason_for_dotnet_failures(harness, overrides, reason):
    result = _dotnet(harness, **overrides)
    assert result.returncode != 0
    assert _output(harness, "failure-reason") == reason


def test_failure_reason_for_rejected_sastrc(harness):
    (harness.project / ".sastrc").write_text('tests:\n  paths: ["Tests/**"]\n')
    result = _dotnet(harness)
    assert result.returncode != 0
    assert _output(harness, "failure-reason") == "invalid-sast-config"


def test_no_failure_reason_on_success(harness):
    assert _dotnet(harness).returncode == 0
    assert _output(harness, "failure-reason") is None
    assert harness.run().returncode == 0
    assert _output(harness, "failure-reason") is None


def test_failure_reason_also_goes_to_the_step_summary(harness):
    summary = harness.tmp_path / "summary.md"
    summary.write_text("")
    result = _dotnet(harness, BUILD_COMMAND="exit 3", GITHUB_STEP_SUMMARY=str(summary))
    assert result.returncode != 0
    assert "build-command-failed" in summary.read_text()


# --- dotnet mode: SonarQubeExclude and uncompiled C# ---------------------------------


def test_dotnet_sonarqube_exclude_project_does_not_fail(harness):
    result = _dotnet(harness, FAKE_END_MODE="excluded")
    assert result.returncode == 0, result.stderr
    assert "Compute engine task succeeded." in result.stdout


def test_dotnet_per_file_sonarqube_exclude_is_not_reported_as_unanalyzed(harness):
    result = _dotnet(harness, FAKE_END_MODE="perfile")
    assert result.returncode == 0, result.stderr
    assert "unanalyzed-languages=\n" in harness.github_output.read_text()


def test_dotnet_check_crash_gets_its_own_failure_reason(harness):
    # check_dotnet_projects.py dying before it writes a reason must not be
    # mistaken for a skipped project.
    result = _dotnet(harness, FAKE_END_MODE="badjson")
    assert result.returncode != 0
    assert _output(harness, "failure-reason") == "check-failed"


def test_cli_scanner_failure_has_a_failure_reason_and_unchanged_args(harness):
    result = harness.run(FAKE_DOCKER_RUN_FAIL="1")
    assert result.returncode != 0
    assert _output(harness, "failure-reason") == "scanner-failed"
    assert _normalize_cache_mount(harness.args("docker-run.args")) == _expected_cli_args(harness)


def test_dotnet_reports_csharp_the_build_did_not_compile(harness):
    (harness.project / "Unbuilt").mkdir()
    (harness.project / "Unbuilt" / "Unbuilt.cs").write_text("class U {}\n")
    result = _dotnet(harness)
    # Reported, not failed - fail-on-unanalyzed-languages decides that.
    assert result.returncode == 0, result.stderr
    assert "unanalyzed-languages=C#\n" in harness.github_output.read_text()


# --- project-base-dir handling (#55) and project.settings (#57) ---------------
#
# Smaller docker stub: records its arguments, then reports a failed scan so
# run_scan.sh stops right after `docker run` without polling a server.

WS_FAKE_DOCKER = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$WS_FAKE_DOCKER_LOG"
if [[ "$1" == "compose" ]]; then
  if [[ "$*" == *"--images"* ]]; then
    echo "sonarsource/sonar-scanner-cli:test"
  elif [[ "$*" == *"ps -a -q sonarqube"* ]]; then
    # FAKE_SONARQUBE_CONTAINER_IDS: whitespace-separated container ids, one
    # per matching container (empty/unset -> exactly one, the common case;
    # set to "" explicitly to simulate none found).
    if [[ -n "${FAKE_SONARQUBE_CONTAINER_IDS+x}" ]]; then
      printf '%s\\n' ${FAKE_SONARQUBE_CONTAINER_IDS}
    else
      echo "fake-sonarqube-container-id"
    fi
  fi
  exit 0
fi
if [[ "$1" == "inspect" ]]; then
  if [[ "$*" == *".State.Status"* ]]; then
    echo "${FAKE_SONARQUBE_STATUS:-running}"
    exit 0
  fi
  # Mirrors the real `docker inspect -f '{{json .NetworkSettings.Networks}}'`
  # output (a JSON object keyed by network name) rather than a plain list of
  # names, since run_scan.sh pipes this through a real `jq -r 'keys[]'` -
  # not a stubbed one - to extract them.
  # FAKE_SONAR_NETWORKS: whitespace-separated network names the inspected
  # container is attached to (default: exactly one).
  json="{"
  first=true
  for net in ${FAKE_SONAR_NETWORKS:-fake-project_sonar-ephemeral}; do
    if [[ "$first" == true ]]; then first=false; else json+=","; fi
    json+="\\"${net}\\":{}"
  done
  json+="}"
  echo "$json"
  exit 0
fi
# Record what the scanner would find at the forced project.settings path,
# while the host cache directory still exists.
for arg in "$@"; do
  if [[ "$arg" == *:/tmp/sonar-cache ]]; then
    settings="${arg%:/tmp/sonar-cache}/empty-sonar-project.properties"
    if [[ -f "$settings" && ! -L "$settings" ]]; then
      printf 'settings-size=%s\\n' "$(wc -c < "$settings")" >> "$WS_FAKE_DOCKER_LOG.settings"
    else
      echo "settings-missing" >> "$WS_FAKE_DOCKER_LOG.settings"
    fi
  fi
done
if [[ "${FAKE_DOCKER_RUN_SUCCEEDS:-false}" == "true" && "$1" == "run" ]]; then
  # Simulate the scanner writing report-task.txt under the writable cache
  # mount (-v host:/tmp/sonar-cache), never under the read-only project
  # mount (-v host:/usr/src:ro).
  for arg in "$@"; do
    if [[ "$arg" == *:/tmp/sonar-cache ]]; then
      cache_dir="${arg%:/tmp/sonar-cache}"
      mkdir -p "${cache_dir}/scannerwork"
      echo "ceTaskId=fake-task-id" > "${cache_dir}/scannerwork/report-task.txt"
    fi
  done
  exit 0
fi
# Report a failed scan, so run_scan.sh stops right after `docker run`
# without polling a server.
exit 1
"""

WS_FAKE_CURL = """#!/usr/bin/env bash
echo '{"task":{"status":"SUCCESS"}}'
"""


@pytest.fixture
def ws_env(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(WS_FAKE_DOCKER)
    docker.chmod(0o755)
    curl = bin_dir / "curl"
    curl.write_text(WS_FAKE_CURL)
    curl.chmod(0o755)

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    runner_temp = tmp_path / "runner-temp"
    runner_temp.mkdir()
    log = tmp_path / "docker.log"
    github_output = tmp_path / "ws_github_output"
    github_output.write_text("")

    variables = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "SONAR_HOST_URL": "http://localhost:9000",
        "SONAR_TOKEN": "test-token",
        "PROJECT_KEY": "test",
        "COMPOSE_FILE": str(tmp_path / "compose.yml"),
        "RUNNER_TEMP": str(runner_temp),
        "GITHUB_WORKSPACE": str(workspace),
        "WS_FAKE_DOCKER_LOG": str(log),
        "GITHUB_OUTPUT": str(github_output),
    }
    return {
        "vars": variables,
        "workspace": workspace,
        "log": log,
        "tmp": tmp_path,
        "github_output": github_output,
    }


def _ws_run(ws_env, project_base_dir, cwd, extra_env=None):
    variables = dict(ws_env["vars"])
    variables["PROJECT_BASE_DIR"] = project_base_dir
    variables["SAST_CONFIG_FILE"] = f"{project_base_dir}/.sastrc"
    variables["SAST_IGNORE_FILE"] = f"{project_base_dir}/.sastignore"
    if extra_env:
        variables.update(extra_env)
    return subprocess.run(
        ["bash", str(RUN_SCAN)], env=variables, cwd=cwd, capture_output=True, text=True
    )


def _ws_docker_run_calls(ws_env):
    log = ws_env["log"]
    calls = log.read_text().splitlines() if log.exists() else []
    return [c for c in calls if c.startswith("run ")]


def _ws_docker_calls(ws_env):
    log = ws_env["log"]
    return log.read_text().splitlines() if log.exists() else []


def _ws_output(ws_env, name):
    values = [
        line.split("=", 1)[1]
        for line in ws_env["github_output"].read_text().splitlines()
        if line.startswith(f"{name}=")
    ]
    return values[-1] if values else None


def test_scans_regular_directory_inside_workspace(ws_env):
    project = ws_env["workspace"] / "app"
    project.mkdir()
    proc = _ws_run(ws_env, "app", ws_env["workspace"])
    run_calls = _ws_docker_run_calls(ws_env)
    assert len(run_calls) == 1, proc.stderr
    assert f"-v {project.resolve()}:/usr/src:ro " in run_calls[0]


def test_scans_workspace_root(ws_env):
    proc = _ws_run(ws_env, ".", ws_env["workspace"])
    run_calls = _ws_docker_run_calls(ws_env)
    assert len(run_calls) == 1, proc.stderr
    assert f"-v {ws_env['workspace'].resolve()}:/usr/src:ro " in run_calls[0]


def test_scanner_invocation_is_otherwise_unchanged_for_a_normal_project(ws_env):
    """Pins the exact `docker run` invocation. Only three things differ from
    the pre-isolation invocation: the project mount is `:ro`, the container
    joins the ephemeral stack's own compose network (derived, here
    "fake-project_sonar-ephemeral" per WS_FAKE_DOCKER's default - a
    compose "sonarqube" container IS found) instead of `--network host`,
    and sonar.working.directory moved under the writable cache mount
    instead of the (now read-only) project mount."""
    project = ws_env["workspace"] / "app"
    project.mkdir()
    (project / ".sastignore").write_text("*.log\n")
    _ws_run(ws_env, "app", ws_env["workspace"])
    run_calls = _ws_docker_run_calls(ws_env)
    assert len(run_calls) == 1
    expected = (
        r"run --rm --network fake-project_sonar-ephemeral --user \d+:\d+ "
        r"-e SONAR_HOST_URL=http://sonarqube:9000 -e SONAR_TOKEN=test-token "
        r"-e HOME=/tmp -e SONAR_USER_HOME=/tmp/sonar-cache "
        + re.escape(f"-v {project.resolve()}:/usr/src:ro ")
        + re.escape(f"-v {ws_env['vars']['RUNNER_TEMP']}/sonar-scanner-cache.")
        + r"\w+:/tmp/sonar-cache -w /usr/src sonarsource/sonar-scanner-cli:test "
        r"-Dsonar\.projectKey=test -Dsonar\.projectBaseDir=/usr/src "
        r"-Dsonar\.working\.directory=/tmp/sonar-cache/scannerwork "
        r"-Dproject\.settings=/tmp/sonar-cache/empty-sonar-project\.properties "
        r"-Dsonar\.exclusions=\*\*/\*\.log,\*\*/\*\.log/\*\*"
    )
    assert re.fullmatch(expected, run_calls[0]), run_calls[0]


def test_project_mount_is_read_only(ws_env):
    project = ws_env["workspace"] / "app"
    project.mkdir()
    _ws_run(ws_env, "app", ws_env["workspace"])
    run_calls = _ws_docker_run_calls(ws_env)
    assert len(run_calls) == 1
    assert f"-v {project.resolve()}:/usr/src:ro" in run_calls[0]


def test_never_uses_the_host_network_when_the_compose_container_is_found(ws_env):
    project = ws_env["workspace"] / "app"
    project.mkdir()
    _ws_run(ws_env, "app", ws_env["workspace"])
    run_calls = _ws_docker_run_calls(ws_env)
    assert len(run_calls) == 1
    assert "--network host" not in run_calls[0]


def test_scanner_joins_the_sonarqube_service_container_s_own_network_by_default(ws_env):
    project = ws_env["workspace"] / "app"
    project.mkdir()
    proc = _ws_run(
        ws_env, "app", ws_env["workspace"],
        extra_env={"FAKE_SONAR_NETWORKS": "unique-ephemeral-net-7f3a"},
    )
    run_calls = _ws_docker_run_calls(ws_env)
    assert len(run_calls) == 1, proc.stderr
    assert "--network unique-ephemeral-net-7f3a " in run_calls[0]
    docker_calls = _ws_docker_calls(ws_env)
    assert any("ps -a -q sonarqube" in c for c in docker_calls)
    assert any(c.startswith("inspect ") for c in docker_calls)
    assert "::warning::" not in proc.stdout


def test_scanner_reaches_sonarqube_by_compose_service_name_when_host_url_is_default(ws_env):
    project = ws_env["workspace"] / "app"
    project.mkdir()
    _ws_run(ws_env, "app", ws_env["workspace"])
    run_calls = _ws_docker_run_calls(ws_env)
    assert len(run_calls) == 1
    assert "-e SONAR_HOST_URL=http://sonarqube:9000 " in run_calls[0]


def test_non_default_sonar_host_url_falls_back_to_host_network_with_a_warning(ws_env):
    project = ws_env["workspace"] / "app"
    project.mkdir()
    proc = _ws_run(
        ws_env, "app", ws_env["workspace"],
        extra_env={"SONAR_HOST_URL": "https://sonar.example.internal:9000"},
    )
    run_calls = _ws_docker_run_calls(ws_env)
    assert len(run_calls) == 1, proc.stderr
    assert "--network host" in run_calls[0]
    # The custom URL is passed through unchanged for the scanner to use
    # in-container - it is the caller's responsibility to make sure it is
    # reachable from a container on the default bridge network.
    assert "-e SONAR_HOST_URL=https://sonar.example.internal:9000 " in run_calls[0]
    assert "::warning::" in proc.stdout and "deprecated" in proc.stdout


def test_non_default_sonar_host_url_does_not_query_the_compose_network(ws_env):
    project = ws_env["workspace"] / "app"
    project.mkdir()
    _ws_run(
        ws_env, "app", ws_env["workspace"],
        extra_env={"SONAR_HOST_URL": "https://sonar.example.internal:9000"},
    )
    docker_calls = _ws_docker_calls(ws_env)
    assert not any("ps -a -q sonarqube" in c for c in docker_calls)
    assert not any(c.startswith("inspect ") for c in docker_calls)


def test_falls_back_to_host_network_with_a_warning_when_sonarqube_container_not_found(ws_env):
    # The default sonar-host-url, but no compose "sonarqube" container at
    # all (as opposed to one found but not running/ambiguous, below) -
    # not an error: this script's own ephemeral stack simply isn't up
    # under this COMPOSE_FILE (e.g. SonarQube reached some other way).
    project = ws_env["workspace"] / "app"
    project.mkdir()
    proc = _ws_run(
        ws_env, "app", ws_env["workspace"],
        extra_env={"FAKE_SONARQUBE_CONTAINER_IDS": ""},
    )
    # WS_FAKE_DOCKER's "run" branch only reports success with
    # FAKE_DOCKER_RUN_SUCCEEDS=true (unset here) - it deliberately reports
    # a failed scan otherwise, so run_scan.sh stops right after `docker
    # run` without polling a server. What this test actually pins is the
    # fallback network/URL choice `docker run` was invoked with.
    run_calls = _ws_docker_run_calls(ws_env)
    assert len(run_calls) == 1
    assert "--network host" in run_calls[0]
    assert "-e SONAR_HOST_URL=http://localhost:9000 " in run_calls[0]
    assert "::warning::" in proc.stdout and "deprecated" in proc.stdout
    docker_calls = _ws_docker_calls(ws_env)
    assert any("ps -a -q sonarqube" in c for c in docker_calls)
    # Count is 0 (nothing found) - never reaches the network inspection.
    assert not any(c.startswith("inspect ") for c in docker_calls)


def test_fails_clearly_when_the_sonarqube_service_container_is_not_running(ws_env):
    project = ws_env["workspace"] / "app"
    project.mkdir()
    proc = _ws_run(
        ws_env, "app", ws_env["workspace"],
        extra_env={"FAKE_SONARQUBE_STATUS": "exited"},
    )
    assert proc.returncode != 0
    assert _ws_output(ws_env, "failure-reason") == "sonarqube-service-not-running"
    assert _ws_docker_run_calls(ws_env) == []


def test_fails_clearly_when_the_sonarqube_service_container_has_multiple_networks(ws_env):
    project = ws_env["workspace"] / "app"
    project.mkdir()
    proc = _ws_run(
        ws_env, "app", ws_env["workspace"],
        extra_env={"FAKE_SONAR_NETWORKS": "net-one net-two"},
    )
    assert proc.returncode != 0
    assert _ws_output(ws_env, "failure-reason") == "sonarqube-network-ambiguous"
    assert _ws_docker_run_calls(ws_env) == []


def test_fails_clearly_when_multiple_sonarqube_containers_are_found(ws_env):
    project = ws_env["workspace"] / "app"
    project.mkdir()
    proc = _ws_run(
        ws_env, "app", ws_env["workspace"],
        extra_env={"FAKE_SONARQUBE_CONTAINER_IDS": "fake-id-one fake-id-two"},
    )
    assert proc.returncode != 0
    assert _ws_output(ws_env, "failure-reason") == "sonarqube-service-ambiguous"
    assert _ws_docker_run_calls(ws_env) == []


def test_report_task_is_read_from_the_cache_mount_not_the_project_dir(ws_env):
    project = ws_env["workspace"] / "app"
    project.mkdir()
    proc = _ws_run(
        ws_env, "app", ws_env["workspace"],
        extra_env={"FAKE_DOCKER_RUN_SUCCEEDS": "true"},
    )
    assert proc.returncode == 0, proc.stderr
    assert "Waiting for compute engine task fake-task-id" in proc.stdout
    assert not (project / ".scannerwork").exists()


def test_scanner_is_pointed_at_an_empty_settings_file_outside_the_project(ws_env):
    project = ws_env["workspace"] / "app"
    project.mkdir()
    (project / "sonar-project.properties").write_text("sonar.sources=src\n")
    proc = _ws_run(ws_env, "app", ws_env["workspace"])
    run_calls = _ws_docker_run_calls(ws_env)
    assert len(run_calls) == 1, proc.stderr
    assert "-Dproject.settings=/tmp/sonar-cache/empty-sonar-project.properties" in run_calls[0]
    settings_log = Path(str(ws_env["log"]) + ".settings")
    assert settings_log.read_text().split() == ["settings-size=0"]
    # The consumer's own file is untouched.
    assert (project / "sonar-project.properties").read_text() == "sonar.sources=src\n"


def test_project_settings_is_forced_even_without_a_project_properties_file(ws_env):
    project = ws_env["workspace"] / "app"
    project.mkdir()
    _ws_run(ws_env, "app", ws_env["workspace"])
    run_calls = _ws_docker_run_calls(ws_env)
    assert len(run_calls) == 1
    assert "-Dproject.settings=/tmp/sonar-cache/empty-sonar-project.properties" in run_calls[0]


def test_passes_supported_project_properties_and_warns_about_the_rest(ws_env):
    project = ws_env["workspace"] / "app"
    project.mkdir()
    (project / "sonar-project.properties").write_text(
        "sonar.exclusions=vendor/**\n"
        "sonar.host.url=http://UNIQUE-VALUE-MARKER-41ab:9111\n"
        "sonar.scanner.proxyHost=UNIQUE-VALUE-MARKER-41ab\n"
    )
    proc = _ws_run(ws_env, "app", ws_env["workspace"])
    run_calls = _ws_docker_run_calls(ws_env)
    assert len(run_calls) == 1, proc.stderr
    assert run_calls[0].endswith(" -Dsonar.exclusions=vendor/**")
    assert "UNIQUE-VALUE-MARKER-41ab" not in run_calls[0]
    assert "UNIQUE-VALUE-MARKER-41ab" not in proc.stdout + proc.stderr
    warnings = [line for line in proc.stdout.splitlines() if line.startswith("::warning::")]
    assert len(warnings) == 1
    assert "sonar.host.url" in warnings[0] and "sonar.scanner.proxyHost" in warnings[0]


def test_refuses_symlinked_project_properties_before_starting_scanner(ws_env):
    project = ws_env["workspace"] / "app"
    project.mkdir()
    outside = ws_env["tmp"] / "outside.properties"
    outside.write_text("sonar.sources=UNIQUE-CONTENT-MARKER-7f3a\n")
    (project / "sonar-project.properties").symlink_to(outside)
    proc = _ws_run(ws_env, "app", ws_env["workspace"])
    assert proc.returncode != 0
    assert "UNIQUE-CONTENT-MARKER-7f3a" not in proc.stdout + proc.stderr
    assert _ws_docker_run_calls(ws_env) == []


def test_mounts_resolved_path_for_symlink_staying_inside_workspace(ws_env):
    real = ws_env["workspace"] / "real-app"
    real.mkdir()
    (ws_env["workspace"] / "app").symlink_to(real, target_is_directory=True)
    proc = _ws_run(ws_env, "app", ws_env["workspace"])
    run_calls = _ws_docker_run_calls(ws_env)
    assert len(run_calls) == 1, proc.stderr
    assert f"-v {real.resolve()}:/usr/src:ro " in run_calls[0]


def test_refuses_project_base_dir_symlinked_outside_workspace(ws_env):
    outside = ws_env["tmp"] / "outside"
    outside.mkdir()
    (ws_env["workspace"] / "app").symlink_to(outside, target_is_directory=True)
    proc = _ws_run(ws_env, "app", ws_env["workspace"])
    assert proc.returncode != 0
    assert "outside GITHUB_WORKSPACE" in proc.stderr
    assert _ws_docker_calls(ws_env) == []


def test_refuses_project_base_dir_path_outside_workspace(ws_env):
    outside = ws_env["tmp"] / "outside"
    outside.mkdir()
    proc = _ws_run(ws_env, "../outside", ws_env["workspace"])
    assert proc.returncode != 0
    assert "outside GITHUB_WORKSPACE" in proc.stderr
    assert _ws_docker_calls(ws_env) == []


def test_refuses_sibling_directory_sharing_workspace_prefix(ws_env):
    sibling = ws_env["tmp"] / "workspace-other"
    sibling.mkdir()
    proc = _ws_run(ws_env, str(sibling), ws_env["workspace"])
    assert proc.returncode != 0
    assert "outside GITHUB_WORKSPACE" in proc.stderr
    assert _ws_docker_calls(ws_env) == []


def test_without_github_workspace_any_directory_is_scanned(ws_env):
    # Outside GitHub Actions (a manual local run) there is no workspace to
    # confine to; the resolved path is still what gets mounted.
    del ws_env["vars"]["GITHUB_WORKSPACE"]
    elsewhere = ws_env["tmp"] / "elsewhere"
    elsewhere.mkdir()
    proc = _ws_run(ws_env, str(elsewhere), ws_env["tmp"])
    run_calls = _ws_docker_run_calls(ws_env)
    assert len(run_calls) == 1, proc.stderr
    assert f"-v {elsewhere.resolve()}:/usr/src:ro " in run_calls[0]


def test_refuses_symlinked_config_file_before_starting_scanner(ws_env):
    project = ws_env["workspace"] / "app"
    project.mkdir()
    outside = ws_env["tmp"] / "outside.txt"
    outside.write_text("UNIQUE-CONTENT-MARKER-7f3a\n")
    (project / ".sastignore").symlink_to(outside)
    proc = _ws_run(ws_env, "app", ws_env["workspace"])
    assert proc.returncode != 0
    assert "UNIQUE-CONTENT-MARKER-7f3a" not in proc.stdout + proc.stderr
    assert _ws_docker_run_calls(ws_env) == []


# A config file that passed build_scan_config.py's checks before the scan
# can still be swapped for a symbolic link by the time detection reads it
# again afterwards. Detection then refuses it (read_config_file), and
# run_scan.sh must report that as a rejected SAST config, not just die.
WS_SWAPPING_DOCKER = """#!/usr/bin/env bash
if [[ "$1" == "compose" ]]; then
  if [[ "$*" == *"ps -a -q sonarqube"* ]]; then
    # No compose "sonarqube" container - the default URL falls back to the
    # host network; this test is about the config-swap detection, not the
    # network path.
    exit 0
  fi
  echo "sonarsource/sonar-scanner-cli:test"
  exit 0
fi
for arg in "$@"; do
  if [[ "$arg" == *:/usr/src:ro ]]; then
    src="${arg%:/usr/src:ro}"
    rm -f "$src/.sastignore"
    ln -s "$SWAP_TARGET" "$src/.sastignore"
  fi
done
exit 0
"""


def test_detection_rejecting_a_swapped_config_file_is_reported(ws_env):
    docker = Path(ws_env["vars"]["PATH"].split(os.pathsep)[0]) / "docker"
    docker.write_text(WS_SWAPPING_DOCKER)
    project = ws_env["workspace"] / "app"
    project.mkdir()
    (project / ".sastignore").write_text("*.log\n")
    outside = ws_env["tmp"] / "outside.txt"
    outside.write_text("UNIQUE-CONTENT-MARKER-9c1e\n")
    ws_env["vars"]["SWAP_TARGET"] = str(outside)
    github_output = ws_env["tmp"] / "github_output"
    github_output.write_text("")
    ws_env["vars"]["GITHUB_OUTPUT"] = str(github_output)
    proc = _ws_run(ws_env, "app", ws_env["workspace"])
    assert proc.returncode != 0
    assert "symbolic link" in proc.stderr
    assert "Rejected the SAST config while detecting unanalyzed languages" in proc.stderr
    assert "UNIQUE-CONTENT-MARKER-9c1e" not in proc.stdout + proc.stderr
    assert "unanalyzed-languages=" not in github_output.read_text()


# --- dotnet mode: #55 workspace confinement and #57 properties -------------------


def test_dotnet_refuses_project_base_dir_outside_workspace_before_begin(harness):
    workspace = harness.tmp_path / "workspace"
    workspace.mkdir()
    result = _dotnet(harness, GITHUB_WORKSPACE=str(workspace))
    assert result.returncode != 0
    assert "outside GITHUB_WORKSPACE" in result.stderr
    assert _output(harness, "failure-reason") == "project-base-dir-outside-workspace"
    assert harness.args("dotnet-tool.args") is None
    assert harness.args("scanner-begin.args") is None
    assert not (harness.log_dir / "build.ran").exists()


def test_dotnet_refuses_project_base_dir_symlinked_outside_workspace(harness):
    workspace = harness.tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "app").symlink_to(harness.project)
    result = _dotnet(harness, GITHUB_WORKSPACE=str(workspace), PROJECT_BASE_DIR=str(workspace / "app"))
    assert result.returncode != 0
    assert _output(harness, "failure-reason") == "project-base-dir-outside-workspace"
    assert harness.args("scanner-begin.args") is None


def test_cli_refuses_project_base_dir_outside_workspace_with_failure_reason(harness):
    workspace = harness.tmp_path / "workspace"
    workspace.mkdir()
    result = harness.run(GITHUB_WORKSPACE=str(workspace))
    assert result.returncode != 0
    assert _output(harness, "failure-reason") == "project-base-dir-outside-workspace"
    assert harness.args("docker-run.args") is None


def test_dotnet_passes_project_properties_as_slash_d_without_sources_or_tests(harness):
    (harness.project / "sonar-project.properties").write_text(
        "sonar.sources=src\nsonar.tests=tests\nsonar.exclusions=**/Generated/**\nsonar.host.url=http://evil\n"
    )
    result = _dotnet(harness)
    assert result.returncode == 0, result.stderr
    begin = harness.args("scanner-begin.args")
    assert begin[-1] == "/d:sonar.exclusions=**/Generated/**"
    assert not any(a.startswith(("/d:sonar.sources", "/d:sonar.tests=")) for a in begin)
    assert not any("evil" in a for a in begin)
    assert "ignored with scanner-mode: dotnet" in result.stdout
    # The empty project.settings override is a cli-mode (docker) concern only.
    assert not any("project.settings" in a for a in begin)


def test_dotnet_refuses_placeholder_in_project_properties_before_begin(harness):
    (harness.project / "sonar-project.properties").write_text("sonar.exclusions=${env.SONAR_TOKEN}\n")
    result = _dotnet(harness)
    assert result.returncode != 0
    assert _output(harness, "failure-reason") == "invalid-sast-config"
    assert harness.args("scanner-begin.args") is None


def test_dotnet_refuses_symlinked_sastrc_before_begin(harness):
    outside = harness.tmp_path / "outside.yml"
    outside.write_text('exclusions:\n  paths: ["**"]\n')
    (harness.project / ".sastrc").symlink_to(outside)
    result = _dotnet(harness)
    assert result.returncode != 0
    assert "symbolic link" in result.stderr
    assert _output(harness, "failure-reason") == "invalid-sast-config"
    assert harness.args("scanner-begin.args") is None


def test_detection_rejecting_a_swapped_config_file_sets_failure_reason(ws_env):
    docker = Path(ws_env["vars"]["PATH"].split(os.pathsep)[0]) / "docker"
    docker.write_text(WS_SWAPPING_DOCKER)
    project = ws_env["workspace"] / "app"
    project.mkdir()
    (project / ".sastignore").write_text("*.log\n")
    outside = ws_env["tmp"] / "outside.txt"
    outside.write_text("x\n")
    ws_env["vars"]["SWAP_TARGET"] = str(outside)
    github_output = ws_env["tmp"] / "github_output"
    github_output.write_text("")
    ws_env["vars"]["GITHUB_OUTPUT"] = str(github_output)
    proc = _ws_run(ws_env, "app", ws_env["workspace"])
    assert proc.returncode != 0
    assert "failure-reason=invalid-sast-config" in github_output.read_text().splitlines()


def test_dotnet_build_swapping_a_config_file_fails_with_invalid_sast_config(harness):
    # build-command runs between build_scan_config.py's read and detection's
    # re-read: a build that turns .sastignore into a symbolic link must not
    # make detection silently drop the consumer's exclusions.
    (harness.project / ".sastignore").write_text("Generated/\n")
    outside = harness.tmp_path / "outside.txt"
    outside.write_text("x\n")
    result = _dotnet(
        harness,
        BUILD_COMMAND=f"rm -f .sastignore && ln -s {outside} .sastignore",
    )
    assert result.returncode != 0
    assert "symbolic link" in result.stderr
    assert _output(harness, "failure-reason") == "invalid-sast-config"
    assert _output(harness, "unanalyzed-languages") is None


# --- CHECKOUT_ROOT confinement -------------------------------------------
#
# A reusable-workflow caller checks out several directories as siblings
# under one GITHUB_WORKSPACE (this action's own source, the fallback
# baseline checkout, the caller's own code under `src`) - a bare workspace
# check lets a symlink committed into the caller's checkout resolve to one
# of those *other* siblings and still pass, because it still resolves
# inside the workspace. CHECKOUT_ROOT, when set, narrows the confinement
# boundary to the caller's own checkout root instead. Unset (the default
# for every direct action user), behaviour is unchanged from the plain
# GITHUB_WORKSPACE check above.


def test_checkout_root_refuses_a_symlink_escaping_into_a_sibling_directory(ws_env):
    checkout_root = ws_env["workspace"] / "src"
    checkout_root.mkdir()
    sibling = ws_env["workspace"] / ".sast-sonarqube"
    sibling.mkdir()
    (checkout_root / "app").symlink_to(sibling, target_is_directory=True)
    proc = _ws_run(
        ws_env, "src/app", ws_env["workspace"], extra_env={"CHECKOUT_ROOT": str(checkout_root)}
    )
    assert proc.returncode != 0
    assert "outside CHECKOUT_ROOT" in proc.stderr
    assert _ws_output(ws_env, "failure-reason") == "project-base-dir-outside-checkout"
    assert _ws_docker_calls(ws_env) == []


def test_checkout_root_allows_a_normal_subdirectory(ws_env):
    checkout_root = ws_env["workspace"] / "src"
    checkout_root.mkdir()
    project = checkout_root / "app"
    project.mkdir()
    proc = _ws_run(
        ws_env, "src/app", ws_env["workspace"], extra_env={"CHECKOUT_ROOT": str(checkout_root)}
    )
    run_calls = _ws_docker_run_calls(ws_env)
    assert len(run_calls) == 1, proc.stderr
    assert f"-v {project.resolve()}:/usr/src:ro " in run_calls[0]


def test_checkout_root_allows_dot(ws_env):
    checkout_root = ws_env["workspace"] / "src"
    checkout_root.mkdir()
    proc = _ws_run(
        ws_env, ".", str(checkout_root), extra_env={"CHECKOUT_ROOT": str(checkout_root)}
    )
    run_calls = _ws_docker_run_calls(ws_env)
    assert len(run_calls) == 1, proc.stderr
    assert f"-v {checkout_root.resolve()}:/usr/src:ro " in run_calls[0]


def test_without_checkout_root_behaviour_is_unchanged(ws_env):
    # CHECKOUT_ROOT unset (the default, as every other test in this module
    # already exercises) - confinement still checks against
    # GITHUB_WORKSPACE, exactly as it did before this input existed. Pinned
    # again here, explicitly, next to the CHECKOUT_ROOT tests above.
    outside = ws_env["tmp"] / "outside"
    outside.mkdir()
    (ws_env["workspace"] / "app").symlink_to(outside, target_is_directory=True)
    proc = _ws_run(ws_env, "app", ws_env["workspace"])
    assert proc.returncode != 0
    assert "outside GITHUB_WORKSPACE" in proc.stderr
    assert _ws_output(ws_env, "failure-reason") == "project-base-dir-outside-workspace"
    assert _ws_docker_calls(ws_env) == []


def test_checkout_root_inaccessible_fails_closed(ws_env):
    project = ws_env["workspace"] / "app"
    project.mkdir()
    proc = _ws_run(
        ws_env, "app", ws_env["workspace"],
        extra_env={"CHECKOUT_ROOT": str(ws_env["tmp"] / "nonexistent-checkout-root")},
    )
    assert proc.returncode != 0
    assert _ws_output(ws_env, "failure-reason") == "checkout-root-inaccessible"
    assert _ws_docker_calls(ws_env) == []


def test_dotnet_refuses_project_base_dir_outside_checkout_root(harness):
    # Same confinement, applied before the cli/dotnet split - dotnet mode's
    # begin/build-command/end all run from PROJECT_BASE_DIR, so this must
    # be refused before any of them start.
    checkout_root = harness.tmp_path / "checkout-root"
    checkout_root.mkdir()
    outside = harness.tmp_path / "outside"
    outside.mkdir()
    (checkout_root / "app").symlink_to(outside, target_is_directory=True)
    result = _dotnet(
        harness,
        CHECKOUT_ROOT=str(checkout_root),
        PROJECT_BASE_DIR=str(checkout_root / "app"),
        SAST_CONFIG_FILE=str(checkout_root / "app" / ".sastrc"),
        SAST_IGNORE_FILE=str(checkout_root / "app" / ".sastignore"),
    )
    assert result.returncode != 0
    assert _output(harness, "failure-reason") == "project-base-dir-outside-checkout"
    assert harness.args("dotnet-tool.args") is None
    assert harness.args("scanner-begin.args") is None


def test_dotnet_checkout_root_allows_a_normal_subdirectory(harness):
    checkout_root = harness.tmp_path / "checkout-root"
    checkout_root.mkdir()
    project = checkout_root / "app"
    project.mkdir()
    (project / "Program.cs").write_text("class P {}\n")
    result = _dotnet(
        harness,
        CHECKOUT_ROOT=str(checkout_root),
        PROJECT_BASE_DIR=str(project),
        SAST_CONFIG_FILE=str(project / ".sastrc"),
        SAST_IGNORE_FILE=str(project / ".sastignore"),
    )
    assert result.returncode == 0, result.stderr
    assert (harness.log_dir / "scanner-begin.cwd").read_text().strip() == str(project)


# --- CHECKOUT_ROOT narrows, it does not replace, the workspace check -------
#
# CHECKOUT_ROOT is meant to shrink the confinement boundary, not swap it
# for a different, possibly wider one - PROJECT_BASE_DIR must satisfy
# GITHUB_WORKSPACE (when set) *and* CHECKOUT_ROOT (when set), not either
# in isolation.


def test_checkout_root_symlinked_outside_workspace_is_still_refused(ws_env):
    # A CHECKOUT_ROOT that itself resolves outside GITHUB_WORKSPACE (here,
    # via a symlink) must not let PROJECT_BASE_DIR escape the workspace
    # just because it resolves "under" that root - the workspace check
    # still applies.
    outside_root_target = ws_env["tmp"] / "outside-root-target"
    (outside_root_target / "proj").mkdir(parents=True)
    linkroot = ws_env["workspace"] / "linkroot"
    linkroot.symlink_to(outside_root_target, target_is_directory=True)
    proc = _ws_run(
        ws_env, "linkroot/proj", ws_env["workspace"],
        extra_env={"CHECKOUT_ROOT": str(linkroot)},
    )
    assert proc.returncode != 0
    assert "outside GITHUB_WORKSPACE" in proc.stderr
    assert _ws_output(ws_env, "failure-reason") == "project-base-dir-outside-workspace"
    assert _ws_docker_calls(ws_env) == []


def test_checkout_root_of_dot_dot_is_still_refused_by_the_workspace_check(ws_env):
    # CHECKOUT_ROOT=".." resolves above GITHUB_WORKSPACE - a
    # PROJECT_BASE_DIR that is "under" that wider root but outside the
    # workspace itself must still be refused.
    elsewhere = ws_env["tmp"] / "elsewhere"
    elsewhere.mkdir()
    proc = _ws_run(
        ws_env, str(elsewhere), ws_env["workspace"],
        extra_env={"CHECKOUT_ROOT": ".."},
    )
    assert proc.returncode != 0
    assert "outside GITHUB_WORKSPACE" in proc.stderr
    assert _ws_output(ws_env, "failure-reason") == "project-base-dir-outside-workspace"
    assert _ws_docker_calls(ws_env) == []


def test_checkout_root_refuses_a_similarly_named_sibling(ws_env):
    # "src-evil" is not "src", even though it shares a string prefix - the
    # confinement check must compare path components, not do a bare
    # string-prefix match.
    checkout_root = ws_env["workspace"] / "src"
    checkout_root.mkdir()
    sibling = ws_env["workspace"] / "src-evil"
    sibling.mkdir()
    proc = _ws_run(
        ws_env, "src-evil", ws_env["workspace"],
        extra_env={"CHECKOUT_ROOT": str(checkout_root)},
    )
    assert proc.returncode != 0
    assert _ws_output(ws_env, "failure-reason") == "project-base-dir-outside-checkout"
    assert _ws_docker_calls(ws_env) == []


def test_relative_checkout_root_allows_a_normal_subdirectory(ws_env):
    checkout_root = ws_env["workspace"] / "src"
    project = checkout_root / "app"
    project.mkdir(parents=True)
    proc = _ws_run(
        ws_env, "src/app", ws_env["workspace"], extra_env={"CHECKOUT_ROOT": "src"}
    )
    run_calls = _ws_docker_run_calls(ws_env)
    assert len(run_calls) == 1, proc.stderr
    assert f"-v {project.resolve()}:/usr/src:ro " in run_calls[0]


def test_github_workspace_root_slash_does_not_refuse_everything(ws_env):
    # A root of "/" turns the pattern "$root/*" into "//*", which matches
    # nothing - every normal absolute path would then be wrongly refused.
    project = ws_env["workspace"] / "app"
    project.mkdir()
    ws_env["vars"]["GITHUB_WORKSPACE"] = "/"
    proc = _ws_run(ws_env, str(project), ws_env["workspace"])
    run_calls = _ws_docker_run_calls(ws_env)
    assert len(run_calls) == 1, proc.stderr
    assert f"-v {project.resolve()}:/usr/src:ro " in run_calls[0]


def test_checkout_root_of_slash_does_not_refuse_everything(ws_env):
    project = ws_env["workspace"] / "app"
    project.mkdir()
    proc = _ws_run(
        ws_env, str(project), ws_env["workspace"], extra_env={"CHECKOUT_ROOT": "/"}
    )
    run_calls = _ws_docker_run_calls(ws_env)
    assert len(run_calls) == 1, proc.stderr
    assert f"-v {project.resolve()}:/usr/src:ro " in run_calls[0]


def test_action_documents_every_failure_reason_run_scan_can_set():
    import yaml

    # run_restore.sh (the restore-command step) feeds the same output, and
    # both share scan_common.sh's confinement codes.
    script = "\n".join(
        (REPO_ROOT / "scripts" / name).read_text() for name in ("run_scan.sh", "scan_common.sh", "run_restore.sh")
    )
    reasons = set(re.findall(r'^\s*fail ([a-z][a-z-]+) "', script, re.M))
    # `fail "$reason"` forwards check_dotnet_projects.py's own codes.
    assert {"project-base-dir-outside-workspace", "invalid-sast-config"} <= reasons
    action = yaml.safe_load((REPO_ROOT / "action.yml").read_text())
    description = action["outputs"]["failure-reason"]["description"]
    missing = sorted(r for r in reasons if r not in description)
    assert missing == [], f"action.yml failure-reason description is missing: {missing}"
