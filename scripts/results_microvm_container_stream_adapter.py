"""Bridge the replay protocol to a stateful tool process in a guest container."""
import json
import subprocess
import sys
from pathlib import Path

config = json.loads(Path("/results-replay/container-runtime.json").read_text())
process = subprocess.Popen(config["command"], stdin=subprocess.PIPE,
                           stdout=subprocess.PIPE, text=True)
try:
    for line in sys.stdin:
        process.stdin.write(line)
        process.stdin.flush()
        answer = process.stdout.readline()
        if not answer:
            raise RuntimeError("container tool process exited before responding")
        json.loads(answer)
        sys.stdout.write(answer)
        sys.stdout.flush()
finally:
    process.stdin.close()
    process.wait(timeout=30)
