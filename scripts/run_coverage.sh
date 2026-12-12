#!/usr/bin/env bash
set -uo pipefail

coverage erase

coverage run --parallel-mode -m pytest tests/ -m "not integration" -n0
pytest_status=$?

coverage run --parallel-mode -m behave --tags=-skip
behave_status=$?

coverage combine
coverage report
coverage html
coverage json -o coverage.json

python scripts/write_coverage_badge.py coverage.json "${COVERAGE_BADGE_OUTPUT_PATH:-coverage_badge.json}"

if [ "$pytest_status" -ne 0 ] || [ "$behave_status" -ne 0 ]; then
  exit 1
fi
