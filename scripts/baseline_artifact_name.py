#!/usr/bin/env python3
"""Print the baseline artifact name for a project key and commit SHA, so
sonar-baseline.yml's upload and find_baseline_artifact.py's lookup agree."""
import argparse

from find_baseline_artifact import artifact_name


def main():  # pragma: no cover - CLI glue over artifact_name
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-key", required=True)
    parser.add_argument("--sha", required=True)
    args = parser.parse_args()
    print(artifact_name(args.project_key, args.sha))


if __name__ == "__main__":
    main()
