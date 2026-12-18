"""Structural specs for the `restore-command` input (#82).

action.yml: a "Restore dependencies" step runs scripts/run_restore.sh
before "Run SonarQube scan", only in dotnet mode with restore-command set,
and is the only step that gets nuget-auth-token when restore-command is
set. The scan step - which runs build-command, `begin` and `end` - then
gets an empty NUGET_AUTH_TOKEN. Without restore-command nothing changes:
the scan step gets the token as before.

The reusable workflows forward restore-command to every scan they run,
next to build-command.
"""
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
ACTION_YML = ROOT / "action.yml"
WORKFLOWS_DIR = ROOT / ".github" / "workflows"
WORKFLOWS = ["sonar-pr.yml", "sonar-baseline.yml"]


def _action():
    return yaml.safe_load(ACTION_YML.read_text())


def _step(name):
    matches = [s for s in _action()["runs"]["steps"] if s.get("name") == name]
    assert len(matches) == 1, f"expected exactly one {name!r} step"
    return matches[0]


def _step_names():
    return [s.get("name") for s in _action()["runs"]["steps"]]


def test_action_declares_restore_command_defaulting_to_empty():
    declared = _action()["inputs"]["restore-command"]
    assert declared["default"] == ""
    assert declared["required"] is False
    assert "nuget-auth-token" in declared["description"]


def test_restore_step_runs_before_the_scan_step_and_after_dotnet_setup():
    names = _step_names()
    assert names.index("Set up .NET SDK") < names.index("Restore dependencies") < names.index("Run SonarQube scan")


def test_restore_step_runs_only_in_dotnet_mode_with_a_restore_command():
    step = _step("Restore dependencies")
    assert step["if"] == "inputs.scanner-mode == 'dotnet' && inputs.restore-command != ''"
    assert step["id"] == "restore"


def test_restore_step_gets_the_token_and_command_through_env_only():
    step = _step("Restore dependencies")
    env = step["env"]
    assert env["NUGET_AUTH_TOKEN"] == "${{ inputs.nuget-auth-token }}"
    assert env["RESTORE_COMMAND"] == "${{ inputs.restore-command }}"
    assert env["PROJECT_BASE_DIR"] == "${{ inputs.project-base-dir }}"
    assert env["CHECKOUT_ROOT"] == "${{ inputs.checkout-root }}"
    assert "run_restore.sh" in step["run"]
    assert "${{" not in step["run"]


def test_restore_step_never_gets_the_sonar_token():
    # restore evaluates the repository's MSBuild files: code under scan.
    assert "SONAR_TOKEN" not in _step("Restore dependencies")["env"]


def test_scan_step_gets_no_nuget_token_when_restore_command_is_set():
    env = _step("Run SonarQube scan")["env"]
    assert env["NUGET_AUTH_TOKEN"] == "${{ inputs.restore-command == '' && inputs.nuget-auth-token || '' }}"
    # run_scan.sh needs to know restore-command was set: to reject it in
    # cli mode, and to check the token really is absent in dotnet mode.
    assert env["RESTORE_COMMAND"] == "${{ inputs.restore-command }}"


def test_failure_reason_output_covers_the_restore_step():
    value = _action()["outputs"]["failure-reason"]["value"]
    assert value == "${{ steps.restore.outputs.failure-reason || steps.scan.outputs.failure-reason }}"


def _workflow(name):
    return yaml.safe_load((WORKFLOWS_DIR / name).read_text())


def _workflow_call(data):
    # PyYAML reads the bare key `on` as the boolean True.
    return (data.get("on") or data.get(True))["workflow_call"]


@pytest.mark.parametrize("name", WORKFLOWS)
def test_workflow_declares_restore_command(name):
    declared = _workflow_call(_workflow(name))["inputs"]["restore-command"]
    assert declared["type"] == "string"
    assert declared["default"] == ""
    assert declared["description"].strip()


@pytest.mark.parametrize("name", WORKFLOWS)
def test_workflow_forwards_restore_command_wherever_it_forwards_build_command(name):
    scans = [
        step
        for job in _workflow(name)["jobs"].values()
        for step in job.get("steps", [])
        if "build-command" in (step.get("with") or {})
    ]
    assert scans, f"{name}: no scan step forwards build-command"
    for step in scans:
        assert step["with"].get("restore-command") == "${{ inputs.restore-command }}", step.get("name")
