# Test procedure

Manual steps to validate this action end to end. The automated coverage is
`tests/` (pytest, pure-logic functions only) plus `ci.yml` itself, which
exercises the real pipeline against `fixtures/` on every push to `dev` and
every PR - this document is for exercising the paths that don't fire on
every ordinary run, and for a human to work through when validating a
change that touches the scan/diff/policy pipeline itself.

## Prerequisites

- Docker, Python 3.12, `jq`, `shellcheck`
- Write access to this repo (to push test branches/PRs)
- For the artifact-deletion steps below: a token or UI access with
  permission to delete Actions artifacts. A plain `GITHUB_TOKEN` from a
  workflow run is *not* enough - deleting artifacts needs a user token or
  UI access; expect `403 Resource not accessible by integration` otherwise.

## 1. Unit tests (local, fast, no Docker)

On a fresh VM or runner, set everything up first. As a person, **source** the
bootstrap script from the repo root, so your shell is left ready to use:

```sh
source ./bootstrap    # check tools, load .env, create + activate .venv, install requirements-dev.txt, fix TMPDIR
```

Automation and LLM agents run it as a script instead - a script can't change
its parent shell, so it does the same setup and you use the venv by path:

```sh
./bootstrap --run-tests   # bootstrap, then run the unit tests and shellcheck
./bootstrap --check       # just report what is installed; changes nothing
./bootstrap --system      # also apt-get any missing system packages without asking
```

It needs `python3` (3.10+, with `venv`), `git`, `curl` and `jq`; `docker` is
optional and only the end-to-end run below uses it. It shows what's missing
and, at a terminal, offers to install it. `.env` is loaded from the repo root
and created from `dot-env` if missing (every setting in it is optional).

`tests/test_run_scan.py` needs to execute fake binaries written to pytest's
temp directory, so on a host whose `/tmp` is `noexec` (see below) the script
points `TMPDIR` at an exec-able directory under `~/.cache`: sourced, it exports
that in your shell; run, it can only print it (and `--run-tests` uses it for
the tests it runs). It does not remount `/tmp` - a `noexec` `/tmp` is usually
deliberate hardening and only the temp directory needs to change. Sourced, it
also never exits your shell, changes its options, or leaves helper functions
behind. Or, with those tools already present, by hand:

```sh
pip install -r requirements-dev.txt   # pytest, pytest-cov, shellcheck
pytest tests/ -v --cov=scripts --cov-report=term-missing
shellcheck bootstrap scripts/*.sh
```

`tests/test_run_scan.py` runs the real `run_scan.sh` with fake `docker`,
`curl` and `dotnet` binaries written into pytest's temp directory. On a host
whose `/tmp` is mounted `noexec`, point `TMPDIR` (or `--basetemp`) at a
directory you can execute from. Otherwise the fixture fails, on purpose,
instead of silently running the real `docker`.

Expect all tests to pass and every file in the coverage table at 100% -
network/CLI-glue functions are marked `# pragma: no cover` deliberately (see
each script), so the gate is meaningful rather than padded. Reproduce the
CI gate itself with `--cov-report=xml:coverage.xml`, then run
`vln-devsecops/actions-validate-coverage`'s logic against it (or just trust
the `unit-tests` job in `ci.yml` - it runs the same command).

## 2. Full pipeline against a live ephemeral instance (local)

```sh
sudo sysctl -w vm.max_map_count=262144
docker compose -f docker-compose.ephemeral.yml up -d
./scripts/wait_for_sonarqube.sh http://localhost:9000
token=$(./scripts/bootstrap_sonarqube.sh http://localhost:9000 test)

# "baseline" scan
SONAR_HOST_URL=http://localhost:9000 SONAR_TOKEN="$token" \
  PROJECT_KEY=test-baseline PROJECT_BASE_DIR=fixtures \
  COMPOSE_FILE=docker-compose.ephemeral.yml \
  ./scripts/run_scan.sh
SONAR_TOKEN="$token" python3 scripts/fetch_findings.py --host http://localhost:9000 \
  --project-key test-baseline --out /tmp/baseline-findings.json

# "head" scan - copy fixtures/, tweak it, scan under a different project key
cp -r fixtures /tmp/fixtures-head
# ...edit /tmp/fixtures-head to add/shift findings (see step 5 below)...
SONAR_HOST_URL=http://localhost:9000 SONAR_TOKEN="$token" \
  PROJECT_KEY=test-head PROJECT_BASE_DIR=/tmp/fixtures-head \
  COMPOSE_FILE=docker-compose.ephemeral.yml \
  ./scripts/run_scan.sh
SONAR_TOKEN="$token" python3 scripts/fetch_findings.py --host http://localhost:9000 \
  --project-key test-head --out /tmp/head-findings.json

python3 scripts/diff_findings.py --baseline /tmp/baseline-findings.json \
  --head /tmp/head-findings.json --out /tmp/new-findings.json
cat /tmp/new-findings.json

docker compose -f docker-compose.ephemeral.yml down -v
```

`scripts/apply_policy.py` and `scripts/post_pr_comment.py` need a real
`GITHUB_TOKEN` and post to a real repo/PR (a Check Run, a comment) - don't
run those against this repo directly outside of an actual PR; use a scratch
repo, or just trust the unit tests for their logic and section 7 below for
the live check.

## 3. Verifying the pagination offset ceiling (`fetch_findings.py`)

`scripts/fetch_findings.py` partitions `api/issues/search` queries by
severity/type once a query's `paging.total` exceeds 10,000 results
(`MAX_SEARCH_OFFSET`), because index-backed search endpoints have
historically refused to page past that offset. Whether *this* SonarQube
version still enforces that ceiling hasn't been confirmed live (see #18) -
this generates enough findings to find out:

1. Bring up the ephemeral instance as in section 2, but scan a fixture large
   enough to produce >10,000 open issues under one project key (the
   `fixtures/` tree as checked in won't get there - use a generated/vendored
   tree, or lower rule severities so more of it triggers).
2. Confirm one page still succeeds unpartitioned near the boundary:
   ```sh
   curl -u "$token": "http://localhost:9000/api/issues/search?componentKeys=test-large&ps=500&p=20"
   ```
   (`p=20` is offset 9,500-10,000, the last page `_fetch_pages` will request
   before the ceiling.)
3. Request one page past it and record what comes back:
   ```sh
   curl -u "$token": "http://localhost:9000/api/issues/search?componentKeys=test-large&ps=500&p=21"
   ```
   - If this errors (historically `Can return only the first 10000 results`),
     the ceiling is confirmed real - `_fetch_exhaustive`'s partitioning is
     load-bearing, not just a safety rail.
   - If this succeeds, the ceiling is gone on this version - partitioning is
     a no-op guard on the happy path, and `MAX_PAGES`/`MAX_SEARCH_OFFSET` can
     stay as-is without risk.
4. Run `scripts/fetch_findings.py` against `test-large` directly and confirm
   its finding count matches `paging.total` from step 2/3's response
   (i.e. nothing was silently dropped), and check stderr for the `note:
   ... splitting the query by severities` message confirming partitioning
   fired.
5. Record the result of step 3 (ceiling confirmed present/absent, and the
   SonarQube version tested) here:

   - _(not yet verified - see above)_

## 4. Baseline publish (`sonar-baseline.yml`, push trigger)

Push to `dev` (or merge a PR into it) and confirm in the Actions run:

1. `unit-tests` runs and passes first (`baseline` `needs: unit-tests`).
2. `baseline` job runs, uploads an artifact named `sonar-baseline-<full-sha>`
   (visible under the run's Artifacts section).

## 5. `sonar-pr.yml`'s three baseline-resolution tiers

Tiers a and b require the artifact to come from a verified successful
baseline push run. With `require-protected-baseline-branch: true`, they also
require the target branch to be protected in GitHub: if `dev` is then
unprotected, expect the live fallback even when a matching artifact exists.
To check that setting, run tiers a and b once against a protected target and
once against an unprotected one with the setting on.

### Tier a - merge-base artifact exists (the common case)

Open a PR against `dev` from a branch forked off `dev`'s current HEAD (which
already has a `sonar-baseline-<sha>` artifact from section 4). Expect the
step summary and PR comment to say `tier a: artifact for merge-base <sha>`.

### Tier b - target branch's current HEAD artifact exists, merge-base's doesn't

Needs two divergent points on `dev` with only the newer one still having an
artifact - not something that happens naturally on a low-traffic branch, so
set it up deliberately:

1. Note `dev`'s current HEAD (`OLD`).
2. Branch a test PR off `OLD`.
3. Push a new commit to `dev` directly (or merge something else), producing
   a new HEAD (`NEW`) with its own fresh `sonar-baseline-<NEW>` artifact.
4. Delete the artifact for `OLD` (see section 9 for how).
5. Open/refresh the PR from step 2 (still forked from `OLD`). Its
   merge-base is `OLD` (no artifact), but the target's current HEAD is
   `NEW` (has one) - tier b should fire.

Expect: `tier b: artifact for target branch HEAD <NEW sha>`.

### Fallback - neither artifact exists

Delete (see section 9) any `sonar-baseline-*` artifacts for both the PR's
merge-base and the target branch's current HEAD, then open/refresh a PR.
Expect: `fallback: no artifact found, scanning target branch HEAD live in
this job`.

This is also what happens automatically the first time a PR is ever opened
against a repo (no baseline artifact has been published yet), or whenever
`project-base-dir` doesn't exist yet on the target branch (see
`scripts/find_baseline_artifact.py` and `sonar-pr.yml`'s "Check whether
target branch has project-base-dir" step) - no manual artifact deletion
needed to exercise those specific cases.

While a fallback run is going, check the "Scan target branch HEAD (fallback
path only)" step's log: by default it should have no "Shallow clone
detected" / "Missing blame information" WARN lines (`sonar.scm.disabled=true`
suppresses them). Rerun the same PR with `baseline-scm-history: true` set on
`sonar-pr.yml` and confirm the warnings reappear - that's `fetch-depth: 0`
and the SCM sensor back on, as requested.

## 6. Hash-based matching survives line churn

In a test PR, change a file under `project-base-dir` two ways at once:

- Insert a blank/comment line **earlier** in the file than an existing
  finding, shifting that finding's line number without changing its content.
- Introduce one genuinely new violation elsewhere in the file.

Expect `diff_findings.py`'s output (and the PR's new-findings count) to
contain exactly the new violation - the shifted one must not appear, since
it's matched by `hash`, not `line`. (`fixtures/python/app.py` and
`fixtures/js/app.js` are deliberately kept minimal specifically so this kind
of edit is easy to make by hand when testing.)

## 7. Blocking policy

Introduce a change that trips a MAJOR-or-above rule (or reuse the existing
findings already in `fixtures/`, which trip 5 MAJOR-or-above findings by
design, including one Security Hotspot) in a test PR. Expect:

- `pr-scan` job conclusion: `failure`
- Check Run `sonarqube-community/new-findings`: conclusion `failure`
- PR comment: `**Blocked** - a new finding meets or exceeds the ... threshold.`

Revert the change (or lower `severity-threshold` / set `blocking: false` as
inputs on `sonar-pr.yml`) and confirm the same PR goes green without
re-triggering a code review - the gate should only care about current state.

## 8. `.sastrc` / `.sastignore` noise reduction

`fixtures/.sastignore` and `fixtures/.sastrc` are permanent, checked-in
fixtures (not scratch - see section 10's cleanup note) that dogfood both
mechanisms in this repo's own `ci.yml` on every run, alongside
`fixtures/excluded/noisy.py` and `fixtures/ignored/noisy.py`, which exist
solely to be suppressed by them. Neither touches `fixtures/python/app.py` or
`fixtures/js/app.js`, so section 7's documented "5 MAJOR-or-above findings"
count is unaffected.

To confirm both mechanisms live, run section 2's baseline scan against
`fixtures/` and inspect `/tmp/baseline-findings.json`:

- No finding has `"path"` starting with `excluded/` (`sonar.exclusions`,
  via `.sastignore`, skipped analyzing it entirely).
- No finding has `"path"` starting with `ignored/` (`sonar.issue.ignore.multicriteria`,
  via `.sastrc`, analyzed it but suppressed the result).

To confirm the fail-closed validation, temporarily add an unrecognized key
to a copy of `fixtures/.sastrc` (e.g. `sonar.token: x`) and rerun
`scripts/run_scan.sh` - expect it to exit non-zero with `Invalid SAST
config: ...` before the scanner ever runs, rather than silently ignoring
the mistake.

## 8a. `scanner-mode: dotnet` (C#)

Automated in `ci.yml`'s `dotnet-e2e` job on every push and PR. This
section is for running the same thing by hand, for example after changing
`run_scan.sh`, `check_dotnet_projects.py` or the pinned
`dotnet-sonarscanner` version. The fixtures live in `fixtures-dotnet/`, not
`fixtures/`, because the cli-mode jobs scan `fixtures/`, and a C# file
there would trip unanalyzed-language detection on every run.

| Fixture | `build-command` | Expected |
|---|---|---|
| `tiny/` | `dotnet build Tiny.slnx` | success; findings include `csharpsquid:S1144` and `csharpsquid:S1313` (plus `S2325`), and none starting with `external_` |
| `broken-build/` | `dotnet build Broken/Broken.csproj` | fails: `build-command exited with status 1; not running dotnet-sonarscanner end.` |
| `partial-build/` | `dotnet build PartialBuild.slnx \|\| true` | fails even though `end` logs `ANALYSIS SUCCESSFUL`: `out/<n>: a project started building but did not finish building (no ProjectInfo.xml) - first compiler error: CS1002 in .../Broken/Broken.cs` |
| `no-csharp/` | `dotnet build Empty/Empty.csproj` | fails: `No analyzable projects were found.`, then `dotnet-sonarscanner end failed.` |
| `duplicate-guid/` | `dotnet build DuplicateGuid.slnx` | fails: `First (...)`/`Second (...)`: `not analyzed by \`end\` (ProjectGuid ... missing from sonar.modules ...)`, plus the scanner's own `Duplicate ProjectGuid ... will not be analyzed` lines |
| `excluded-project/` | `dotnet build ExcludedProject.slnx` | success: `<SonarQubeExclude>` on `Excluded/` is deliberate. `end` logs `The exclude flag has been set so the project will not be analyzed`, but the scan passes, with findings from `Normal/` only and empty `unanalyzed-languages` |
| `stray-csharp/` | `dotnet build App/App.csproj` | success, but `unanalyzed-languages=C#`: `Unbuilt/` was never compiled (it fails only with `fail-on-unanalyzed-languages: true`) |

Each failing case also writes a `failure-reason=<code>` line to
`$GITHUB_OUTPUT` (set `GITHUB_OUTPUT` to a scratch file to see it):
`build-command-failed`, `project-not-built`, `no-analyzable-projects` and
`project-not-analyzed` respectively. `ci.yml` asserts those codes, not just
that the step failed.

Prerequisites: a .NET SDK that can build `net10.0` on `PATH`, plus
section 2's ephemeral stack and token. A user-local SDK is enough, for
example `dotnet-install.sh --channel 10.0 --install-dir ~/.dotnet-sdk`;
no system install is needed. On a host whose `/tmp` is `noexec`, set
`RUNNER_TEMP` to a directory you can execute from. The scanner, its JRE
and the run's scratch files all go there.

Copy each fixture to a scratch directory first, so the build's `bin/`,
`obj/` and `.sonarqube/` don't land in your checkout:

```sh
cp -r fixtures-dotnet/tiny ~/scratch/tiny
SONAR_HOST_URL=http://localhost:9000 SONAR_TOKEN="$token" \
  PROJECT_KEY=dotnet-tiny PROJECT_BASE_DIR=~/scratch/tiny \
  COMPOSE_FILE=docker-compose.ephemeral.yml \
  SAST_CONFIG_FILE=~/scratch/tiny/.sastrc SAST_IGNORE_FILE=~/scratch/tiny/.sastignore \
  RUNNER_TEMP=~/scratch/runner-temp \
  SCANNER_MODE=dotnet BUILD_COMMAND="dotnet build Tiny.slnx" \
  ./scripts/run_scan.sh
SONAR_TOKEN="$token" python3 scripts/fetch_findings.py --host http://localhost:9000 \
  --project-key dotnet-tiny --out ~/scratch/dotnet-tiny.json
jq -r '.[].rule' ~/scratch/dotnet-tiny.json
```

Then repeat it for each bad case in the table, and confirm each one exits
non-zero with the message shown. A bad case that exits 0 means the control
does not block. Also check:

- **`tests.paths` fails closed.** Put `tests: {paths: ["Tiny.Core.Tests/**"]}`
  in the scratch copy's `.sastrc`. Expect `Invalid SAST config: .sastrc:
  tests.paths is not supported with scanner-mode: dotnet ...`, before
  `begin` runs.
- **`.sastrc` carries over.** An `ignore` entry for `csharpsquid:S1313` on
  `Tiny.Core/**` should remove that finding. `exclusions.paths:
  ["Tiny.Core/Greeter.cs"]` should leave zero findings. Paths are relative
  to `project-base-dir`, the same as in `cli` mode.
- **The token never reaches the log.** `grep -cF "$token"` on the captured
  output prints `0`.
- **The JRE lives under `RUNNER_TEMP`.** `end`'s `Using Java found in
  Analysis Config: ...` line names a path under
  `$RUNNER_TEMP/sonar-scanner-cache.*`.

Always run `docker compose -f docker-compose.ephemeral.yml down -v`
afterwards, even if a run failed.

## 9. Deleting a baseline artifact

Needed for sections 4 (tier b, fallback) and for general cleanup after
testing. Either:

- GitHub UI: the workflow run's page → Artifacts section → the artifact's
  "…" menu → Delete.
- API (needs a token with artifact-delete permission - a workflow's own
  `GITHUB_TOKEN` does not have it):
  ```sh
  curl -X DELETE -H "Authorization: Bearer $TOKEN" \
    -H "Accept: application/vnd.github+json" \
    "https://api.github.com/repos/<owner>/<repo>/actions/artifacts/<artifact_id>"
  ```
  Find `<artifact_id>` via
  `GET /repos/<owner>/<repo>/actions/artifacts?name=sonar-baseline-<sha>`.

## 10. Cleanup after manual testing

- Close/delete scratch branches and PRs created for this procedure.
- Delete any `sonar-baseline-*` (and `*-fallback-base`, if a fallback scan
  ran under a distinct project key) artifacts created purely for testing,
  so they don't linger and skew a later real PR's baseline resolution.
- Leave `fixtures/.sastrc`, `fixtures/.sastignore`, `fixtures/excluded/`,
  and `fixtures/ignored/` in place - they're permanent fixtures (section 8),
  not scratch created for one test run.
- Revert any deliberate `fixtures/` changes made for section 6 or 7 that
  weren't meant to be permanent.
