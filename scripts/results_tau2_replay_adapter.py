#!/usr/local/bin/python3
"""Run a tau2 trace against its seeded, local simulator."""
import contextlib
import importlib
import json
import sys
import time
from pathlib import Path

from tau2.data_model.message import ToolCall


def main():
    config = json.loads(Path("/app/replay-task.json").read_text())
    with contextlib.redirect_stdout(sys.stderr):
        domain = importlib.import_module(f"tau2.domains.{config['domain']}.environment")
        task = next(task for task in domain.get_tasks("base") if task.id == config["task"])
        environment = domain.get_environment()
        state = task.initial_state
        if state:
            environment.set_state(
                state.initialization_data, state.initialization_actions, state.message_history or [],
            )
        customer_ids = config.get("localized_customer_ids", [])
        if customer_ids:
            from tau2.data_model.voice_personas import ALL_PERSONAS

            name = ALL_PERSONAS[config["persona"]].display_name
            for customer_id in customer_ids:
                environment.tools.get_customer_by_id(customer_id).full_name = name

    for index, line in enumerate(sys.stdin):
        event = json.loads(line)
        requestor = ("user" if environment.user_tools is not None
                     and environment.user_tools.has_tool(event["name"])
                     else "assistant")
        call = ToolCall.model_validate({"id": f"replay_{index}",
                                        "name": event["name"],
                                        "arguments": event["arguments"],
                                        "requestor": requestor})
        before = time.process_time()
        with contextlib.redirect_stdout(sys.stderr):
            response = environment.get_response(call)
        print(json.dumps({
            "output": response.content,
            "tool_error": response.error,
            "cpu_seconds": time.process_time() - before,
        }), flush=True)

if __name__ == "__main__":
    main()
