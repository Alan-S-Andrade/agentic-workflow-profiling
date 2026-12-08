#!/usr/local/bin/python3
import contextlib
import json
import os
import sys
import time

from fixed_interpreter import FixedPythonInterpreter

imports = ['random', 'unicodedata', 'time', 'datetime', 'os', 'numpy', 're',
           'glob', 'itertools', 'stat', 'math', 'queue', 'pandas',
           'collections', 'statistics', 'json', 'markdown', 'csv']
def read_only_open(path, mode='r', *args, **kwargs):
    if mode not in ('r', 'rb', 'rt'):
        raise ValueError('only reading is permitted')
    return open(path, mode, *args, **kwargs)

interpreter = FixedPythonInterpreter(imports, {'open': read_only_open})
if os.environ.get("RESULTS_TOOL_CGROUP"):
    print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    action = json.loads(line)
    start = time.process_time()
    try:
        with contextlib.redirect_stdout(sys.stderr):
            output, logs, final = interpreter(action["arguments"]["code"], {})
        result = {"output": str(output), "execution_logs": logs, "final": final}
    except Exception as exc:
        result = {"error": str(exc)}
    result["cpu_seconds"] = time.process_time() - start
    print(json.dumps(result), flush=True)
