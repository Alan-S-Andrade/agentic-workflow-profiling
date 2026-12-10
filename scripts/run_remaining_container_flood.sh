#!/usr/bin/env bash
set -euo pipefail

scripts=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
exec /usr/bin/python3 -B "$scripts/run_results_container_flood.py" \
  --workload mini-swe-agent --workload terminal-bench --workload EnterpriseOps-Gym \
  --cold-start --require-ready "$@"
