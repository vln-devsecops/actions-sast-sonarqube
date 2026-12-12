import zipfile
from unittest.mock import Mock

import pytest

import find_baseline_artifact as lookup


REPO = "example/app"
BRANCH = "release/stable"
SHA = "a" * 40
PROJECT = "app-fixtures"
NAME = f"sonar-baseline-{PROJECT}-{SHA}"
WORKFLOW = "vln-devsecops/actions-sast-sonarqube/.github/workflows/sonar-baseline.yml@v1"
API = f"https://api.github.com/repos/{REPO}"


def artifact(run_id, **overrides):
    return {
        "name": NAME, "expired": False, "created_at": "2026-01-01T00:00:00Z",
        "workflow_run": {"id": run_id}, **overrides,
    }


def baseline_run(**overrides):
    return {
        "id": 1, "path": ".github/workflows/sonarqube.yml", "event": "push",
        "status": "completed", "conclusion": "success", "head_sha": SHA,
        "head_branch": BRANCH, "head_repository": {"full_name": "Example/App"},
        "referenced_workflows": [{"path": WORKFLOW}], **overrides,
    }


def baseline_job(**overrides):
    return {
        "name": "baseline / baseline-scan", "status": "completed", "conclusion": "success",
        "steps": [{
            "name": "Upload baseline findings artifact", "status": "completed", "conclusion": "success",
        }],
        **overrides,
    }


def test_selects_newest_verified_candidate_not_newest_name_match():
    older = artifact(1, created_at="2025-11-01T00:00:00Z")
    valid = artifact(2, created_at="2025-12-01T00:00:00Z")
    verify = Mock(side_effect=lambda run_id: run_id != 3)
    candidates = [
        older, valid,
        artifact(3), artifact(3),
        artifact(4, expired=True), artifact(5, name=f"{NAME}-other"),
        artifact(6, expired=None), artifact(0), artifact("7"), {"name": NAME, "expired": False},
    ]

    assert lookup.select_artifact(candidates, NAME, verify) == valid
    assert [call.args for call in verify.call_args_list] == [(3,), (2,)]


@pytest.mark.parametrize("overrides", [
    {"id": 2}, {"event": "pull_request"}, {"status": "in_progress"},
    {"conclusion": "failure"}, {"head_sha": "b" * 40}, {"head_branch": "main"},
    {"head_repository": None}, {"head_repository": {"full_name": "example/other"}},
    {"referenced_workflows": None},
    {"referenced_workflows": [{"path": None}, {"path": WORKFLOW.replace("vln-devsecops", "example")}]},
    {"referenced_workflows": [{"path": WORKFLOW.split("@")[0]}]},
])
def test_run_metadata_must_match_expected_baseline(overrides):
    assert not lookup.is_baseline_run(baseline_run(**overrides), 1, REPO, BRANCH, SHA)


@pytest.mark.parametrize("branch_info", [
    {"name": BRANCH, "protected": False}, {"name": BRANCH},
    {"name": "another", "protected": True},
])
def test_does_not_consider_artifacts_without_confirmed_target_protection(monkeypatch, branch_info):
    get = Mock(return_value=branch_info)
    monkeypatch.setattr(lookup, "gh_api_get", get)

    assert lookup.find_artifact(REPO, BRANCH, SHA, PROJECT, "token", require_protected=True) is None
    get.assert_called_once_with(f"{API}/branches/release%2Fstable", "token")


def verified_responses(candidate, **extra):
    return {
        f"{API}/actions/artifacts?name={NAME}&per_page=100&page=1": {"artifacts": [candidate]},
        f"{API}/actions/runs/1": baseline_run(),
        f"{API}/actions/runs/1/jobs?per_page=100&page=1": {"jobs": [baseline_job()]},
        **extra,
    }


def test_reuses_artifacts_from_unprotected_branch_by_default(monkeypatch):
    candidate = artifact(1)
    responses = verified_responses(candidate)
    requested = []

    def get(url, token):
        requested.append(url)
        return responses[url]

    monkeypatch.setattr(lookup, "gh_api_get", get)

    assert lookup.find_artifact(REPO, BRANCH, SHA, PROJECT, "token") == candidate
    assert not any("/branches/" in url for url in requested)


def test_default_still_applies_run_provenance_checks(monkeypatch):
    responses = verified_responses(artifact(1), **{
        f"{API}/actions/runs/1": baseline_run(event="pull_request"),
    })
    monkeypatch.setattr(lookup, "gh_api_get", lambda url, token: responses[url])

    assert lookup.find_artifact(REPO, BRANCH, SHA, PROJECT, "token") is None


def test_required_protection_accepts_confirmed_protected_branch(monkeypatch):
    candidate = artifact(1)
    responses = verified_responses(candidate, **{
        f"{API}/branches/release%2Fstable": {"name": BRANCH, "protected": True},
    })
    monkeypatch.setattr(lookup, "gh_api_get", lambda url, token: responses[url])

    assert lookup.find_artifact(REPO, BRANCH, SHA, PROJECT, "token", require_protected=True) == candidate


@pytest.mark.parametrize(("job", "expected"), [
    (baseline_job(), True),
    (baseline_job(conclusion="skipped"), False),
    (baseline_job(status="in_progress"), False),
    (baseline_job(name="something / other-scan"), False),
    (baseline_job(steps=[
        {"name": "Upload a different artifact", "status": "completed", "conclusion": "success"},
        {"name": "Upload baseline findings artifact", "status": "in_progress", "conclusion": "success"},
        {"name": "Upload baseline findings artifact", "status": "completed", "conclusion": "skipped"},
    ]), False),
])
def test_lookup_requires_executed_baseline_upload(monkeypatch, job, expected):
    candidate = artifact(1)
    responses = {
        f"{API}/branches/release%2Fstable": {"name": BRANCH, "protected": True},
        f"{API}/actions/artifacts?name={NAME}&per_page=100&page=1": {"artifacts": [candidate]},
        f"{API}/actions/runs/1": baseline_run(),
        f"{API}/actions/runs/1/jobs?per_page=100&page=1": {"jobs": [job]},
    }
    monkeypatch.setattr(lookup, "gh_api_get", lambda url, token: responses[url])

    assert lookup.find_artifact(REPO, BRANCH, SHA, PROJECT, "token") == (candidate if expected else None)


def test_lookup_paginates_past_invalid_candidates(monkeypatch):
    candidate = artifact(1)
    responses = {
        f"{API}/branches/release%2Fstable": {"name": BRANCH, "protected": True},
        f"{API}/actions/artifacts?name={NAME}&per_page=100&page=1": {"artifacts": [artifact(2)] * 100},
        f"{API}/actions/artifacts?name={NAME}&per_page=100&page=2": {"artifacts": [candidate]},
        f"{API}/actions/runs/2": baseline_run(id=2, head_sha="b" * 40),
        f"{API}/actions/runs/1": baseline_run(),
        f"{API}/actions/runs/1/jobs?per_page=100&page=1": {"jobs": [baseline_job()]},
    }
    monkeypatch.setattr(lookup, "gh_api_get", lambda url, token: responses[url])

    assert lookup.find_artifact(REPO, BRANCH, SHA, PROJECT, "token") == candidate


def test_zip_extraction_cannot_escape_the_destination_directory(tmp_path):
    """download_and_extract() relies on zipfile.extractall() sanitizing member
    names rather than validating them itself. That reads like a "Zip Slip"
    path-traversal bug and has been flagged in review on that basis, so pin
    the behaviour it actually depends on: traversal and absolute-path members
    must both stay underneath the destination directory.

    If this ever fails, download_and_extract() is genuinely vulnerable and
    needs its own per-member validation - it is not a test-only concern.
    """
    archive = tmp_path / "evil.zip"
    dest = tmp_path / "dest"
    escaped_marker = tmp_path / "ESCAPED"

    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("../../ESCAPED", "pwned")
        zf.writestr("/absolute/ESCAPED", "pwned")
        zf.writestr("legit.json", "[]")

    with zipfile.ZipFile(archive) as zf:
        zf.extractall(dest)

    assert not escaped_marker.exists(), "archive member escaped the destination directory"
    extracted = {p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()}
    assert extracted == {"ESCAPED", "absolute/ESCAPED", "legit.json"}
    for path in dest.rglob("*"):
        assert dest in path.parents or path.parent == dest


def test_artifact_name_includes_project_key_and_sha():
    assert lookup.artifact_name("proj", SHA) == f"sonar-baseline-proj-{SHA}"


def test_artifact_name_differs_per_project():
    assert lookup.artifact_name("a", SHA) != lookup.artifact_name("b", SHA)


def test_artifact_name_replaces_characters_artifacts_cannot_contain():
    # SonarQube keys may contain ":"; upload-artifact rejects it.
    assert lookup.artifact_name("org:app/x*y", SHA) == f"sonar-baseline-org_app_x_y-{SHA}"


def test_other_projects_artifact_is_not_selected(monkeypatch):
    other = artifact(1, name=lookup.artifact_name("other-project", SHA))
    responses = {f"{API}/actions/artifacts?name={NAME}&per_page=100&page=1": {"artifacts": [other]}}
    monkeypatch.setattr(lookup, "gh_api_get", lambda url, token: responses[url])
    assert lookup.find_artifact(REPO, BRANCH, SHA, PROJECT, "token") is None
