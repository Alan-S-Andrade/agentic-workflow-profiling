"""Run the shared results replay driver in an OCI container."""
import json
import sys
import time
import traceback
from pathlib import Path

import guest


def main():
    manifest = json.loads(Path(sys.argv[1]).read_text())
    endpoint, seed, user_wait = sys.argv[2:5]
    if len(sys.argv) == 6:
        release = Path(sys.argv[5])
        while not release.exists():
            time.sleep(0.05)
    guest.ROOT = Path("/results-container-output")
    guest.ROOT.mkdir()
    try:
        summary = guest.replay(manifest, {
            "results_replay_endpoint": endpoint,
            "results_replay_seed": seed,
            "results_replay_user_wait": user_wait,
        }, sync=lambda: None)
    except Exception as exc:
        summary = {"status": "failed", "error": str(exc), "traceback": traceback.format_exc()}
    summary["session"] = manifest["session"]
    (guest.ROOT / "summary.json").write_text(json.dumps(summary) + "\n")
    return int(summary["status"] != "completed")


if __name__ == "__main__":
    sys.exit(main())
