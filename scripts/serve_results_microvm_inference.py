#!/usr/bin/env python3
"""Serve recorded results inference and the associated tool actions over HTTP."""
import argparse
import json
import math
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def load_workflow(path):
    manifest = json.loads(path.read_text())
    turns = []
    events = manifest["events"]
    for index, event in enumerate(events):
        wait_after = index + 1 < len(events) and event["step"] != events[index + 1]["step"]
        if event["kind"] == "inference":
            turns.append({"turn": len(turns) + 1, "step": event["step"],
                          "phase": event["phase"], "inference_seconds": event["seconds"],
                          "wait_after_inference": wait_after,
                          "recording": event.get("recording"), "actions": []})
        else:
            if not turns:
                raise ValueError(f"{path}: tool action precedes first inference")
            turns[-1]["actions"].append({**event, "wait_after_action": wait_after})
    if not turns:
        raise ValueError(f"{path}: no inference turns")
    for current, following in zip(turns, turns[1:]):
        current["next_phase"] = following["phase"]
    turns[-1]["done"] = True
    return manifest["session"], manifest["trace_id"], turns


class InferenceHandler(BaseHTTPRequestHandler):
    def send_json(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/healthz":
            self.send_json(200, {"ok": True, "sessions": len(self.server.workflows), "recorded_step_pacing": True,
                                 "network_delay_seconds": self.server.network_delay_seconds})
        else:
            self.send_json(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/v1/inference":
            self.send_json(404, {"error": "not found"})
            return
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 65536:
                raise ValueError("invalid body size")
            request = json.loads(self.rfile.read(size))
            session = request["instance_id"]
            trace_id = request["trace_id"]
            turn = request["turn"]
            if not isinstance(session, str) or not isinstance(trace_id, str) or type(turn) is not int:
                raise ValueError("invalid session, trace ID, or turn")
        except (KeyError, TypeError, ValueError):
            self.send_json(400, {"error": "invalid inference request"})
            return
        workflow = self.server.workflows.get(session)
        if workflow is None or workflow[0] != trace_id or not 1 <= turn <= len(workflow[1]):
            self.send_json(404, {"error": "unknown session, trace revision, or turn"})
            return
        result = workflow[1][turn - 1]
        time.sleep(result["inference_seconds"] + self.server.network_delay_seconds)
        self.send_json(200, result)

    def log_message(self, format, *args):
        pass


class InferenceServer(ThreadingHTTPServer):
    request_queue_size = 512

    def __init__(self, address, manifests, network_delay_seconds=0.0):
        self.network_delay_seconds = network_delay_seconds
        self.workflows = {}
        for path in manifests:
            session, trace_id, turns = load_workflow(path)
            if session in self.workflows:
                raise ValueError(f"duplicate session: {session}")
            self.workflows[session] = trace_id, turns
        super().__init__(address, InferenceHandler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", type=Path, help="builder output directory containing inventory.json")
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--workload", action="append", help="serve only this workload, repeatable")
    parser.add_argument("--network-delay-ms", type=float, default=0,
                        help="additional delay per inference request, in milliseconds")
    args = parser.parse_args()
    if not math.isfinite(args.network_delay_ms) or args.network_delay_ms < 0:
        parser.error("network delay must be finite and nonnegative")
    inventory = json.loads((args.catalog / "inventory.json").read_text())
    if args.workload:
        unknown = set(args.workload) - {row["workload"] for row in inventory}
        if unknown:
            parser.error(f"workloads missing from catalog: {', '.join(sorted(unknown))}")
        inventory = [row for row in inventory if row["workload"] in args.workload]
    with InferenceServer((args.host, args.port), [args.catalog / row["manifest"] for row in inventory],
                         args.network_delay_ms / 1000) as server:
        print(f"Serving {len(server.workflows)} replay sessions on {args.host}:{server.server_port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
