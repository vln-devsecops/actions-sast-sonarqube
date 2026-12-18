#!/usr/bin/env python3
"""Classify a scanner-mode: dotnet failure-reason code (see run_scan.sh's
`fail()` calls) as "the build itself failed" or "something else failed" -
used by sonar-pr.yml's fallback baseline-resolution path (docs/csharp-support-plan.md,
the 2026-11-12 decision: "Fallback baseline in dotnet mode").

Why this needs to be its own decision, not "any failure means empty
baseline": the fallback path scans the TARGET branch - code nobody is
proposing to merge right now - as a stand-in baseline when no artifact
exists yet. If the target branch genuinely doesn't build in dotnet mode
(stale history, a solution added after that commit, a flaky test project),
treating every head finding as new is the right call and better than
failing the PR over code it didn't touch. But a failure reason that has
nothing to do with the build - the ephemeral SonarQube instance itself
going down, a bad scanner install, a malformed .sastrc - must NOT be
silently reinterpreted as "the base doesn't build": that would hide a real
infrastructure problem behind a baseline that looks merely permissive.

Kept as a tiny, pure, unit-tested lookup rather than an inline bash/jq
condition, mirroring resolve_pr_context.py's decide().
"""
import argparse
import sys

# Reason codes from run_scan.sh / run_restore.sh / check_dotnet_projects.py that mean "the
# build did not produce an analyzable result", not "something around the
# build broke". Deliberately NOT included: begin-failed (the scanner
# couldn't even start - usually a reachability/config problem, not the
# target branch's code), end-failed (the generic case - no-analyzable-projects
# is the specific sub-case of "end failed" that IS a build-failure reason,
# so a bare end-failed is left as "not a build failure"), scanner-install-failed,
# no-report-task, ce-task-failed, ce-task-timeout, invalid-sast-config,
# build-command-required, build-command-not-allowed, invalid-scanner-mode,
# project-base-dir-missing, workspace-inaccessible,
# project-base-dir-outside-workspace, checkout-root-inaccessible,
# project-base-dir-outside-checkout (configuration or layout errors, not
# the target branch's build), invalid-sast-config (also set when a config
# file is rejected on detection's re-read after the build - a rejected
# config is never "the base doesn't build"), scanner-failed (cli mode has
# no fallback-build concept at all), and check-failed - that one specifically means
# check_dotnet_projects.py itself crashed before reaching a verdict (see
# run_scan.sh's "No reason written: the check itself crashed" branch), which
# is evidence the CHECK is broken, not evidence about whether the target
# branch's code builds. Treating it as a build failure would use an empty
# baseline to paper over a check bug instead of failing loudly on it. Also
# NOT included: sonarqube-lookup-failed, sonarqube-service-not-running,
# sonarqube-network-ambiguous, sonarqube-service-ambiguous (cli mode's
# scanner-network lookup against this script's own ephemeral compose
# stack either failed outright or found something it couldn't make sense
# of - a stopped/restarting container, one on other than exactly one
# docker network, or more than one matching container - evidence the
# lookup or the stack itself is broken, nothing to do with whether the
# target branch's own code builds). And from the restore-command step
# (run_restore.sh): restore-command-required, restore-command-not-allowed
# and nuget-auth-token-in-build (configuration/wiring errors), and
# restore-left-processes (a security control fired - the restore left
# processes holding the NuGet credential; never something to paper over
# with an empty baseline). restore-command-failed IS included: the target
# branch's own dependencies didn't restore, the same "the base doesn't
# build" case as build-command-failed when build-command restores itself.
BUILD_FAILURE_REASONS = frozenset(
    {
        "build-command-failed",
        "restore-command-failed",
        "no-analyzable-projects",
        "project-not-built",
        "project-not-analyzed",
    }
)


def is_build_failure_reason(reason):
    """True when `reason` (a run_scan.sh failure-reason code) means the
    target branch's own build/analysis failed, as opposed to an
    infrastructure or configuration problem unrelated to that code."""
    return (reason or "").strip() in BUILD_FAILURE_REASONS


def main():  # pragma: no cover - CLI glue over the above, validated live
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reason", default="", help="run_scan.sh failure-reason code to classify")
    args = parser.parse_args()
    print("true" if is_build_failure_reason(args.reason) else "false")
    sys.exit(0)


if __name__ == "__main__":
    main()
