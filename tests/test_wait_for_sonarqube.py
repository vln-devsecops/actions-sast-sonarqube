"""wait_for_sonarqube.sh: the readiness timeout is configurable and validated.

The timeout defaults to 300s, can come from $SONAR_WAIT_TIMEOUT_SECONDS (what
the reusable workflows' `sonar-wait-timeout-seconds` input feeds) or from the
second argument, and must be a positive integer - the script does shell
arithmetic on it, so anything else is rejected up front rather than looping
oddly. The poll interval is overridable too, so these tests don't have to sit
through the real 5s sleeps.
"""
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "wait_for_sonarqube.sh"
# Nothing listens on port 1, so every poll sees an unreachable server.
UNREACHABLE = "http://127.0.0.1:1"


def run(*args, env=None, timeout=20):
    full_env = {**os.environ}
    for key in ("SONAR_WAIT_TIMEOUT_SECONDS", "SONAR_WAIT_POLL_INTERVAL_SECONDS", "SONAR_HOST_URL"):
        full_env.pop(key, None)
    full_env.update(env or {})
    return subprocess.run(
        ["bash", str(SCRIPT), *args], env=full_env, capture_output=True, text=True, timeout=timeout
    )


def test_env_timeout_is_used_and_a_never_ready_server_times_out_after_it():
    result = run(UNREACHABLE, env={"SONAR_WAIT_TIMEOUT_SECONDS": "2", "SONAR_WAIT_POLL_INTERVAL_SECONDS": "1"})

    assert result.returncode == 1
    assert "timeout: 2s" in result.stdout
    assert "Timed out after 2s" in result.stderr


def test_the_second_argument_overrides_the_environment_variable():
    result = run(
        UNREACHABLE, "1", env={"SONAR_WAIT_TIMEOUT_SECONDS": "900", "SONAR_WAIT_POLL_INTERVAL_SECONDS": "1"}
    )

    assert result.returncode == 1
    assert "timeout: 1s" in result.stdout


def test_default_timeout_is_300_seconds():
    # The default can't be waited out, so stop the script once it has printed
    # its header and read the timeout off that.
    try:
        result = subprocess.run(
            ["timeout", "1", "bash", str(SCRIPT), UNREACHABLE],
            env={k: v for k, v in os.environ.items() if not k.startswith("SONAR_")},
            capture_output=True,
            text=True,
        )
    except subprocess.TimeoutExpired as exc:  # pragma: no cover - `timeout` should exit first
        pytest.fail(f"script did not stop: {exc}")

    assert "timeout: 300s" in result.stdout


@pytest.mark.parametrize("bad", ["abc", "0", "-5", "1.5", "10s", "0900"])
def test_a_timeout_that_is_not_a_positive_integer_is_rejected_before_polling(bad):
    result = run(UNREACHABLE, env={"SONAR_WAIT_TIMEOUT_SECONDS": bad})

    assert result.returncode == 2
    assert "SONAR_WAIT_TIMEOUT_SECONDS" in result.stderr
    assert "Waiting for SonarQube" not in result.stdout


@pytest.mark.parametrize("bad", ["abc", "0", "-1", "2.5"])
def test_a_poll_interval_that_is_not_a_positive_integer_is_rejected(bad):
    result = run(UNREACHABLE, env={"SONAR_WAIT_POLL_INTERVAL_SECONDS": bad})

    assert result.returncode == 2
    assert "SONAR_WAIT_POLL_INTERVAL_SECONDS" in result.stderr
