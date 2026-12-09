#!/usr/bin/env python3
"""Profile a balanced random sample of 50 complete shared-image microVM sessions.

The resulting inventory has the original tool calls, process exec/fork events,
CPU per process during each call, and broad/fine categories. Guest tracing is
enabled only after environment setup, so setup costs are excluded.
"""

from __future__ import annotations

import argparse
import ast
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import random
import re
import secrets
import shlex
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parent
CATALOG = ROOT / "results-inference-catalog"
WORKLOADS = ("DABstep", "harvey-labs", "mini-swe-agent", "tau2-bench", "terminal-bench")
EXEC_CATEGORIES = {
    "find": "file_search", "fd": "file_search", "locate": "file_search",
    "grep": "text_search", "rg": "text_search", "ag": "text_search",
    "pytest": "pytest", "py.test": "pytest", "git": "git",
    "gcc": "compile", "g++": "compile", "cc": "compile", "c++": "compile",
    "clang": "compile", "clang++": "compile", "cc1": "compile",
    "rustc": "compile", "go": "compile", "javac": "compile",
    "make": "build", "cmake": "build", "ninja": "build", "cargo": "build",
    "sed": "text_transform", "awk": "text_transform", "sort": "text_transform",
    "head": "file_read", "tail": "file_read", "cat": "file_read", "less": "file_read",
    "ls": "file_list", "stat": "file_list", "du": "file_list",
    "cp": "file_write", "mv": "file_write", "tee": "file_write",
    "curl": "network", "wget": "network",
    "pip": "package", "pip3": "package", "npm": "package", "apt-get": "package",
    "bash": "shell", "sh": "shell", "dash": "shell",
    "docker": "container", "dockerd": "container", "containerd": "container",
    "podman": "container", "conmon": "container", "runc": "container",
}
PYTEST_LINE = re.compile(r"(?m)^\s*(\S+::\S+)(?:\s+(PASSED|FAILED|SKIPPED|ERROR|XFAIL|XPASS))\b")
PYTEST_DURATION = re.compile(r"(?m)^\s*(\d+(?:\.\d+)?)s\s+(call|setup|teardown)\s+(\S+)")
SHELL_COMMAND = re.compile(r"(?:^|[;&|\n])\s*(?:[A-Za-z_][A-Za-z_0-9]*=[^\s]+\s+)*([A-Za-z0-9_./+-]+)")
HEREDOC = re.compile(r"<<['\"]?(?P<tag>[A-Za-z_][A-Za-z_0-9]*)['\"]?\n(?P<code>.*?)\n(?P=tag)(?=\s|$)", re.S)
PYTHON_SCRIPT = re.compile(r"(?:^|[;&|\n])\s*(?:[A-Za-z_][A-Za-z_0-9]*=[^\s]+\s+)*(?:\S*/)?python(?:\d+(?:\.\d+)?)?\s+(?![-])(?P<path>[^\s;&|]+\.py)\b")
PYTHON_INLINE = re.compile(r"(?:^|[;&|\n])\s*(?:[A-Za-z_][A-Za-z_0-9]*=[^\s]+\s+)*(?:\S*/)?python(?:\d+(?:\.\d+)?)?\s+(?:-[^\s]+\s+)*-\s+<<")


def category(executable: str, argv: list[str] | None = None) -> str:
    name = Path(executable).name.lower()
    arguments = argv or []
    if name.startswith("python"):
        if any("pytest" in Path(arg).name or arg == "pytest" for arg in arguments[1:]):
            return "pytest"
        if any(arg in {"py_compile", "compileall"} for arg in arguments[1:]):
            return "compile"
        return "python"
    return EXEC_CATEGORIES.get(name, "other")


def command_text(event: dict) -> str:
    arguments = event.get("arguments", {})
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return arguments
    for field in ("command", "keystrokes", "code"):
        if field in arguments:
            return str(arguments[field])
    return json.dumps(arguments, ensure_ascii=False, sort_keys=True)


def shell_commands(command: str) -> list[dict]:
    results = []
    without_heredocs = re.sub(r"(<<['\"]?([A-Za-z_]+)['\"]?\n).*?\n\2(?=\s|$)",
                              r"\1", command, flags=re.S)
    for match in SHELL_COMMAND.finditer(without_heredocs):
        token = match.group(1)
        if token in {"then", "do", "done", "fi", "else", "for", "if"}:
            continue
        kind = category(token)
        if token == "cat" and re.match(r"\s*>", without_heredocs[match.end():]):
            kind = "file_write"
        results.append({"executable": token, "category": kind})
    return results


def python_sources(event: dict, generated: dict[str, dict], action: int) -> list[dict]:
    command = command_text(event)
    if event["name"] == "python_interpreter":
        return [{"kind": "inline", "path": None, "origin_action": action, "code": command}]
    if event["name"] not in {"bash", "terminal"}:
        return []
    found = []
    for match in HEREDOC.finditer(command):
        prefix = command[:match.start()]
        line = prefix.rsplit("\n", 1)[-1]
        code = match["code"]
        if PYTHON_INLINE.search(line + " <<") or re.search(r"\bpython(?:\d+(?:\.\d+)?)?\s+-\s*$", line):
            found.append({"kind": "inline", "path": None, "origin_action": action, "code": code})
            continue
        written = re.search(r"(?:^|\s)(?:cat|tee)\s*>?\s*(?P<path>[^\s>]+\.py)\s*$", line)
        if written:
            path = written["path"]
            generated[path] = {"kind": "generated_file", "path": path,
                               "origin_action": action, "code": code}
            found.append(generated[path])
    if re.search(r"\bopen\([^\n)]*,\s*['\"][wax]|\.write_text\(|\.write_bytes\(|\bsed\s+-i\b", command):
        for path, source in generated.items():
            if path in command and source["origin_action"] != action:
                source["source_state"] = "possibly_modified"
    for match in PYTHON_SCRIPT.finditer(command):
        path = match["path"].strip("'\"")
        if path in generated:
            found.append({**generated[path], "kind": "executed_generated_file"})
    if " -c " in command:
        try:
            lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|")
            lexer.whitespace_split = True
            tokens = list(lexer)
        except ValueError:
            tokens = []
        for position, token in enumerate(tokens[:-2]):
            if re.fullmatch(r"(?:.*/)?python(?:\d+(?:\.\d+)?)?", token) and tokens[position + 1] == "-c":
                found.append({"kind": "inline_c", "path": None, "origin_action": action,
                              "code": tokens[position + 2]})
    # A single action may both write and execute the same file; keep each role.
    return found


def normalized_calls(tree: ast.AST) -> list[tuple[ast.Call, str]]:
    aliases = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                aliases[alias.asname or alias.name.split(".")[0]] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    calls = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = ast.unparse(node.func)
        head, dot, tail = name.partition(".")
        calls.append((node, aliases.get(head, head) + (dot + tail if dot else "")))
    return calls


def python_category(name: str, node: ast.Call) -> str:
    method = name.rsplit(".", 1)[-1]
    if name in {"open", "io.open", "pathlib.Path.open"} or method == "open":
        mode = "r"
        if len(node.args) > 1 and isinstance(node.args[1], ast.Constant):
            mode = str(node.args[1].value)
        for keyword in node.keywords:
            if keyword.arg == "mode" and isinstance(keyword.value, ast.Constant):
                mode = str(keyword.value.value)
        return "file_write" if any(flag in mode for flag in "wax+") else "file_read"
    if method in {"read", "read_text", "read_bytes", "readlines", "readline"}:
        return "file_read"
    if method in {"write", "writelines", "write_text", "write_bytes", "mkdir", "makedirs", "unlink", "rename", "copy", "copyfile", "copytree", "move", "save"}:
        return "file_write"
    if name in {"os.remove", "os.unlink", "shutil.rmtree"} or name.endswith("Path.replace"):
        return "file_write"
    if name in {"os.walk", "os.listdir", "os.scandir", "glob.glob", "glob.iglob"} or method in {"glob", "rglob", "iterdir"}:
        return "file_search"
    if name.startswith("re.") and method in {"search", "match", "fullmatch", "findall", "finditer", "compile"}:
        return "text_search"
    if name.startswith(("subprocess.", "asyncio.create_subprocess_")) or name in {"os.system", "os.popen"}:
        return "subprocess"
    if name in {"pytest.main", "unittest.main"}:
        return "pytest"
    if name in {"compile", "py_compile.compile", "compileall.compile_file", "compileall.compile_dir"}:
        return "compile"
    if name.startswith(("requests.", "httpx.", "urllib.request.", "aiohttp.")):
        return "network"
    if name in {"json.load", "json.loads", "yaml.load", "yaml.safe_load", "csv.reader", "csv.DictReader", "pandas.read_csv", "pandas.read_json", "pandas.read_parquet", "ast.parse"}:
        return "data_parse"
    if name in {"json.dump", "json.dumps", "yaml.dump", "yaml.safe_dump", "csv.writer"}:
        return "data_serialize"
    if name.startswith("os.path.") or name in {"pathlib.Path", "pathlib.PurePath"}:
        return "path_operation"
    if name in {"docx.Document", "PIL.Image.open"}:
        return "file_read" if node.args else "document_create"
    if name.startswith("docx.") or method.startswith(("add_paragraph", "add_table", "add_run", "add_heading", "add_picture")):
        return "document_edit"
    if name.startswith("shutil.") and method in {"copy", "copy2", "copyfile", "copytree", "move"}:
        return "file_write"
    if method in {"groupby", "merge", "join", "apply", "map", "sort_values", "pivot", "pivot_table", "dropna", "fillna", "replace", "filter", "append", "extend", "insert", "update"}:
        return "data_transform"
    if method in {"get", "keys", "values", "items", "lower", "upper", "strip", "split", "startswith", "endswith"}:
        return "data_access"
    if name == "final_answer":
        return "finish"
    if name == "print":
        return "output"
    if name in {"len", "range", "sorted", "list", "dict", "set", "tuple", "enumerate", "zip", "sum", "min", "max", "any", "all", "str", "int", "float", "bool", "type", "isinstance"}:
        return "python_builtin"
    if name in {"eval", "exec", "importlib.import_module"}:
        return "dynamic_execution"
    return "python_call"


def python_operations(sources: list[dict]) -> list[dict]:
    operations = []
    for source in sources:
        try:
            tree = ast.parse(source["code"])
        except SyntaxError as exc:
            operations.append({"source_kind": source["kind"], "source_path": source["path"],
                               "origin_action": source["origin_action"], "category": "unparsed_python",
                               "line": exc.lineno, "detail": exc.msg})
            continue
        for node, name in normalized_calls(tree):
            item = {"source_kind": source["kind"], "source_path": source["path"],
                    "origin_action": source["origin_action"], "line": node.lineno,
                    "call": name, "category": python_category(name, node),
                    "expression": ast.unparse(node),
                    "source_state": source.get("source_state", "known")}
            if item["category"] == "subprocess" and node.args:
                try:
                    literal = ast.literal_eval(node.args[0])
                except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
                    literal = None
                item["command"] = literal if isinstance(literal, (str, list, tuple)) else None
                item["command_resolved"] = item["command"] is not None
                if isinstance(literal, str):
                    item["child_commands"] = shell_commands(literal)
                elif isinstance(literal, (list, tuple)) and literal:
                    item["child_commands"] = [{"executable": str(literal[0]),
                                               "category": category(str(literal[0]))}]
            operations.append(item)
    return operations


def tool_category(event: dict, commands: list[dict]) -> str:
    name = event.get("name", "")
    if name not in {"bash", "terminal", "python_interpreter"}:
        if name in {"glob", "find"}:
            return "file_search"
        if name == "grep":
            return "text_search"
        if name in {"read", "view"}:
            return "file_read"
        if name == "finish":
            return "finish"
        if name.startswith("transfer_"):
            return "api_handoff"
        if name.startswith(("get_", "find_", "list_", "search_")):
            return "api_read"
        if name.startswith(("modify_", "return_", "create_", "update_", "delete_")):
            return "api_write"
        return "api_other"
    if name == "python_interpreter":
        return "python"
    if (any(item["category"] == "pytest" for item in commands)
            or re.search(r"\bpython\d?(?:\.\d+)?\s+-m\s+(?:pytest|unittest)\b", command_text(event))):
        return "pytest"
    if re.search(r"\bpython\d?\s+-m\s+(?:py_compile|compileall)\b", command_text(event)):
        return "compile"
    for preferred in ("compile", "build", "text_search", "file_search", "git", "python"):
        if any(item["category"] == preferred for item in commands):
            return preferred
    return "shell"


def test_details(output: str) -> list[dict]:
    tests = {match.group(1): {"nodeid": match.group(1), "result": match.group(2)}
             for match in PYTEST_LINE.finditer(output)}
    for match in PYTEST_DURATION.finditer(output):
        entry = tests.setdefault(match.group(3), {"nodeid": match.group(3)})
        entry[f"{match.group(2)}_seconds"] = float(match.group(1))
    return list(tests.values())


def inventory_for(row: dict, manifest: dict) -> tuple[list[dict], dict]:
    profile_path = Path(row.get("process_profile") or "")
    vm_dir = profile_path.parent
    profile = json.loads(profile_path.read_text()) if profile_path.is_file() else {}
    timing_path = vm_dir / "timings.jsonl"
    timings = [json.loads(line) for line in timing_path.read_text().splitlines()] if timing_path.is_file() else []
    tool_timings = [item for item in timings if item.get("kind") == "tool"]
    tool_events = [item for item in manifest["events"] if item.get("kind") == "tool"]
    processes = {item["pid"]: item for item in profile.get("processes", [])}
    event_path = vm_dir / "process-events.jsonl"
    event_rows = [json.loads(line) for line in event_path.read_text().splitlines()] if event_path.is_file() else []
    windows = profile.get("action_windows", [])
    def action_at(instant: int | None) -> int | None:
        if instant is None:
            return None
        for window in windows:
            if window["start_ns"] <= instant <= window["end_ns"]:
                return window["action"]
        return None
    executions = defaultdict(list)
    forks = defaultdict(list)
    for item in event_rows:
        action = item.get("action") if isinstance(item.get("action"), int) else action_at(item.get("time_ns"))
        if item.get("kind") == "exec" and action is not None:
            executions[action].append({**item, "action": action})
        elif item.get("kind") == "fork" and action is not None:
            forks[action].append({**item, "action": action})
    cpu = defaultdict(list)
    for item in profile.get("cpu_by_action", []):
        cpu[item["action"]].append(item)
    actions = []
    generated = {}
    for index, event in enumerate(tool_events, 1):
        command = command_text(event)
        commands = shell_commands(command) if event["name"] in {"bash", "terminal"} else []
        sources = python_sources(event, generated, index)
        operations = python_operations([source for source in sources if source["kind"] != "generated_file"])
        timing = tool_timings[index - 1] if index <= len(tool_timings) else {}
        process_rows = []
        for item in sorted(cpu[index], key=lambda value: value["cpu_ns"], reverse=True):
            metadata = processes.get(item["pid"], {})
            argv = metadata.get("argv") or []
            filename = metadata.get("filename") or (argv[0] if argv else metadata.get("comm", ""))
            process_rows.append({"pid": item["pid"], "parent_pid": metadata.get("parent_pid"),
                                 "filename": filename, "argv": argv,
                                 "category": category(filename, argv),
                                 "cpu_seconds": round(item["cpu_ns"] / 1e9, 6),
                                 "cgroup": metadata.get("cgroup", "")})
        output = timing.get("output", "")
        actions.append({"workload": row["workload"], "session": row["session"],
                        "action": index, "step": event.get("step"), "tool": event["name"],
                        "category": tool_category(event, commands), "arguments": event.get("arguments"),
                        "command": command, "shell_commands": commands,
                        "python_sources": sources, "python_operations": operations,
                        "python_calls": sorted({item["call"] for item in operations if "call" in item}),
                        "elapsed_seconds": timing.get("elapsed_seconds"),
                        "cpu_seconds": round(sum(item["cpu_seconds"] for item in process_rows), 6),
                        "processes": process_rows, "executions": executions[index],
                        "forks": forks[index],
                        "pytest_tests": test_details(output) if "pytest" in command else [],
                        "returncode": timing.get("returncode")})
    markers = profile.get("marker_events")
    return actions, {"status": profile.get("status", "missing"),
                     "profile_valid": (profile.get("status") == "completed"
                                       and markers == 2 * len(tool_events)
                                       and (not tool_events or bool(profile.get("cpu_by_action")))
                                       and len(tool_timings) == len(tool_events)),
                     "parsed_events": profile.get("parsed_events", 0),
                     "marker_events": markers,
                     "lost_event_notices": profile.get("lost_event_notices", 0),
                     "observed_tools": len(tool_timings), "expected_tools": len(tool_events),
                     "process_profile": str(profile_path) if profile_path.is_file() else None,
                     "process_events": str(vm_dir / "process-events.jsonl")}


def save(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")
    temporary.replace(path)


def tool_family(category_name: str) -> str:
    if category_name == "python":
        return "python_code"
    if category_name == "pytest":
        return "testing"
    if category_name == "git":
        return "version_control"
    if category_name in {"file_search", "text_search"}:
        return "search"
    if category_name in {"compile", "build"}:
        return "build_compile"
    if category_name in {"file_list", "file_read", "file_write", "text_transform"}:
        return "file_operations"
    if category_name in {"network", "package"}:
        return "network_package"
    if category_name == "container":
        return "container_runtime"
    if category_name == "shell":
        return "shell_mixed"
    if category_name.startswith("api_"):
        return "workload_api"
    if category_name == "finish":
        return "completion"
    return "other"


def process_family(process: dict) -> str:
    category_name = process["category"]
    if category_name != "other":
        return tool_family(category_name)
    name = Path(process["filename"]).name
    if name == "conda":
        return "network_package"
    if name.startswith(("containerd-shim", "runc:")):
        return "container_runtime"
    if name in {"ld", "collect2", "objdump"}:
        return "build_compile"
    if name in {"dirname", "mkdir", "rm", "mktemp", "cut", "uniq", "xargs"}:
        return "file_operations"
    if name.startswith(("kworker", "ksoftirqd", "kswapd", "kcompactd", "khugepaged", "rcu_", "jbd2/")):
        return "guest_background"
    return "other"


def python_family(category_name: str) -> str:
    if category_name in {"file_read", "file_write", "path_operation"}:
        return "file_operations"
    if category_name in {"file_search", "text_search"}:
        return "search"
    if category_name in {"data_access", "data_parse", "data_serialize", "data_transform"}:
        return "data_work"
    if category_name == "network":
        return "network"
    if category_name == "subprocess":
        return "subprocess"
    if category_name in {"compile", "pytest"}:
        return "build_testing"
    if category_name in {"output", "finish"}:
        return "output_completion"
    return "general_python"


def family_analysis(actions: list[dict], summary: dict) -> dict:
    valid = [action for action in actions if action["profile_valid"]]
    cpu_total = sum(action["cpu_seconds"] for action in valid)
    families = defaultdict(lambda: {"actions": 0, "cpu_seconds": 0.0,
                                    "subcategories": defaultdict(lambda: {"actions": 0, "cpu_seconds": 0.0}),
                                    "workloads": defaultdict(lambda: {"actions": 0, "cpu_seconds": 0.0}),
                                    "examples": []})
    process_families = defaultdict(lambda: {"process_windows": 0, "cpu_seconds": 0.0,
                                            "executables": defaultdict(float)})
    python_families = defaultdict(lambda: {"static_call_sites": 0,
                                           "subcategories": defaultdict(int), "calls": defaultdict(int)})
    for action in valid:
        family = tool_family(action["category"])
        group = families[family]
        group["actions"] += 1
        group["cpu_seconds"] += action["cpu_seconds"]
        detail = group["subcategories"][action["category"]]
        detail["actions"] += 1
        detail["cpu_seconds"] += action["cpu_seconds"]
        workload = group["workloads"][action["workload"]]
        workload["actions"] += 1
        workload["cpu_seconds"] += action["cpu_seconds"]
        group["examples"].append({"session": action["session"], "action": action["action"],
                                  "tool": action["tool"], "command_preview": action["command"][:180].replace("\n", " "),
                                  "cpu_seconds": action["cpu_seconds"]})
        for process in action["processes"]:
            process_group = process_families[process_family(process)]
            process_group["process_windows"] += 1
            process_group["cpu_seconds"] += process["cpu_seconds"]
            process_group["executables"][process["filename"]] += process["cpu_seconds"]
        for operation in action["python_operations"]:
            python_group = python_families[python_family(operation["category"])]
            python_group["static_call_sites"] += 1
            python_group["subcategories"][operation["category"]] += 1
            if "call" in operation:
                python_group["calls"][operation["call"]] += 1
    tool_rows = []
    for name, group in families.items():
        tool_rows.append({"family": name, "actions": group["actions"],
                          "cpu_seconds": round(group["cpu_seconds"], 6),
                          "cpu_percent": round(100 * group["cpu_seconds"] / cpu_total, 2) if cpu_total else 0,
                          "subcategories": [{"category": key, "actions": value["actions"],
                                             "cpu_seconds": round(value["cpu_seconds"], 6)}
                                            for key, value in sorted(group["subcategories"].items())],
                          "workloads": {key: {"actions": value["actions"],
                                               "cpu_seconds": round(value["cpu_seconds"], 6)}
                                        for key, value in sorted(group["workloads"].items())},
                          "top_actions": sorted(group["examples"], key=lambda value: -value["cpu_seconds"])[:5]})
    process_rows = [{"family": name, "process_windows": group["process_windows"],
                     "cpu_seconds": round(group["cpu_seconds"], 6),
                     "top_executables": [{"executable": key, "cpu_seconds": round(value, 6)}
                                         for key, value in sorted(group["executables"].items(),
                                                                  key=lambda pair: -pair[1])[:10]]}
                    for name, group in process_families.items()]
    python_rows = [{"family": name, "static_call_sites": group["static_call_sites"],
                    "subcategories": dict(sorted(group["subcategories"].items())),
                    "top_calls": [{"call": key, "static_call_sites": value}
                                  for key, value in sorted(group["calls"].items(),
                                                           key=lambda pair: -pair[1])[:15]]}
                   for name, group in python_families.items()]
    return {"sample_size": summary["sample_size"], "valid_profiles": summary["valid_profiles"],
            "workloads": summary["by_workload"], "total_guest_cpu_seconds": round(cpu_total, 6),
            "tool_call_families": sorted(tool_rows, key=lambda row: -row["cpu_seconds"]),
            "process_families": sorted(process_rows, key=lambda row: -row["cpu_seconds"]),
            "python_operation_families": sorted(python_rows, key=lambda row: -row["static_call_sites"]),
            "interpretation": {
                "tool_call_families": "Each valid tool action has one primary family; CPU includes guest processes active during that action.",
                "process_families": "The same CPU is grouped by executable; do not add these totals to tool-call totals.",
                "python_operation_families": "Static call sites in recovered Python source, with no per-function CPU or branch execution proof."}}


def summarize(output: Path, rows: list[dict], catalog: dict[str, dict]) -> None:
    output.mkdir(parents=True, exist_ok=True)
    actions = []
    coverage = []
    for row in rows:
        manifest = catalog[row["session"]]
        batch, details = inventory_for(row, manifest)
        for action in batch:
            action["profile_valid"] = details["profile_valid"]
        actions.extend(batch)
        coverage.append({"workload": row["workload"], "session": row["session"],
                         "replay_status": row["status"],
                         "cpu_seconds": round(sum(action["cpu_seconds"] for action in batch), 6),
                         **details})
    (output / "actions.jsonl").write_text("".join(json.dumps(item, ensure_ascii=False) + "\n"
                                                   for item in actions))
    totals = defaultdict(lambda: {"actions": 0, "cpu_seconds": 0.0})
    executables = defaultdict(lambda: {"processes": 0, "cpu_seconds": 0.0})
    python_operation_totals = defaultdict(int)
    for action in actions:
        if not action["profile_valid"]:
            continue
        totals[action["category"]]["actions"] += 1
        totals[action["category"]]["cpu_seconds"] += action["cpu_seconds"]
        for process in action["processes"]:
            key = (process["category"], process["filename"])
            executables[key]["processes"] += 1
            executables[key]["cpu_seconds"] += process["cpu_seconds"]
        for operation in action["python_operations"]:
            python_operation_totals[operation["category"]] += 1
    by_workload = defaultdict(lambda: {"sessions": 0, "passed": 0, "valid_profiles": 0,
                                   "observed_tools": 0, "expected_tools": 0, "cpu_seconds": 0.0})
    for item in coverage:
        grouped = by_workload[item["workload"]]
        grouped["sessions"] += 1
        grouped["passed"] += item["replay_status"] == "passed"
        grouped["valid_profiles"] += item["profile_valid"]
        grouped["observed_tools"] += item["observed_tools"]
        grouped["expected_tools"] += item["expected_tools"]
        if item["profile_valid"]:
            grouped["cpu_seconds"] += item["cpu_seconds"]
    summary = {"coverage": coverage,
               "sample_size": len(coverage),
               "valid_profiles": sum(item["profile_valid"] for item in coverage),
               "by_workload": dict(sorted(by_workload.items())),
               "tool_categories": [{"category": key, **value} for key, value in sorted(totals.items())],
               "python_operation_categories": [{"category": key, "static_call_sites": count}
                                               for key, count in sorted(python_operation_totals.items())],
               "process_categories": [{"category": key[0], "executable": key[1], **value}
                                      for key, value in sorted(executables.items())]}
    save(output / "summary.json", summary)
    analysis = family_analysis(actions, summary)
    save(output / "tool-family-analysis.json", analysis)
    family_lines = ["# Tool family analysis", "",
                    f"Based on {analysis['valid_profiles']} valid CPU profiles from {analysis['sample_size']} completed sessions.",
                    "Tool-call families assign each action to one primary family. Process families regroup the same CPU by executable.",
                    "Python operation counts are static call sites and have no per-function CPU attribution.", "",
                    "## Sessions by workload", "",
                    "| Workload | Sessions | Valid profiles | Tool actions | Guest CPU seconds |",
                    "|---|---:|---:|---:|---:|"]
    for workload, item in analysis["workloads"].items():
        family_lines.append(f"| {workload} | {item['sessions']} | {item['valid_profiles']} | "
                            f"{item['observed_tools']} | {item['cpu_seconds']:.3f} |")
    family_lines += ["", "## Tool-call families", "",
                     "| Family | Actions | Guest CPU seconds | Share |",
                     "|---|---:|---:|---:|"]
    for item in analysis["tool_call_families"]:
        family_lines.append(f"| {item['family']} | {item['actions']} | {item['cpu_seconds']:.3f} | "
                            f"{item['cpu_percent']:.1f}% |")
    workload_names = list(analysis["workloads"])
    family_lines += ["", "## Tool-call CPU by workload", "",
                     "| Family | " + " | ".join(workload_names) + " |",
                     "|---|" + "---:|" * len(workload_names)]
    for item in analysis["tool_call_families"]:
        family_lines.append("| " + item["family"] + " | " + " | ".join(
            f"{item['workloads'].get(workload, {}).get('cpu_seconds', 0):.3f}"
            for workload in workload_names) + " |")
    family_lines += ["", "## Executable families", "",
                     "| Family | Process windows | Guest CPU seconds |",
                     "|---|---:|---:|"]
    for item in analysis["process_families"]:
        family_lines.append(f"| {item['family']} | {item['process_windows']} | {item['cpu_seconds']:.3f} |")
    family_lines += ["", "## Python operations", "",
                     "| Family | Static call sites |", "|---|---:|"]
    for item in analysis["python_operation_families"]:
        family_lines.append(f"| {item['family']} | {item['static_call_sites']} |")
    family_lines += ["", "The JSON file contains subcategories, per-workload splits, top actions, executable names, and top Python calls."]
    (output / "TOOL_FAMILY_ANALYSIS.md").write_text("\n".join(family_lines) + "\n")
    lines = ["# Tool side CPU profiling", "",
             "CPU time is measured inside each tool call using guest scheduler events. Setup time is excluded.",
             "The full command, process tree IDs, and process CPU are in `actions.jsonl`.",
             "Category totals include sessions with valid CPU profiles only.", "",
             f"Sessions: {len(coverage)}; valid CPU profiles: {summary['valid_profiles']}.", "",
             "| Workload | Sessions | Passed | Valid CPU profiles | Tools | Guest CPU seconds |",
             "|---|---:|---:|---:|---:|---:|"]
    for name, item in summary["by_workload"].items():
        lines.append(f"| {name} | {item['sessions']} | {item['passed']} | "
                     f"{item['valid_profiles']} | {item['observed_tools']}/{item['expected_tools']} | "
                     f"{item['cpu_seconds']:.3f} |")
    lines += ["", "Per-session status, trace markers, and raw event paths are in `summary.json`."]
    lines += ["", "## Tool categories", "", "| Category | Calls | Guest CPU seconds |",
              "|---|---:|---:|"]
    for item in sorted(summary["tool_categories"], key=lambda value: -value["cpu_seconds"]):
        lines.append(f"| {item['category']} | {item['actions']} | {item['cpu_seconds']:.3f} |")
    lines += ["", "## Python operations", "",
              "These are static call sites in recovered Python source for the selected tool actions.",
              "They do not measure per-call CPU or prove that a branch ran. A source marked",
              "`possibly_modified` may differ from the code later executed.", "",
              "| Category | Call sites |", "|---|---:|"]
    for item in sorted(summary["python_operation_categories"], key=lambda value: -value["static_call_sites"]):
        lines.append(f"| {item['category']} | {item['static_call_sites']} |")
    lines += ["", "## Process categories", "", "| Category | Executable | Process windows | Guest CPU seconds |",
              "|---|---|---:|---:|"]
    for item in sorted(summary["process_categories"], key=lambda value: -value["cpu_seconds"]):
        lines.append(f"| {item['category']} | {item['executable']} | {item['processes']} | {item['cpu_seconds']:.3f} |")
    (output / "README.md").write_text("\n".join(lines) + "\n")
    selection_path = output / "selection.json"
    selection = json.loads(selection_path.read_text()) if selection_path.is_file() else None
    completed_ids = {row["session"] for row in rows}
    remaining = ([item for item in selection["sessions"] if item["session"] not in completed_ids]
                 if selection else [])
    replay_path = output / "replay-report.json"
    result = {"generated_at_utc": datetime.now(timezone.utc).isoformat(),
              "status": "partial" if remaining else "completed",
              "selected_sessions": selection["sample_size"] if selection else len(rows),
              "completed_sessions": len(rows), "remaining_sessions": remaining,
              "selection": selection,
              "replay_report": json.loads(replay_path.read_text()) if replay_path.is_file() else None,
              "profile_summary": summary, "tool_family_analysis": analysis, "actions": actions}
    save(output / "result.json", result)


def choose_sessions(inventory: list[dict], workloads: list[str], count: int,
                    seed: int, pinned: dict[str, str]) -> tuple[list[dict], dict[str, dict]]:
    pools = {workload: [] for workload in workloads}
    manifests = {}
    for item in inventory:
        workload = item["workload"]
        if workload not in pools:
            continue
        manifest = json.loads((CATALOG / item["manifest"]).read_text())
        plan = ROOT / "results-environment-preparation/fetch-setup" / workload / manifest["trace_id"]
        if not (plan / "setup.sh").is_file() or not (plan / "fetch-manifest.json").is_file():
            continue
        pools[workload].append(item)
        manifests[item["session"]] = manifest
    if count < len(workloads) or count > sum(map(len, pools.values())):
        raise ValueError(f"sample count must be between {len(workloads)} and "
                         f"{sum(map(len, pools.values()))}")
    rng = random.Random(seed)
    order = workloads.copy()
    rng.shuffle(order)
    quotas = {workload: 0 for workload in workloads}
    remaining = count
    while remaining:
        advanced = False
        for workload in order:
            if remaining and quotas[workload] < len(pools[workload]):
                quotas[workload] += 1
                remaining -= 1
                advanced = True
        if not advanced:
            raise ValueError("not enough prepared sessions for the requested sample")
    chosen = []
    for workload in workloads:
        pool = sorted(pools[workload], key=lambda item: item["session"])
        pin = pinned.get(workload)
        if pin and pin not in {item["session"] for item in pool}:
            raise ValueError(f"pinned session is unavailable for {workload}: {pin}")
        if pin:
            chosen.append(next(item for item in pool if item["session"] == pin))
            pool = [item for item in pool if item["session"] != pin]
        chosen.extend(rng.sample(pool, quotas[workload] - bool(pin)))
    return chosen, manifests


def replay_command(args, sessions: list[str], report_path: Path) -> list[str]:
    command = [sys.executable, str(ROOT / "test_replay.py"), "--microvm", "--shared-boot",
               str(args.shared_boot), "--process-profile", "--operational-only",
               "--discard-vm-disks", "--runs-dir", str(args.output_dir / "runs"),
               "--output", str(report_path), "--timeout", str(args.timeout),
               "--writable-mib", str(args.writable_mib), "--memory-mib", str(args.memory_mib),
               "--cpus", str(args.cpus)]
    if args.inference_endpoint:
        command += ["--inference-endpoint", args.inference_endpoint]
    else:
        command += ["--local-recorded-inference"]
    if args.kernel:
        command += ["--kernel", str(args.kernel)]
    if args.initramfs:
        command += ["--initramfs", str(args.initramfs)]
    for session in sessions:
        command += ["--session", session]
    return command


def summarize_rows(output_dir: Path, rows: list[dict]) -> None:
    catalog = {row["session"]: json.loads(Path(row["manifest"]).read_text()) for row in rows}
    summarize(output_dir, rows, catalog)


def merge_extension_report(output_dir: Path, selection: dict, extension_path: Path) -> int:
    report_path = output_dir / "replay-report.json"
    base = json.loads(report_path.read_text())
    extension = json.loads(extension_path.read_text())
    selected = {item["session"] for item in selection["sessions"]}
    rows = list(base.get("sessions", []))
    known = {row["session"] for row in rows}
    added = 0
    for row in extension.get("sessions", []):
        session = row["session"]
        if session not in selected:
            raise ValueError(f"extension returned session outside saved selection: {session}")
        if session not in known:
            rows.append(row)
            known.add(session)
            added += 1
    if not added:
        return 0
    statuses = Counter(row["status"] for row in rows)
    by_workload = defaultdict(Counter)
    for row in rows:
        by_workload[row["workload"]][row["status"]] += 1
    base.update({"sessions": rows, "total": selection["sample_size"], "completed": len(rows),
                 "in_progress": len(rows) < selection["sample_size"],
                 "status_counts": dict(statuses),
                 "by_workload": {name: dict(counts) for name, counts in sorted(by_workload.items())},
                 "all_replays_proven": len(rows) == selection["sample_size"]
                                       and statuses == {"passed": len(rows)}})
    save(report_path, base)
    summarize_rows(output_dir, rows)
    return added


def extend_existing(args, parser: argparse.ArgumentParser) -> int:
    output = args.output_dir
    selection_path = output / "selection.json"
    report_path = output / "replay-report.json"
    try:
        selection = json.loads(selection_path.read_text())
        report = json.loads(report_path.read_text())
    except (OSError, ValueError) as exc:
        parser.error(f"saved selection or replay report unavailable: {exc}")
    selected = {item["session"] for item in selection["sessions"]}
    completed = {row["session"] for row in report.get("sessions", [])}
    if not completed <= selected or len(completed) != len(report.get("sessions", [])):
        parser.error("saved replay report must contain unique sessions from the selection")
    if args.extend_unrun <= 0:
        parser.error("--extend-unrun must be positive")
    targets = [name for name in WORKLOADS if not args.workload or name in args.workload]
    chosen = []
    for workload in targets:
        candidates = [item for item in selection["sessions"]
                      if item["workload"] == workload and item["session"] not in completed]
        chosen.extend(candidates[:args.extend_unrun])
    if not chosen:
        parser.error("no unrun sessions remain for the selected workloads")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    extension_prefix = output / f"extension-{len(completed):02d}-{stamp}"
    extension_selection = extension_prefix.with_name(extension_prefix.name + "-selection.json")
    extension_report = extension_prefix.with_name(extension_prefix.name + "-report.json")
    save(extension_selection, {"source_selection": str(selection_path.resolve()),
                               "completed_before": len(completed), "requested_per_workload": args.extend_unrun,
                               "sessions": chosen})
    print(f"Extending {len(completed)} completed sessions with {len(chosen)} unrun sessions:", flush=True)
    for item in chosen:
        print(item["session"], flush=True)
    print(f"Extension selection: {extension_selection.resolve()}", flush=True)
    if args.dry_run:
        return 0
    if not args.shared_boot.is_file():
        parser.error(f"shared boot image missing: {args.shared_boot}")
    command = replay_command(args, [item["session"] for item in chosen], extension_report)
    child = subprocess.Popen(command, cwd=ROOT)
    last_count = -1
    try:
        while child.poll() is None:
            if extension_report.is_file():
                extension = json.loads(extension_report.read_text())
                count = len(extension.get("sessions", []))
                if count != last_count:
                    added = merge_extension_report(output, selection, extension_report)
                    if added:
                        print(f"Merged {added} new session(s) into {report_path}", flush=True)
                    last_count = count
            time.sleep(2)
    except KeyboardInterrupt:
        child.terminate()
        try:
            child.wait(timeout=30)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
        print("Interrupted; preserving completed session results.", flush=True)
    if extension_report.is_file():
        added = merge_extension_report(output, selection, extension_report)
        if added:
            print(f"Merged {added} new session(s) into {report_path}", flush=True)
    print(f"Combined report: {report_path.resolve()}", flush=True)
    return child.returncode or 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "tool-side-profile")
    parser.add_argument("--summarize-existing", action="store_true",
                        help="rebuild reports from output-dir/replay-report.json without booting VMs")
    parser.add_argument("--session", action="append", metavar="WORKLOAD=SESSION",
                        help="pin a session into its workload's random sample; may be repeated")
    parser.add_argument("--workload", action="append", choices=WORKLOADS,
                        help="restrict the sample to this workload; may be repeated")
    parser.add_argument("--count", type=int, default=50,
                        help="distinct sessions to profile (default: 50, balanced across workloads)")
    parser.add_argument("--seed", type=int,
                        help="repeat a random selection; default generates and saves a fresh seed")
    parser.add_argument("--dry-run", action="store_true",
                        help="save and print the selection without starting VMs")
    parser.add_argument("--extend-unrun", type=int, metavar="N",
                        help="run N untested sessions per workload from output-dir/selection.json and append results")
    parser.add_argument("--shared-boot", type=Path, default=ROOT / "results-environment-preparation/shared-boot/disk-py312.ext4")
    parser.add_argument("--kernel", type=Path)
    parser.add_argument("--initramfs", type=Path)
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--writable-mib", type=int, default=16384)
    parser.add_argument("--memory-mib", type=int, default=2048)
    parser.add_argument("--cpus", type=int, default=2)
    parser.add_argument("--inference-endpoint", help="remote inference URL; default starts local recorded trace server")
    args = parser.parse_args()
    if args.summarize_existing:
        report_path = args.output_dir / "replay-report.json"
        if not report_path.is_file():
            parser.error(f"existing replay report missing: {report_path}")
        rows = json.loads(report_path.read_text()).get("sessions", [])
        catalog = {row["session"]: json.loads(Path(row["manifest"]).read_text()) for row in rows}
        summarize(args.output_dir, rows, catalog)
        print("Wrote", args.output_dir / "README.md", flush=True)
        return 0
    if args.extend_unrun is not None:
        if args.seed is not None or args.session:
            parser.error("--extend-unrun uses the saved selection; omit --seed and --session")
        return extend_existing(args, parser)
    pinned = {}
    for value in args.session or []:
        workload, separator, session = value.partition("=")
        if not separator or workload not in WORKLOADS or not session:
            parser.error("--session must be WORKLOAD=SESSION for one of " + ", ".join(WORKLOADS))
        pinned[workload] = session
    workloads = [name for name in WORKLOADS if not args.workload or name in args.workload]
    if set(pinned) - set(workloads):
        parser.error("pinned session's workload is excluded by --workload")
    inventory = json.loads((CATALOG / "inventory.json").read_text())
    seed = args.seed if args.seed is not None else secrets.randbits(64)
    try:
        chosen, manifests = choose_sessions(inventory, workloads, args.count, seed, pinned)
    except (OSError, ValueError, KeyError) as exc:
        parser.error(str(exc))
    args.output_dir.mkdir(parents=True, exist_ok=True)
    selection_path = args.output_dir / "selection.json"
    save(selection_path, {"seed": seed, "pool_size": len(manifests),
                          "sample_size": len(chosen), "per_workload": {
                              workload: sum(item["workload"] == workload for item in chosen)
                              for workload in workloads},
                          "sessions": [{"workload": item["workload"], "session": item["session"],
                                        "trace_id": manifests[item["session"]]["trace_id"]}
                                       for item in chosen]})
    print(f"Selected {len(chosen)} sessions (seed {seed}); selection: {selection_path}", flush=True)
    for item in chosen:
        print(item["session"], flush=True)
    if args.dry_run:
        return 0
    if not args.shared_boot.is_file():
        parser.error(f"shared boot image missing: {args.shared_boot}")
    catalog = {item["session"]: manifests[item["session"]] for item in chosen}
    report_path = args.output_dir / "replay-report.json"
    command = replay_command(args, [item["session"] for item in chosen], report_path)
    print(f"Profiling {len(chosen)} complete sessions; report: {report_path}", flush=True)
    result = subprocess.run(command, cwd=ROOT, check=False)
    if report_path.is_file():
        report = json.loads(report_path.read_text())
        rows = report.get("sessions", report.get("rows", []))
        if isinstance(rows, list):
            summarize(args.output_dir, rows, catalog)
            print("Wrote", args.output_dir / "README.md", flush=True)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
