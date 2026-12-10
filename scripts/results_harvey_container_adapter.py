"""Execute Harvey's tool harness inside the session's OCI sandbox."""
import contextlib
import json
import os
from pathlib import Path
import resource
import shutil
import subprocess
import sys
import time

sys.path.insert(0, "/harvey-source")
from lab_core.harness.tools import ToolExecutor
from lab_core.sandbox.sandbox import DOCUMENTS_PATH, OUTPUT_PATH, WORKSPACE_PATH, ExecResult, Sandbox


def text_output(data):
    return data.decode("utf-8", errors="replace") if isinstance(data, bytes) else data or ""


class ContainerSandbox(Sandbox):
    def exec(self, command, *, cwd=WORKSPACE_PATH, timeout=None, env=None):
        self.assert_sandbox_path(cwd)
        timeout = self.default_timeout if timeout is None else timeout
        environment = {**os.environ, "DOCUMENTS_DIR": DOCUMENTS_PATH,
                       "OUTPUT_DIR": OUTPUT_PATH, "WORKSPACE_DIR": WORKSPACE_PATH,
                       **self.extra_env, **(env or {})}
        try:
            result = subprocess.run(["timeout", "--kill-after=2", str(timeout), "bash", "-lc", command],
                                    cwd=cwd, env=environment, capture_output=True, text=True,
                                    encoding="utf-8", errors="replace", timeout=timeout + 5)
        except subprocess.TimeoutExpired as exc:
            return ExecResult(text_output(exc.stdout), text_output(exc.stderr), None, timed_out=True)
        except OSError as exc:
            return ExecResult("", str(exc), 1)
        expired = result.returncode in self._TIMEOUT_EXITS
        return ExecResult(result.stdout, result.stderr, None if expired else result.returncode, timed_out=expired)


def child_cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_stime + usage.ru_utime


def main():
    config = json.loads(Path("/harvey-replay/session.json").read_text())
    Path(OUTPUT_PATH).mkdir(parents=True, exist_ok=True)
    skills = Path("/harvey-source/lab_core/harness/skills")
    for skill in config.get("skills", []):
        if Path(skill).name != skill:
            raise ValueError(f"invalid Harvey skill: {skill}")
        source = skills / skill / "scripts"
        if source.is_dir():
            shutil.copytree(source, Path(WORKSPACE_PATH) / "skills" / skill, dirs_exist_ok=True)
    timeout = config.get("shell_timeout", 60)
    sandbox = ContainerSandbox(DOCUMENTS_PATH, OUTPUT_PATH, WORKSPACE_PATH, default_timeout=timeout)
    with ToolExecutor(sandbox=sandbox, shell_timeout=timeout, enable_finish=config.get("enable_finish", True),
                      max_result_chars=config.get("max_result_chars")) as executor:
        for line in sys.stdin:
            event = json.loads(line)
            start = time.process_time() + child_cpu()
            with contextlib.redirect_stdout(sys.stderr):
                output = executor.execute(event["name"], event["arguments"])
            print(json.dumps({"output": output, "cpu_seconds": time.process_time() + child_cpu() - start}),
                  flush=True)


if __name__ == "__main__":
    main()
