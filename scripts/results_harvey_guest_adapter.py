"""Run Harvey's upstream tool executor against this session's task documents."""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, "/work/source")
from lab_core.harness.tools import ToolExecutor

plan = json.loads(Path("/results-replay/fetch-manifest.json").read_text())
task = Path("/work/source/tasks") / plan["inputs"]["task_path"] / "task.json"
task_data = json.loads(task.read_text())
documents = ((task.parent / task_data["docs_dir"]).resolve()
             if task_data.get("docs_dir") else task.parent / "documents")
output = Path("/work/session/output")
workspace = Path("/work/session/workspace")
with ToolExecutor(documents_dir=str(documents), output_dir=str(output),
                  workspace_dir=str(workspace)) as executor:
    for line in sys.stdin:
        event = json.loads(line)
        start = time.process_time()
        result = executor.execute(event["name"], event["arguments"])
        print(json.dumps({"output": result, "cpu_seconds": time.process_time() - start}),
              flush=True)
