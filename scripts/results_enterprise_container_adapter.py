"""Seed and call the EnterpriseOps MCP sidecars for one recorded session."""
import json
from pathlib import Path
import sys
import time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

HTTP = build_opener(ProxyHandler({}))
ROOT = Path("/enterprise-replay")


def post(endpoint, payload, headers, timeout=90):
    request = Request(endpoint, json.dumps(payload).encode(), headers={
        "Content-Type": "application/json", "Accept": "application/json, text/event-stream", **headers,
    })
    with HTTP.open(request, timeout=timeout) as response:
        body = response.read().decode()
        if response.headers.get_content_type() == "text/event-stream":
            body = next(line[6:] for line in body.splitlines() if line.startswith("data: "))
        return json.loads(body) if body else {}, response.headers


class Service:
    def __init__(self, name, configuration):
        self.url = f"http://{name}:{8003 if name == 'gym-calendar' else 8005}"
        self.headers = configuration["headers"].copy()
        self.sequence = 0
        sql = (ROOT / configuration["seed"]).read_text()
        database = "replay_session"
        post(self.url + "/api/seed-database", {"database_id": database, "name": "Recorded replay",
                                             "description": "Session seed", "sql_content": sql}, {}, timeout=1200)
        self.headers["x-database-id"] = database
        initialized = self.request("initialize", {
            "protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
            "clientInfo": {"name": "standalone-benchmark-executor", "version": "1.0.0"},
        })
        if "error" in initialized:
            raise RuntimeError(f"could not initialize {name}")
        post(self.url + "/mcp", {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
             self.headers)

    def request(self, method, params):
        self.sequence += 1
        data, headers = post(self.url + "/mcp", {"jsonrpc": "2.0", "id": self.sequence,
                                                "method": method, "params": params}, self.headers)
        if headers.get("mcp-session-id"):
            self.headers["mcp-session-id"] = headers["mcp-session-id"]
        return data


def main():
    plan = json.loads((ROOT / "config.json").read_text())
    services = {name: Service(name, config) for name, config in plan["services"].items()}
    routes = iter(plan["routes"])
    for line in sys.stdin:
        event = json.loads(line)
        route = next(routes, None)
        if not route or route["tool"] != event["name"]:
            raise ValueError("tool event differs from EnterpriseOps recorded routing")
        started = time.process_time()
        try:
            response = services[route["service"]].request("tools/call", {
                "name": event["name"], "arguments": event["arguments"],
            })
            output = {"success": True, "result": response.get("result"), "error": response.get("error")}
        except HTTPError as exc:
            with exc:
                output = {"success": False, "error": f"MCP request failed: {exc.code} - {exc.read().decode()}"}
        print(json.dumps({"output": output, "cpu_seconds": time.process_time() - started}), flush=True)
    if next(routes, None):
        raise ValueError("EnterpriseOps replay finished before all recorded tool actions")


if __name__ == "__main__":
    main()
