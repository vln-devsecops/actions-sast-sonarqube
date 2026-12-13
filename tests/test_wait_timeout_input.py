"""The reusable workflows expose the SonarQube readiness timeout as an input.

`sonar-wait-timeout-seconds` (default 300, the script's historical value, so
existing callers see no change) is handed to wait_for_sonarqube.sh through
its environment - never interpolated into the `run:` text - on the "Wait for
SonarQube to be ready" step of both workflows.
"""
from pathlib import Path

import pytest
import yaml

WORKFLOWS_DIR = Path(__file__).resolve().parent.parent / ".github" / "workflows"
WORKFLOWS = ["sonar-pr.yml", "sonar-baseline.yml"]
INPUT = "sonar-wait-timeout-seconds"
WAIT_STEP = "Wait for SonarQube to be ready"


def _load(name):
    return yaml.safe_load((WORKFLOWS_DIR / name).read_text())


def _workflow_call(data):
    # PyYAML reads the bare key `on` as the boolean True.
    return (data.get("on") or data.get(True))["workflow_call"]


def _wait_steps(data):
    return [
        step
        for job in data["jobs"].values()
        for step in job.get("steps", [])
        if step.get("name") == WAIT_STEP
    ]


@pytest.mark.parametrize("name", WORKFLOWS)
def test_workflow_declares_the_timeout_input_with_the_historical_default(name):
    declared = _workflow_call(_load(name))["inputs"][INPUT]

    assert declared["type"] == "number"
    assert declared["default"] == 300
    assert declared["description"].strip()


@pytest.mark.parametrize("name", WORKFLOWS)
def test_wait_step_receives_the_input_through_its_environment(name):
    steps = _wait_steps(_load(name))

    assert len(steps) == 1, f"{name}: expected exactly one '{WAIT_STEP}' step"
    step = steps[0]
    assert step["env"]["SONAR_WAIT_TIMEOUT_SECONDS"] == f"${{{{ inputs.{INPUT} }}}}"
    assert "${{" not in step["run"], "the input must reach the script via env:, not be interpolated into run:"
