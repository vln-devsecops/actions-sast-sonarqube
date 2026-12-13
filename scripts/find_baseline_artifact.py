#!/usr/bin/env python3
"""Find and extract a baseline artifact for an exact commit on the PR target.

Prints "true" or "false" to stdout (nothing else) so a workflow step can do:
  found=$(find_baseline_artifact.py --repo ... --branch ... --sha ... --dest ...)
"""
import argparse
import io
import os
import re
import sys
import urllib.parse
import zipfile

from gh_client import request as gh_request


def gh_api_get(url, token):  # pragma: no cover - network I/O, validated live
    return gh_request("GET", url, token)


ITEMS_PER_PAGE = 100
BASELINE_WORKFLOW = "vln-devsecops/actions-sast-sonarqube/.github/workflows/sonar-baseline.yml"
MAX_PAGES = 20


def artifact_name(project_key, sha):
    """Baseline artifact name, scoped to the scanned project so one repo's
    scans of different projects never resolve each other's baseline.

    Characters upload-artifact rejects (e.g. ":" and "/", which SonarQube
    keys may contain) become "_". sonar-baseline.yml names its upload with
    this same function (via baseline_artifact_name.py)."""
    return f"sonar-baseline-{re.sub(r'[^A-Za-z0-9._-]', '_', project_key)}-{sha}"


def is_baseline_run(run, run_id, repo, branch, sha):
    if not (
        run.get("id") == run_id
        and run.get("event") == "push"
        and run.get("status") == "completed"
        and run.get("conclusion") == "success"
        and run.get("head_branch") == branch
        and run.get("head_sha") == sha
        and ((run.get("head_repository") or {}).get("full_name") or "").lower() == repo.lower()
    ):
        return False

    # GitHub attributes reusable workflow runs to their caller (e.g. ci.yml
    # in this repo). The caller's workflow ID is not the producer identity.
    for workflow in run.get("referenced_workflows") or []:
        path, _, ref = (workflow.get("path") or "").partition("@")
        if path == BASELINE_WORKFLOW and ref:
            return True
    return False


def uploaded_baseline(job):
    # A reusable workflow may be referenced even if its job was skipped.
    # Check that the baseline job reached its artifact upload step.
    return (
        (job.get("name") or "").endswith(" / baseline-scan")
        and job.get("status") == "completed"
        and job.get("conclusion") == "success"
        and any(
            step.get("name") == "Upload baseline findings artifact"
            and step.get("status") == "completed"
            and step.get("conclusion") == "success"
            for step in job.get("steps") or []
        )
    )


def select_artifact(artifacts, name, verify_run):
    """Prefer the newest artifact among those with verified producer runs."""
    candidates = [a for a in artifacts if a.get("name") == name and a.get("expired") is False]
    candidates.sort(key=lambda a: a.get("created_at", ""), reverse=True)
    rejected_runs = set()
    for artifact in candidates:
        run_id = (artifact.get("workflow_run") or {}).get("id")
        if type(run_id) is not int or run_id <= 0 or run_id in rejected_runs:
            continue
        if verify_run(run_id):
            return artifact
        rejected_runs.add(run_id)
    return None


def list_items(url, token, key, **params):
    for page in range(1, MAX_PAGES + 1):
        query = urllib.parse.urlencode(dict(params, per_page=ITEMS_PER_PAGE, page=page))
        items = gh_api_get(f"{url}?{query}", token).get(key) or []
        yield from items
        if len(items) < ITEMS_PER_PAGE:
            break


def find_artifact(repo, branch, sha, project_key, token, require_protected=False):
    """Find a verified baseline artifact for `sha` on `branch`.

    With `require_protected`, artifacts are only considered when the target
    branch is confirmed protected, so only pushes that passed its protection
    rules can produce a reusable baseline. Without it (the default), the
    run-provenance checks below still apply, but anyone who can push to the
    branch can also produce its baseline."""
    api_repo = f"https://api.github.com/repos/{repo}"
    if require_protected:
        branch_info = gh_api_get(f"{api_repo}/branches/{urllib.parse.quote(branch, safe='')}", token)
        if branch_info.get("name") != branch or branch_info.get("protected") is not True:
            print(f"Skipping baseline artifacts: target branch '{branch}' is not verified as protected.", file=sys.stderr)
            return None

    name = artifact_name(project_key, sha)
    artifacts = list_items(f"{api_repo}/actions/artifacts", token, "artifacts", name=name)

    def verify_run(run_id):
        url = f"{api_repo}/actions/runs/{run_id}"
        run = gh_api_get(url, token)
        return is_baseline_run(run, run_id, repo, branch, sha) and any(
            uploaded_baseline(job) for job in list_items(f"{url}/jobs", token, "jobs")
        )

    return select_artifact(artifacts, name, verify_run)


def download_and_extract(artifact, token, dest_dir):  # pragma: no cover - network I/O, validated live
    blob = gh_request("GET", artifact["archive_download_url"], token, timeout=120, raw=True)
    os.makedirs(dest_dir, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        # This extractall() is NOT a "Zip Slip" path-traversal hole, despite
        # matching the pattern that usually is one - it has been raised in
        # review before, so: CPython sanitizes every member name during
        # extraction. Per the zipfile docs for extract(), an absolute member
        # path has its drive/UNC prefix and leading separators stripped, and
        # ALL ".." components are removed - so a member named
        # "../../../../etc/passwd" lands at "etc/passwd" *underneath*
        # dest_dir and cannot escape it. Verified empirically against a
        # hand-built malicious archive, not assumed from the docs alone.
        #
        # Note this is a property of extractall()/extract() specifically. If
        # this is ever rewritten as a per-member loop (e.g. to filter which
        # members get written), that rewrite has to re-implement the same
        # sanitization by hand - open(os.path.join(dest_dir, name), "wb") on
        # a raw member name genuinely is exploitable.
        zf.extractall(dest_dir)


def main():  # pragma: no cover - CLI glue over the above, validated live
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="owner/repo")
    parser.add_argument("--branch", required=True, help="PR target branch name")
    parser.add_argument("--project-key", required=True, help="SonarQube project key the baseline must have scanned")
    parser.add_argument("--sha", required=True, help="exact target commit SHA for this lookup tier")
    parser.add_argument("--dest", required=True, help="directory to extract the artifact into")
    parser.add_argument(
        "--require-protected", action="store_true",
        help="only reuse artifacts when the target branch is confirmed protected",
    )
    args = parser.parse_args()

    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        raise SystemExit("GITHUB_TOKEN environment variable is required")

    artifact = find_artifact(args.repo, args.branch, args.sha, args.project_key, token, args.require_protected)
    name = artifact_name(args.project_key, args.sha)

    if artifact is None:
        print(f"No verified artifact named '{name}' found in {args.repo}.", file=sys.stderr)
        print("false")
        return

    download_and_extract(artifact, token, args.dest)
    print(
        f"Downloaded artifact '{name}' (id={artifact['id']}, created_at={artifact['created_at']}) "
        f"to {args.dest}",
        file=sys.stderr,
    )
    print("true")


if __name__ == "__main__":
    main()
