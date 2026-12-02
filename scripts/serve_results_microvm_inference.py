#!/usr/bin/env python3
"""Serve recorded results inference and the associated tool actions over HTTP."""
import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener


def load_workflow(path):
    manifest = json.loads(path.read_text())
    turns = []
    for event in manifest["events"]:
        if event["kind"] == "inference":
            turns.append({"turn": len(turns) + 1, "step": event["step"],
                          "phase": event["phase"], "inference_seconds": event["seconds"],
                          "recording": event.get("recording"), "actions": []})
        else:
            if not turns:
                raise ValueError(f"{path}: tool action precedes first inference")
            turns[-1]["actions"].append(event)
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
            self.send_json(200, {"ok": True, "sessions": len(self.server.workflows)})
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
        time.sleep(result["inference_seconds"])
        self.send_json(200, result)

    def log_message(self, format, *args):
        pass


class InferenceServer(ThreadingHTTPServer):
    request_queue_size = 512

    def __init__(self, address, manifests):
        self.workflows = {}
        for path in manifests:
            session, trace_id, turns = load_workflow(path)
            if session in self.workflows:
                raise ValueError(f"duplicate session: {session}")
            self.workflows[session] = trace_id, turns
        super().__init__(address, InferenceHandler)


class InferenceRelay(InferenceHandler):
    """Forward guest inference requests to a fixed origin from an isolated TAP."""

    def do_POST(self):
        if self.path != "/v1/inference":
            self.send_json(404, {"error": "not found"})
            return
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 65536:
                raise ValueError
        except (TypeError, ValueError):
            self.send_json(400, {"error": "invalid inference body size"})
            return
        request = Request(self.server.endpoint, self.rfile.read(size),
                          {"Content-Type": "application/json"})
        try:
            with build_opener(ProxyHandler({})).open(request, timeout=900) as response:
                status, payload = response.status, json.load(response)
        except HTTPError as exc:
            status, payload = exc.code, {"error": "inference origin rejected the request"}
        except (OSError, URLError, ValueError):
            status, payload = 502, {"error": "inference origin unavailable"}
        self.send_json(status, payload)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", type=Path, help="builder output directory containing inventory.json")
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()
    inventory = json.loads((args.catalog / "inventory.json").read_text())
    with InferenceServer((args.host, args.port), [args.catalog / row["manifest"] for row in inventory]) as server:
        print(f"Serving {len(server.workflows)} replay sessions on {args.host}:{args.port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
