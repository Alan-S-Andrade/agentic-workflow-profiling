#!/usr/bin/env python3
"""SWE-bench microVM scale experiment with remote trace-backed inference.

Runs 1, 2, 4, 8, 16, 32, 64, and 128 simultaneous Cloud Hypervisor sessions.
The VM contains only the official SWE-bench environment.  At runtime its guest
agent requests one turn at a time from a remote inference service, executes the
returned tool calls locally, and powers itself off when the service marks the
trajectory complete.  No trajectory, replay manifest, or simulated inference
delay is copied into a VM or the shared rootfs.

The remote service contract is intentionally small and trace-friendly:

  POST /v1/inference
  {"instance_id": "...", "session_id": "...", "turn": 1}
  {"turn": 1, "commands": ["..."], "done": false,
   "inference_seconds": 0.0}

``inference_seconds`` carries the recorded inference duration. With
``--replay-inference-latency`` the guest waits out the remaining duration after
the network request.
"""
from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import http.server
import ipaddress
import json
import math
import os
import random
import re
import select
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path


ROOT = Path(__file__).resolve().parent
DEFAULT_STAGES = (1, 2, 4, 8, 16, 32, 64, 128)
DEFAULT_INFERENCE_ENDPOINT = "http://130.127.133.251:8080/v1/inference"
DEFAULT_TRACE_ROOT = ROOT / "yig"


class MemoryGuard(Exception):
    """Admission stopped before the host reached the configured OOM guard."""
GUEST_INFERENCE = r'''#!/usr/bin/env python3
import base64, json, os, resource, subprocess, sys, tempfile, time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
MAX_CAPTURE = 65536
PROFILE_SHELL = os.environ.get('MICROVM_PROFILE_SHELL') == '1'
def command(cmd):
    begun = time.time()
    start_monotonic = time.monotonic()
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        argv = ["chroot", "/rw", "/bin/bash", "-lc", "cd /testbed && " + cmd]
        shell_records = []
        if PROFILE_SHELL:
            with tempfile.NamedTemporaryFile() as profile:
                argv[-1] = 'cd /testbed && kill -USR1 "$$" && ' + cmd
                wrapper = [sys.executable, '/usr/local/bin/profile-shell-commands.py',
                           '--output', profile.name, '--shell-gate', '--']
                result = subprocess.run(wrapper + argv, stdin=subprocess.DEVNULL, stdout=out, stderr=err, check=False)
                shell_records = [json.loads(line) for line in profile]
        else:
            result = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=err, check=False)
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        cpu_seconds = (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)
        osize, esize = out.tell(), err.tell(); out.seek(0); err.seek(0)
        return {'command': cmd, 'started_at': begun, 'finished_at': time.time(), 'elapsed_seconds': time.monotonic() - start_monotonic, 'cpu_seconds': cpu_seconds, 'returncode': result.returncode, 'stdout': out.read(MAX_CAPTURE).decode('utf-8', 'replace'), 'stderr': err.read(MAX_CAPTURE).decode('utf-8', 'replace'), 'stdout_truncated': osize > MAX_CAPTURE, 'stderr_truncated': esize > MAX_CAPTURE}, shell_records
def request_turn(endpoint, instance_id, session_id, turn, timeout):
    payload = json.dumps({'instance_id': instance_id, 'session_id': session_id, 'turn': turn}).encode()
    request = Request(endpoint, data=payload, headers={'Content-Type': 'application/json', 'Accept': 'application/json'}, method='POST')
    max_attempts = 7
    last_error = None
    for attempt in range(max_attempts):
        try:
            with urlopen(request, timeout=timeout) as response:
                result = json.loads(response.read().decode('utf-8'))
            if not isinstance(result, dict):
                raise ValueError('remote inference response must be a JSON object')
            if int(result.get('turn', turn)) != turn:
                raise ValueError('remote inference returned an unexpected turn')
            commands = result.get('commands', [])
            if not isinstance(commands, list) or not all(isinstance(item, str) for item in commands):
                raise ValueError('remote inference response commands must be a string list')
            return result
        except HTTPError as exc:
            if exc.code not in (408, 429) and exc.code < 500:
                raise RuntimeError('remote inference request failed: ' + str(exc)) from exc
            last_error = exc
        except (URLError, TimeoutError, OSError, ValueError) as exc:
            last_error = exc
        if attempt + 1 < max_attempts:
            time.sleep(min(8.0, 0.5 * (2 ** attempt)))
    raise RuntimeError('remote inference request failed after retries: ' + str(last_error)) from last_error
def main():
    instance_id = os.environ['MICROVM_INSTANCE_ID']; session_id = os.environ['MICROVM_SESSION_ID']
    endpoint = os.environ['MICROVM_INFERENCE_ENDPOINT']; timeout = float(os.environ.get('MICROVM_INFERENCE_TIMEOUT', '120'))
    max_turns = int(os.environ.get('MICROVM_MAX_TURNS', '1000'))
    replay_latency = os.environ.get('MICROVM_REPLAY_INFERENCE_LATENCY') == '1'
    replay = Path('/rw/replay'); replay.mkdir(parents=True, exist_ok=True)
    tool_records = (replay / 'guest-tools.jsonl').open('w'); turn_records = (replay / 'guest-turns.jsonl').open('w')
    failures = tools = 0; turn = 1
    gate = os.environ.get('MICROVM_REACTIVE_GATE')
    serial_path = ('/dev/hvc0' if gate else
                   '/dev/ttyAMA0' if os.uname().machine in ('aarch64', 'arm64') else '/dev/ttyS0')
    serial = open(serial_path, 'w', buffering=1)
    wake_gate = os.environ.get('MICROVM_REACTIVE_WAKE_GATE')
    turn_gate = os.environ.get('MICROVM_REACTIVE_TURN_GATE')
    def await_gate(url):
        while True:
            try:
                with urlopen(url, timeout=10) as response:
                    if response.status == 204:
                        return
            except (URLError, TimeoutError):
                # A paused VM can wake with an expired gate connection.
                pass
            time.sleep(0.2)
    def event(kind, **fields):
        row = {'timestamp': time.time(), 'kind': kind, 'turn': turn, **fields}
        serial.write('REACTIVE_EVENT ' + base64.b64encode(json.dumps(row).encode()).decode() + '\n')
    try:
      if gate:
        await_gate(gate)
      idle_every = int(os.environ.get('MICROVM_IDLE_EVERY') or '0')
      idle_seconds = float(os.environ.get('MICROVM_IDLE_SECONDS') or '0')
      while turn <= max_turns:
        if idle_every and turn > 1 and (turn - 1) % idle_every == 0:
            if wake_gate:
                marker = replay / 'checkpoint-probe'
                token = os.urandom(32)
                marker.write_bytes(token)
            if gate:
                event('waiting_user')
            if turn_gate:
                await_gate(turn_gate + '/' + str(turn))
            elif wake_gate:
                await_gate(wake_gate)
                if marker.read_bytes() != token:
                    raise RuntimeError('workspace did not survive checkpoint restore')
                event('restored_workspace_verified')
                wake_gate = None
            else:
                time.sleep(idle_seconds)
        if gate:
            event('waiting_inference')
        started = time.time(); inference_started = time.monotonic()
        serial.write('REPLAY_REQUEST ' + base64.b64encode(json.dumps({'turn': turn, 'timestamp': started}).encode()).decode() + '\n')
        response = request_turn(endpoint, instance_id, session_id, turn, timeout)
        if replay_latency and response.get('inference_seconds') is not None:
            time.sleep(max(0.0, float(response['inference_seconds']) - (time.monotonic() - inference_started)))
        inference_elapsed = time.monotonic() - inference_started
        serial.write('REPLAY_INFERENCE_DONE ' + base64.b64encode(json.dumps({'turn': turn, 'timestamp': time.time()}).encode()).decode() + '\n')
        turn_failures = 0
        tool_elapsed = 0.0
        for action, cmd in enumerate(response.get('commands', []), 1):
            if gate:
                event('tool_start', action=action)
            record, shell_records = command(cmd); record.update({'turn': turn, 'action': action}); tool_records.write(json.dumps(record) + '\n'); tool_records.flush()
            profile = {key: record[key] for key in ('turn', 'action', 'cpu_seconds', 'elapsed_seconds', 'returncode')}
            serial.write('REPLAY_TOOL ' + base64.b64encode(json.dumps(profile).encode()).decode() + '\n')
            for row in shell_records:
                row.update(turn=turn, action=action)
                serial.write('REPLAY_COMMAND ' + base64.b64encode(json.dumps(row).encode()).decode() + '\n')
            tool_elapsed += record['elapsed_seconds']
            if gate:
                event('tool_done', action=action, started_at=record['started_at'],
                      finished_at=record['finished_at'], elapsed_seconds=record['elapsed_seconds'],
                      returncode=record['returncode'])
            tools += 1; turn_failures += record['returncode'] != 0
        failures += turn_failures
        turn_record = {'turn': turn, 'started_at': started, 'finished_at': time.time(), 'inference_elapsed_seconds': inference_elapsed, 'server_inference_seconds': response.get('inference_seconds'), 'tool_commands': len(response.get('commands', [])), 'tool_failures': turn_failures}
        turn_record['tool_elapsed_seconds'] = tool_elapsed
        turn_record['done'] = bool(response.get('done', False))
        turn_records.write(json.dumps(turn_record) + '\n'); turn_records.flush()
        serial.write('REPLAY_TURN ' + base64.b64encode(json.dumps(turn_record).encode()).decode() + '\n')
        if response.get('done', False): break
        turn += 1
      else:
        raise RuntimeError('remote inference exceeded MICROVM_MAX_TURNS')
    except Exception as exc:
      error = {'instance_id': instance_id, 'turn': turn, 'error': str(exc)}
      serial.write('REPLAY_ERROR ' + base64.b64encode(json.dumps(error).encode()).decode() + '\n')
      raise
    finally:
      tool_records.close(); turn_records.close()
    if gate:
        event('replay_done')
    serial.write('REPLAY_DONE\n'); serial.close()
    (replay / 'summary.json').write_text(json.dumps({'instance_id': instance_id, 'session_id': session_id, 'inference_endpoint': endpoint, 'tools': tools, 'tool_failures': failures, 'turns': turn}, indent=2) + '\n')
if __name__ == '__main__': main()
'''
GUEST_FETCH = r'''#!/usr/bin/env python3
import os
import posixpath
import tarfile
from urllib.request import Request, urlopen

root = "/rw"
device = os.environ.get("MICROVM_ARTIFACT_DEVICE")
if device:
    source = open(device, "rb")
else:
    request = Request(os.environ["MICROVM_ARTIFACT_ENDPOINT"], headers={"Accept": "application/gzip"})
    source = urlopen(request, timeout=900)
with source as response:
    with tarfile.open(fileobj=response, mode="r|gz") as archive:
        for member in archive:
            name = posixpath.normpath(member.name).lstrip("/")
            if not name or name == ".":
                continue
            target = os.path.abspath(os.path.join(root, name))
            if os.path.commonpath((root, target)) != root:
                raise RuntimeError("artifact contains an unsafe path: " + member.name)
            # Preserve executable bits and ownership: the downloaded root is
            # the actual execution environment, not merely a data archive.
            archive.extract(member, root)
'''
GUEST_INIT = r'''#!/usr/bin/bash
mount -t proc proc /proc
mount -t sysfs sysfs /sys
mount -t devtmpfs devtmpfs /dev
mkdir -p /run /tmp /rw
mount -t tmpfs -o nosuid,nodev tmpfs /run
serial_dev=/dev/ttyS0
case "$(uname -m)" in aarch64|arm64) serial_dev=/dev/ttyAMA0 ;; esac
cmdline=$(cat /proc/cmdline)
getarg() { printf '%s\n' "$cmdline" | sed -n "s/.* $1=\([^ ]*\).*/\1/p"; }
instance_id=$(getarg microvm_instance)
session_id=$(getarg microvm_session)
inference_endpoint=$(getarg microvm_inference)
artifact_endpoint=$(getarg microvm_artifact)
guest_ip=$(getarg microvm_ip)
gateway_ip=$(getarg microvm_gateway)
inference_timeout=$(getarg microvm_timeout)
max_turns=$(getarg microvm_max_turns)
replay_latency=$(getarg microvm_replay_latency)
netdev=
for netpath in /sys/class/net/*; do
    name=${netpath##*/}
    if [ "$name" != lo ]; then netdev=$name; break; fi
done
if [ -z "$netdev" ] || [ -z "$guest_ip" ] || [ -z "$gateway_ip" ]; then
    echo "missing guest network configuration" >&2
    /usr/bin/busybox poweroff -f
    exit 2
fi
ip_bin=/sbin/ip
[ -x "$ip_bin" ] || ip_bin=/usr/bin/ip
if ! "$ip_bin" link set lo up || ! "$ip_bin" link set "$netdev" up || ! "$ip_bin" addr add "$guest_ip/24" dev "$netdev" || ! "$ip_bin" route add default via "$gateway_ip"; then
    echo "guest network setup failed" >&2
    /usr/bin/busybox poweroff -f
    exit 3
fi
artifact_device=$(getarg microvm_artifact_device)
if [ -z "$artifact_endpoint" ] && [ -z "$artifact_device" ]; then
    echo "missing guest artifact endpoint" >&2
    /usr/bin/busybox poweroff -f
    exit 3
fi
mount -t tmpfs -o nosuid,nodev tmpfs /rw
mkdir -p /rw/proc /rw/sys /rw/dev /rw/replay /rw/tmp /rw/run
mount --bind /proc /rw/proc
mount --bind /sys /rw/sys
mount --bind /dev /rw/dev
export MICROVM_ARTIFACT_ENDPOINT="$artifact_endpoint"
export MICROVM_ARTIFACT_DEVICE="$artifact_device"
if [ -n "$artifact_device" ]; then
    for attempt in $(seq 1 100); do
        [ -b "$artifact_device" ] && break
        /usr/bin/busybox sleep 0.1
    done
    if [ ! -b "$artifact_device" ]; then
        echo "Local artifact disk $artifact_device did not appear" >&2
        echo "ARTIFACT_FETCH_FAILED" > "$serial_dev"
        /usr/bin/busybox poweroff -f
        exit 4
    fi
    echo "ARTIFACT_SOURCE_LOCAL" > "$serial_dev"
fi
if ! /usr/bin/python3 /usr/local/bin/fetch-swebench-artifact.py; then
    echo "ARTIFACT_FETCH_FAILED" > "$serial_dev"
    /usr/bin/busybox poweroff -f
    exit 4
fi
echo "ARTIFACT_READY" > "$serial_dev"
export MICROVM_REACTIVE_GATE="$(getarg microvm_reactive_gate)"
export MICROVM_REACTIVE_WAKE_GATE="$(getarg microvm_reactive_wake_gate)"
export MICROVM_REACTIVE_TURN_GATE="$(getarg microvm_reactive_turn_gate)"
export MICROVM_IDLE_EVERY="$(getarg microvm_idle_every)"
export MICROVM_IDLE_SECONDS="$(getarg microvm_idle_seconds)"
export MICROVM_PROFILE_SHELL="$(getarg microvm_profile_shell)"
if [ "$(getarg microvm_capacity_hold)" = 1 ]; then
    echo "CAPACITY_HELD" > "$serial_dev"
    /usr/bin/busybox sleep 86400
    /usr/bin/busybox poweroff -f
    exit 0
fi
TMPDIR=/rw/tmp MICROVM_INSTANCE_ID="$instance_id" MICROVM_SESSION_ID="$session_id" MICROVM_INFERENCE_ENDPOINT="$inference_endpoint" MICROVM_INFERENCE_TIMEOUT="${inference_timeout:-120}" MICROVM_MAX_TURNS="${max_turns:-1000}" MICROVM_REPLAY_INFERENCE_LATENCY="${replay_latency:-0}" /usr/bin/python3 /usr/local/bin/swebench-remote-inference.py
status=$?
    /usr/bin/busybox poweroff -f
exit "$status"
'''

GUEST_VSOCK_PROXY = r'''#!/usr/bin/python3
import select, socket, threading

LISTEN = ("127.0.0.1", 18080)
HOST_CID = 2
HOST_PORT = 5555

def relay(left, right):
    peers = (left, right)
    while True:
        readable, _, exceptional = select.select(peers, [], peers, 300)
        if exceptional or not readable:
            return
        for source in readable:
            data = source.recv(65536)
            if not data:
                return
            target = right if source is left else left
            target.sendall(data)

def handle(client):
    upstream = socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM)
    try:
        upstream.connect((HOST_CID, HOST_PORT))
        relay(client, upstream)
    except OSError as exc:
        print("vsock proxy connection failed:", exc, flush=True)
    finally:
        client.close()
        upstream.close()

server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
server.bind(LISTEN)
server.listen(256)
while True:
    client, _ = server.accept()
    threading.Thread(target=handle, args=(client,), daemon=True).start()
'''

GUEST_INIT_VSOCK = r'''#!/bin/sh
PATH=/usr/local/bin:/usr/bin:/bin:/sbin:/usr/sbin
export PATH
mount -t proc proc /proc
mount -t sysfs sysfs /sys
mount -t devtmpfs devtmpfs /dev
mkdir -p /run /tmp /rw
mount -t tmpfs -o nosuid,nodev tmpfs /run
if ! /sbin/modprobe vmw_vsock_virtio_transport; then
    echo "VSOCK_MODULE_LOAD_FAILED" > /dev/ttyAMA0
    /usr/bin/busybox poweroff -f
    exit 2
fi
ip_bin=/sbin/ip
[ -x "$ip_bin" ] || ip_bin=/usr/sbin/ip
if ! "$ip_bin" link set lo up; then
    echo "LOOPBACK_SETUP_FAILED" > /dev/ttyAMA0
    /usr/bin/busybox poweroff -f
    exit 2
fi
cmdline=$(cat /proc/cmdline)
getarg() { printf '%s\n' "$cmdline" | sed -n "s/.* $1=\([^ ]*\).*/\1/p"; }
instance_id=$(getarg microvm_instance)
session_id=$(getarg microvm_session)
inference_endpoint=$(getarg microvm_inference)
artifact_endpoint=$(getarg microvm_artifact)
inference_timeout=$(getarg microvm_timeout)
max_turns=$(getarg microvm_max_turns)
replay_latency=$(getarg microvm_replay_latency)
mount -t tmpfs -o nosuid,nodev tmpfs /rw
mkdir -p /rw/proc /rw/sys /rw/dev /rw/replay /rw/tmp /rw/run
mount --bind /proc /rw/proc
mount --bind /sys /rw/sys
mount --bind /dev /rw/dev
/usr/bin/python3 /usr/local/bin/vsock-http-proxy.py >/run/vsock-http-proxy.log 2>&1 &
proxy_pid=$!
sleep 0.2
if ! kill -0 "$proxy_pid" 2>/dev/null; then
    echo "VSOCK_PROXY_FAILED" > /dev/ttyAMA0
    /usr/bin/busybox poweroff -f
    exit 2
fi
export http_proxy=http://127.0.0.1:18080
export https_proxy=http://127.0.0.1:18080
export HTTP_PROXY=$http_proxy HTTPS_PROXY=$https_proxy
export no_proxy=localhost,127.0.0.1
export NO_PROXY=$no_proxy
export MICROVM_ARTIFACT_ENDPOINT=$artifact_endpoint
if ! /usr/bin/python3 /usr/local/bin/fetch-swebench-artifact.py; then
    echo "ARTIFACT_FETCH_FAILED" > /dev/ttyAMA0
    /usr/bin/busybox poweroff -f
    exit 4
fi
echo "ARTIFACT_READY" > /dev/ttyAMA0
if [ "$(getarg microvm_capacity_hold)" = 1 ]; then
    echo "CAPACITY_HELD" > /dev/ttyAMA0
    /usr/bin/busybox sleep 86400
    /usr/bin/busybox poweroff -f
    exit 0
fi
TMPDIR=/rw/tmp MICROVM_INSTANCE_ID="$instance_id" MICROVM_SESSION_ID="$session_id" MICROVM_INFERENCE_ENDPOINT="$inference_endpoint" MICROVM_INFERENCE_TIMEOUT="${inference_timeout:-120}" MICROVM_MAX_TURNS="${max_turns:-1000}" MICROVM_REPLAY_INFERENCE_LATENCY="${replay_latency:-0}" /usr/bin/python3 /usr/local/bin/swebench-remote-inference.py
status=$?
/usr/bin/busybox poweroff -f
exit "$status"
'''


def call(*args: str, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(list(map(str, args)), check=True, text=True, **kwargs)


def sudo(*args: str, **kwargs) -> subprocess.CompletedProcess:
    return call("sudo", "-n", *args, **kwargs)


def parse_cpu_list(raw: str) -> list[int]:
    result: list[int] = []
    for part in raw.split(","):
        if "-" in part:
            first, last = map(int, part.split("-", 1)); result.extend(range(first, last + 1))
        else:
            result.append(int(part))
    return sorted(set(result))


def cpuset() -> list[int]:
    """Return all CPUs available to this process unless explicitly overridden."""
    override = os.environ.get("MICROVM_CPUSET")
    if override:
        return parse_cpu_list(override)
    online = Path("/sys/devices/system/cpu/online")
    cpus = parse_cpu_list(online.read_text().strip()) if online.exists() else []
    affinity = sorted(os.sched_getaffinity(0))
    return sorted(set(cpus).intersection(affinity)) if cpus else affinity


def format_cpu_list(cpus: list[int]) -> str:
    if not cpus:
        raise RuntimeError("no CPUs are available for the microVM")
    ranges: list[str] = []
    start = previous = cpus[0]
    for cpu in cpus[1:]:
        if cpu == previous + 1:
            previous = cpu
            continue
        ranges.append(str(start) if start == previous else f"{start}-{previous}")
        start = previous = cpu
    ranges.append(str(start) if start == previous else f"{start}-{previous}")
    return ",".join(ranges)


def numa_nodes() -> list[Path]:
    nodes = sorted(Path("/sys/devices/system/node").glob("node[0-9]*"),
                   key=lambda p: int(p.name[4:]))
    if not nodes:
        raise RuntimeError("could not determine host NUMA nodes")
    return nodes


def _node_meminfo(node: Path) -> tuple[int, int]:
    text = (node / "meminfo").read_text()
    prefix = re.escape(node.name.replace("node", "Node "))
    total = re.search(rf"^{prefix} MemTotal:\s+(\d+) kB", text, re.M)
    available = re.search(rf"^{prefix} MemAvailable:\s+(\d+) kB", text, re.M)
    used = re.search(rf"^{prefix} MemUsed:\s+(\d+) kB", text, re.M)
    free = re.search(rf"^{prefix} MemFree:\s+(\d+) kB", text, re.M)
    if not total:
        raise RuntimeError(f"could not determine memory for {node.name}")
    total_bytes = int(total.group(1)) * 1024
    if available:
        used_bytes = total_bytes - int(available.group(1)) * 1024
    elif used:
        used_bytes = int(used.group(1)) * 1024
    elif free:
        used_bytes = total_bytes - int(free.group(1)) * 1024
    else:
        raise RuntimeError(f"could not determine used memory for {node.name}")
    return total_bytes, used_bytes


def numa_node_memory_bytes(node_id: int) -> tuple[int, int]:
    """Return total and used memory for one host NUMA node."""
    node = Path(f"/sys/devices/system/node/node{node_id}")
    if not node.is_dir():
        raise RuntimeError(f"NUMA node {node_id} does not exist")
    return _node_meminfo(node)


class CpuFrequencyController:
    """Temporarily clamp the CPUFreq policies belonging to two NUMA nodes."""

    def __init__(self, local_node: int, remote_node: int,
                 local_mhz: int, remote_mhz: int) -> None:
        self.local_node = local_node
        self.remote_node = remote_node
        self.targets = {local_node: local_mhz * 1000, remote_node: remote_mhz * 1000}
        self.changed: list[dict] = []

    @staticmethod
    def _write_pair(min_path: Path, max_path: Path,
                    target_min: int, target_max: int,
                    verify: bool = True) -> None:
        current_min = int(min_path.read_text().strip())
        if target_max < current_min:
            min_path.write_text(str(target_min))
            max_path.write_text(str(target_max))
        else:
            max_path.write_text(str(target_max))
            min_path.write_text(str(target_min))
        if verify and (int(min_path.read_text().strip()) != target_min or
                       int(max_path.read_text().strip()) != target_max):
            raise RuntimeError(f"CPUFreq policy did not accept {target_min}..{target_max} kHz")

    def apply(self) -> list[dict]:
        if os.geteuid() != 0:
            raise RuntimeError("remote-node frequency control requires root; run the client through sudo")
        node_cpus: dict[int, set[int]] = {}
        for node_id in self.targets:
            cpulist = Path(f"/sys/devices/system/node/node{node_id}/cpulist")
            if not cpulist.is_file():
                raise RuntimeError(f"NUMA node {node_id} has no readable CPU list")
            node_cpus[node_id] = set(parse_cpu_list(cpulist.read_text().strip()))
        if node_cpus[self.local_node] & node_cpus[self.remote_node]:
            raise RuntimeError("local and remote NUMA nodes report overlapping CPU lists")

        policy_root = Path("/sys/devices/system/cpu/cpufreq")
        policies = sorted(policy_root.glob("policy*"), key=lambda path: int(path.name[6:]))
        if not policies:
            raise RuntimeError(f"no CPUFreq policies found under {policy_root}")
        covered = {node_id: set() for node_id in self.targets}
        planned: list[dict] = []
        for policy in policies:
            related_path = policy / "related_cpus"
            if not related_path.is_file():
                raise RuntimeError(f"{policy} has no related_cpus attribute")
            policy_cpus = set(parse_cpu_list(related_path.read_text().strip()))
            owners = [node_id for node_id, cpus in node_cpus.items() if policy_cpus & cpus]
            if not owners:
                continue
            if len(owners) != 1 or not policy_cpus <= node_cpus[owners[0]]:
                raise RuntimeError(f"{policy} controls CPUs across NUMA node boundaries: {sorted(policy_cpus)}")
            node_id = owners[0]
            covered[node_id].update(policy_cpus)
            minimum = policy / "scaling_min_freq"
            maximum = policy / "scaling_max_freq"
            if not minimum.is_file() or not maximum.is_file():
                raise RuntimeError(f"{policy} does not expose writable frequency limits")
            target = self.targets[node_id]
            cpu_min = int((policy / "cpuinfo_min_freq").read_text().strip())
            cpu_max = int((policy / "cpuinfo_max_freq").read_text().strip())
            if not cpu_min <= target <= cpu_max:
                raise RuntimeError(f"{policy}: {target} kHz is outside supported range {cpu_min}..{cpu_max} kHz")
            available = policy / "scaling_available_frequencies"
            if available.is_file() and target not in {int(value) for value in available.read_text().split()}:
                raise RuntimeError(f"{policy}: {target} kHz is not an available frequency")
            planned.append({"policy": policy.name, "cpus": sorted(policy_cpus), "node": node_id,
                            "target_khz": target, "min_path": minimum, "max_path": maximum,
                            "old_min_khz": int(minimum.read_text().strip()),
                            "old_max_khz": int(maximum.read_text().strip())})
        for node_id, cpus in node_cpus.items():
            if covered[node_id] != cpus:
                missing = sorted(cpus - covered[node_id])
                raise RuntimeError(f"NUMA node {node_id} CPUs have no frequency policy: {missing}")

        try:
            for policy in planned:
                self.changed.append(policy)
                self._write_pair(policy["min_path"], policy["max_path"],
                                 policy["target_khz"], policy["target_khz"])
        except BaseException:
            self.restore()
            raise
        return [{key: value for key, value in policy.items()
                 if key not in {"min_path", "max_path"}} for policy in planned]

    def restore(self) -> None:
        pending = list(self.changed)
        observations = {}
        for attempt in range(5):
            for policy in reversed(pending):
                try:
                    self._write_pair(policy["min_path"], policy["max_path"],
                                     policy["old_min_khz"], policy["old_max_khz"],
                                     verify=False)
                except Exception as exc:
                    observations[policy["policy"]] = str(exc)
            pending = []
            for policy in self.changed:
                try:
                    actual = (int(policy["min_path"].read_text().strip()),
                              int(policy["max_path"].read_text().strip()))
                    if actual != (policy["old_min_khz"], policy["old_max_khz"]):
                        observations[policy["policy"]] = f"read back {actual[0]}..{actual[1]} kHz"
                        pending.append(policy)
                except Exception as exc:
                    observations[policy["policy"]] = str(exc)
                    pending.append(policy)
            if not pending:
                self.changed.clear()
                return
            time.sleep(0.05 * (attempt + 1))
        self.changed = pending
        raise RuntimeError("failed to restore CPU frequency limits: " + "; ".join(
            f"{policy['policy']}: {observations[policy['policy']]}" for policy in pending))


def proc_meminfo_bytes() -> dict[str, int]:
    values = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, _, raw = line.partition(":")
        fields = raw.split()
        if fields and fields[0].isdigit():
            values[key] = int(fields[0]) * (1024 if len(fields) > 1 and fields[1] == "kB" else 1)
    return values


def host_memory_bytes() -> int:
    return proc_meminfo_bytes().get("MemTotal", 0)


def host_used_bytes() -> int:
    memory = proc_meminfo_bytes()
    total, available = memory.get("MemTotal", 0), memory.get("MemAvailable", 0)
    return max(0, total - available)


def host_cpu_ticks() -> tuple[int, int, dict[str, dict[str, int]]]:
    """Return aggregate and per-core CPU ticks from /proc/stat."""
    aggregate = (0, 0)
    cores: dict[str, dict[str, int]] = {}
    for line in Path("/proc/stat").read_text().splitlines():
        fields = line.split()
        if not fields or (fields[0] != "cpu" and not re.fullmatch(r"cpu\d+", fields[0])):
            continue
        values = [int(value) for value in fields[1:]]
        # Linux already counts guest and guest_nice in user and nice.
        total = sum(values[:8])
        idle = sum(values[index] for index in (3, 4) if index < len(values))
        if fields[0] == "cpu":
            aggregate = (total, idle)
        else:
            cores[fields[0]] = {"total_ticks": total, "idle_ticks": idle}
    return aggregate[0], aggregate[1], cores


def host_resource_sample() -> dict:
    total, idle, cores = host_cpu_ticks()
    return {"timestamp": time.time(), "host_memory_used_bytes": host_used_bytes(),
            "host_memory_total_bytes": host_memory_bytes(),
            "host_cpu_total_ticks": total, "host_cpu_idle_ticks": idle,
            "host_cpu_cores": cores}


def swap_bytes() -> int:
    """Return configured swap capacity in bytes."""
    total = 0
    for line in Path("/proc/swaps").read_text().splitlines()[1:]:
        fields = line.split()
        if len(fields) >= 3:
            total += int(fields[2]) * 1024
    return total


def ensure_guest_initramfs(kernel: Path) -> Path:
    """Select an initramfs for the bootstrap VM.

    The guest environment is now a tmpfs populated from the remote artifact,
    so it does not use OverlayFS and does not require overlay.ko in initramfs.
    """
    requested = os.environ.get("MICROVM_INITRAMFS")
    if requested:
        initramfs = Path(requested).expanduser().resolve()
        if not initramfs.is_file():
            raise SystemExit(f"MICROVM_INITRAMFS is not a file: {initramfs}")
        return initramfs
    candidate = ROOT / "microvm-assets" / f"initrd-overlay-{os.uname().release}.img"
    if candidate.is_file():
        return candidate
    candidate = Path(f"/boot/initrd.img-{os.uname().release}")
    if candidate.is_file():
        return candidate
    raise SystemExit("no guest initramfs found; set MICROVM_INITRAMFS to a readable initramfs")


def filesystem_type(path: Path) -> str:
    return subprocess.check_output(["findmnt", "-T", str(path), "-no", "FSTYPE"], text=True).strip()


def cgroup_value(path: Path, field: str) -> int:
    try:
        return int((path / field).read_text().strip())
    except (FileNotFoundError, PermissionError, ValueError):
        return 0


def cpu_usage_usec(path: Path) -> int:
    try:
        match = re.search(r"^usage_usec\s+(\d+)$", (path / "cpu.stat").read_text(), re.M)
        return int(match.group(1)) if match else 0
    except (FileNotFoundError, PermissionError, ProcessLookupError):
        return 0


def pss_bytes(path: Path) -> int:
    try:
        pids = [int(x) for x in (path / "cgroup.procs").read_text().split()]
    except (FileNotFoundError, PermissionError):
        return 0
    total = 0
    for pid in pids:
        try:
            match = re.search(r"^Pss:\s+(\d+) kB", Path(f"/proc/{pid}/smaps_rollup").read_text(), re.M)
            total += int(match.group(1)) * 1024 if match else 0
        except (FileNotFoundError, PermissionError):
            pass
    return total


def process_pss_bytes(pid: int | None) -> int:
    if pid is None:
        return 0
    try:
        match = re.search(r"^Pss:\s+(\d+) kB", Path(f"/proc/{pid}/smaps_rollup").read_text(), re.M)
        return int(match.group(1)) * 1024 if match else 0
    except (FileNotFoundError, PermissionError, ProcessLookupError):
        return 0


def process_cpu_usec(pid: int | None) -> int:
    if pid is None:
        return 0
    try:
        raw = Path(f"/proc/{pid}/stat").read_text()
        fields = raw[raw.rfind(")") + 2:].split()
        ticks = int(fields[11]) + int(fields[12])
        return ticks * 1_000_000 // os.sysconf("SC_CLK_TCK")
    except (FileNotFoundError, PermissionError, ValueError, IndexError):
        return 0


def image_name(instance_id: str, architecture: str = "x86_64") -> str:
    if architecture not in {"x86_64", "arm64"}:
        raise ValueError(f"unsupported artifact architecture: {architecture}")
    return f"swebench/sweb.eval.{architecture}.{instance_id.replace('__', '_1776_').lower()}:latest"
def trace_workflow(trace: Path) -> tuple[str, list[dict]]:
    """Load one trajectory for the server; its contents never leave the server."""
    data = json.loads(trace.read_text())
    instance_id = data["instance_id"]
    assistant_turns = [message for message in data.get("messages", [])
                       if message.get("role") == "assistant" and message.get("tool_calls")]
    turns = []
    for index, timing in enumerate(data.get("step_timings", [])):
        commands = []
        calls = assistant_turns[index].get("tool_calls", []) if index < len(assistant_turns) else []
        for call_data in calls:
            function = call_data.get("function", {})
            if function.get("name") != "bash":
                continue
            arguments = function.get("arguments", {})
            try:
                arguments = json.loads(arguments) if isinstance(arguments, str) else arguments
                command = arguments["command"]
            except (KeyError, TypeError, json.JSONDecodeError) as exc:
                raise ValueError(f"invalid bash call in {trace}") from exc
            if isinstance(command, str):
                commands.append(command)
        turns.append({
            "commands": commands,
            "inference_seconds": float(timing.get("inference", {}).get("elapsed_s", 0.0)),
        })
    if not turns:
        raise ValueError(f"trajectory has no timed turns: {trace}")
    return instance_id, turns


def load_server_workflows(trace_root: Path) -> dict[str, list[dict]]:
    """Index one trace per instance ID for the remote trace-serving process."""
    workflows: dict[str, list[dict]] = {}
    for trace in sorted(trace_root.glob("*/results/*/*.traj.json")):
        instance_id, turns = trace_workflow(trace)
        workflows.setdefault(instance_id, turns)
    if not workflows:
        raise SystemExit(f"no SWE-bench trajectories found under {trace_root}")
    return workflows


class TraceRequestError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class TraceService:
    """Thread-safe, session-pinned access to the server's YIG trajectories."""

    def __init__(self, workflows: dict[str, list[dict]]) -> None:
        self.workflows = workflows
        self.sessions: dict[str, dict] = {}
        self.lock = threading.Lock()

    def instances(self) -> list[str]:
        return sorted(self.workflows)

    def artifact_image(self, instance_id: str, architecture: str = "x86_64") -> str:
        if instance_id not in self.workflows:
            raise TraceRequestError(404, "unknown instance_id")
        if architecture not in {"x86_64", "arm64"}:
            raise TraceRequestError(400, "arch must be x86_64 or arm64")
        return image_name(instance_id, architecture)
    def inference(self, request: object) -> dict:
        if not isinstance(request, dict):
            raise TraceRequestError(400, "request must be a JSON object")
        session_id = request.get("session_id")
        requested_instance = request.get("instance_id")
        turn = request.get("turn")
        if not isinstance(session_id, str) or not session_id:
            raise TraceRequestError(400, "session_id is required")
        if requested_instance is not None and not isinstance(requested_instance, str):
            raise TraceRequestError(400, "instance_id must be a string")
        if not isinstance(turn, int) or isinstance(turn, bool) or turn < 1:
            raise TraceRequestError(400, "turn must be a positive integer")
        with self.lock:
            state = self.sessions.get(session_id)
            if state is None:
                instance_id = requested_instance
                if not instance_id or instance_id not in self.workflows:
                    raise TraceRequestError(404, "unknown instance_id")
                state = {"instance_id": instance_id, "next_turn": 1, "responses": {}}
                self.sessions[session_id] = state
            elif requested_instance and requested_instance != state["instance_id"]:
                raise TraceRequestError(409, "session is already bound to another instance_id")
            if turn in state["responses"]:
                return state["responses"][turn]
            if turn != state["next_turn"]:
                raise TraceRequestError(409, f"expected turn {state['next_turn']}")
            turns = self.workflows[state["instance_id"]]
            if turn > len(turns):
                raise TraceRequestError(409, "trajectory is already complete")
            saved = turns[turn - 1]
            response = {
                "turn": turn,
                "commands": saved["commands"],
                "done": turn == len(turns),
                "inference_seconds": saved["inference_seconds"],
            }
            state["responses"][turn] = response
            state["next_turn"] += 1
            return response


class TraceRequestHandler(http.server.BaseHTTPRequestHandler):
    service: TraceService

    def _json(self, status: int, payload: object) -> None:
        encoded = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self) -> None:
        if self.path == "/healthz":
            self._json(200, {"ok": True, "instances": len(self.service.workflows)})
        elif self.path == "/v1/instances":
            self._json(200, {"instances": self.service.instances()})
        else:
            parsed = urllib.parse.urlsplit(self.path)
            match = re.fullmatch(r"/v1/artifacts/([^/]+)", parsed.path)
            if not match:
                self._json(404, {"error": "not found"})
                return
            instance_id = urllib.parse.unquote(match.group(1))
            try:
                query = urllib.parse.parse_qs(parsed.query)
                architecture = query.get("arch", ["x86_64"])[0]
                image = self.service.artifact_image(instance_id, architecture)
                self.stream_artifact(image)
            except TraceRequestError as exc:
                self._json(exc.status, {"error": str(exc)})
            except Exception as exc:
                print(f"artifact stream failed for {instance_id}: {exc}", flush=True)

    def stream_artifact(self, image: str) -> None:
        """Stream a Docker image export without creating a client-side file."""
        inspect = subprocess.run(
            ["sudo", "-n", "docker", "image", "inspect", image],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
        if inspect.returncode:
            pulled = subprocess.run(["sudo", "-n", "docker", "pull", image], check=False)
            if pulled.returncode:
                raise RuntimeError(f"Docker image is unavailable: {image}")
        container = subprocess.check_output(
            ["sudo", "-n", "docker", "create", image, "/bin/true"], text=True
        ).strip()
        exported = compressed = None
        byte_count = 0
        try:
            exported = subprocess.Popen(
                ["sudo", "-n", "docker", "export", container],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
            assert exported.stdout is not None
            compressed = subprocess.Popen(
                ["gzip", "-1"], stdin=exported.stdout, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            exported.stdout.close()
            assert compressed.stdout is not None
            self.send_response(200)
            self.send_header("Content-Type", "application/gzip")
            self.send_header("Content-Disposition", "attachment; filename=artifact.tar.gz")
            self.send_header("Connection", "close")
            self.end_headers()
            while True:
                chunk = compressed.stdout.read(1024 * 1024)
                if not chunk:
                    break
                self.wfile.write(chunk)
                byte_count += len(chunk)
            if compressed.wait() or exported.wait():
                raise RuntimeError(f"Docker export failed for {image}")
            print(f"streamed {byte_count} compressed bytes for {image}", flush=True)
        except (BrokenPipeError, ConnectionResetError):
            if compressed is not None:
                compressed.kill()
            if exported is not None:
                exported.kill()
        finally:
            if compressed is not None:
                compressed.stdout.close() if compressed.stdout else None
            if exported is not None:
                exported.stderr.close() if exported.stderr else None
            subprocess.run(
                ["sudo", "-n", "docker", "rm", "-f", container],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
            )

    def do_POST(self) -> None:
        if self.path != "/v1/inference":
            self._json(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "-1"))
            if length < 0 or length > 1_048_576:
                raise TraceRequestError(413, "request body is missing or too large")
            request = json.loads(self.rfile.read(length).decode("utf-8"))
            self._json(200, self.service.inference(request))
        except TraceRequestError as exc:
            self._json(exc.status, {"error": str(exc)})
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._json(400, {"error": f"invalid JSON request: {exc}"})
        except Exception as exc:
            self._json(500, {"error": f"server error: {exc}"})

    def log_message(self, format: str, *args: object) -> None:
        print(f"{self.address_string()} - {format % args}", flush=True)


class InferenceHTTPServer(http.server.ThreadingHTTPServer):
    request_queue_size = 512


def serve_traces(trace_root: Path, host: str, port: int) -> None:
    """Run the multithreaded origin service used by the microVM clients."""
    service = TraceService(load_server_workflows(trace_root))

    class Handler(TraceRequestHandler):
        pass

    Handler.service = service
    server = InferenceHTTPServer((host, port), Handler)
    server.daemon_threads = True
    print(f"serving {len(service.workflows)} YIG workflows on http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def catalog_url(inference_endpoint: str) -> str:
    """Derive the default instance catalog URL from the inference endpoint."""
    parsed = urllib.parse.urlsplit(inference_endpoint)
    path = parsed.path.rsplit("/", 1)[0] + "/instances"
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def artifact_url(inference_endpoint: str, instance_id: str,
                 template: str | None = None, architecture: str = "x86_64") -> str:
    """Build the remote artifact URL without copying any artifact locally."""
    if architecture not in {"x86_64", "arm64"}:
        raise SystemExit("--artifact-arch must be x86_64 or arm64")
    if template:
        try:
            url = template.format(instance_id=urllib.parse.quote(instance_id, safe=""),
                                  architecture=urllib.parse.quote(architecture, safe=""),
                                  arch=urllib.parse.quote(architecture, safe=""))
        except KeyError as exc:
            raise SystemExit("--artifact-endpoint-template may use {instance_id}, {arch}, and {architecture}") from exc
        parsed = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        query = [(key, value) for key, value in query if key != "arch"]
        query.append(("arch", architecture))
        return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path,
                                       urllib.parse.urlencode(query), parsed.fragment))
    parsed = urllib.parse.urlsplit(inference_endpoint)
    path = parsed.path.rsplit("/", 1)[0] + "/artifacts/" + urllib.parse.quote(instance_id, safe="")
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path,
                                   urllib.parse.urlencode({"arch": architecture}), ""))


def validate_inference_endpoint(endpoint: str) -> None:
    parsed = urllib.parse.urlsplit(endpoint)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or any(char.isspace() for char in endpoint):
        raise SystemExit("--inference-endpoint must be an http(s) URL without whitespace")


def fetch_json(url: str) -> object:
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"could not fetch remote inference metadata from {url}: {exc}") from exc


def load_instance_ids(inference_endpoint: str, catalog: str | None,
                      ids_file: Path | None, explicit_ids: list[str]) -> list[str]:
    """Load only instance identifiers; trajectory contents stay on the remote node."""
    values = list(explicit_ids)
    if ids_file:
        values.extend(line.strip() for line in ids_file.read_text().splitlines()
                      if line.strip() and not line.lstrip().startswith("#"))
    if not values:
        payload = fetch_json(catalog or catalog_url(inference_endpoint))
        if isinstance(payload, dict):
            payload = payload.get("instances", payload.get("instance_ids"))
        if not isinstance(payload, list):
            raise SystemExit("remote instance catalog must be a JSON list or an object with an 'instances' list")
        values = payload
    if not all(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.-]+", value) for value in values):
        raise SystemExit("remote instance identifiers must contain only letters, digits, '.', '_' or '-'")
    unique = list(dict.fromkeys(values))
    return unique


def cache_workspace_artifacts(cache_root: Path, endpoint: str,
                              instance_ids: list[str]) -> dict[str, str]:
    """Prepare read-only raw gzip disks before the timed experiment."""
    namespace = hashlib.sha256(endpoint.encode()).hexdigest()[:16]
    cache = (cache_root / namespace).resolve()
    cache.mkdir(parents=True, exist_ok=True)
    artifacts = {}
    for instance_id in instance_ids:
        disk = cache / f"{instance_id}.img"
        if disk.is_file():
            with disk.open("rb") as stream:
                if stream.read(2) != b"\x1f\x8b" or disk.stat().st_size % 4096:
                    raise RuntimeError(f"invalid cached workspace image: {disk}")
        else:
            print(f"Caching workspace for {instance_id}", flush=True)
            request = urllib.request.Request(artifact_url(endpoint, instance_id),
                                             headers={"Accept": "application/gzip"})
            with tempfile.TemporaryDirectory(prefix=".download-", dir=cache) as temp:
                partial = Path(temp) / "workspace.img"
                with urllib.request.urlopen(request, timeout=900) as response, partial.open("wb") as stream:
                    header = response.read(2)
                    if header != b"\x1f\x8b":
                        raise RuntimeError(f"workspace response for {instance_id} was not gzip")
                    stream.write(header)
                    while chunk := response.read(8 * 2**20):
                        if shutil.disk_usage(cache).free < len(chunk) + 2**30:
                            raise RuntimeError(f"insufficient workspace cache space on {cache}")
                        stream.write(chunk)
                    size = stream.tell()
                # Detect a broken export before publishing a persistent cache entry.
                with gzip.open(partial, "rb") as verify:
                    while verify.read(8 * 2**20):
                        pass
                with partial.open("rb+") as stream:
                    stream.truncate((size + 4095) // 4096 * 4096)
                os.replace(partial, disk)
        artifacts[instance_id] = str(disk)
    return artifacts


def prepare_guest(rootfs_tree: Path, rootfs: Path, slurm_vsock: bool = False) -> None:
    """Install the bootstrap runner and rebuild the shared base disk."""
    with tempfile.TemporaryDirectory(prefix="swebench-guest-") as temp:
        temp = Path(temp)
        runner, fetch, init = (temp / "swebench-remote-inference.py",
                               temp / "fetch-swebench-artifact.py", temp / "init")
        proxy = temp / "vsock-http-proxy.py"
        runner.write_text(GUEST_INFERENCE); fetch.write_text(GUEST_FETCH)
        init.write_text(GUEST_INIT_VSOCK if slurm_vsock else GUEST_INIT)
        targets = [
            (runner, rootfs_tree / "usr/local/bin/swebench-remote-inference.py"),
            (fetch, rootfs_tree / "usr/local/bin/fetch-swebench-artifact.py"),
            (init, rootfs_tree / "sbin/init"),
            (ROOT / "profile_shell_commands.py", rootfs_tree / "usr/local/bin/profile-shell-commands.py"),
        ]
        if slurm_vsock:
            proxy.write_text(GUEST_VSOCK_PROXY)
            targets.append((proxy, rootfs_tree / "usr/local/bin/vsock-http-proxy.py"))
        if slurm_vsock:
            (rootfs_tree / "usr/local/bin/swebench-local-replay.py").unlink(missing_ok=True)
            shutil.rmtree(rootfs_tree / "replay-manifests", ignore_errors=True)
            for source, destination in targets:
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, destination)
                destination.chmod(0o755)
        else:
            sudo("rm", "-f", str(rootfs_tree / "usr/local/bin/swebench-local-replay.py"))
            sudo("rm", "-rf", str(rootfs_tree / "replay-manifests"))
            for source, destination in targets:
                sudo("install", "-m", "0755", str(source), str(destination))
        for mountpoint in ("/rw", "/tmp"):
            destination = rootfs_tree / mountpoint.lstrip("/")
            if slurm_vsock:
                destination.mkdir(parents=True, exist_ok=True)
            else:
                sudo("install", "-d", "-m", "0755", str(destination))
        if not slurm_vsock and not (rootfs_tree / "sbin/ip").is_file() and not (rootfs_tree / "usr/sbin/ip").is_file():
            raise SystemExit("the guest rootfs needs iproute2 (/sbin/ip or /usr/sbin/ip) for remote inference networking")
        if slurm_vsock:
            rootfs.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(prefix="scale-rootfs-", suffix=".ext4", dir=os.environ.get("TMPDIR", "/tmp")) as image:
                image.truncate(2 * 1024**3)
                call("mkfs.ext4", "-F", "-q", "-b", "4096", "-d", str(rootfs_tree), image.name)
                partial = rootfs.with_name(rootfs.name + ".partial")
                call("cp", "--sparse=always", image.name, str(partial))
                os.replace(partial, rootfs)
        elif rootfs.exists():
            sudo("mkfs.ext4", "-F", "-q", "-d", str(rootfs_tree), str(rootfs))
        else:
            # Match the client setup's 2 GiB sparse bootstrap disk. Publish
            # the new image only after mkfs has populated it successfully.
            with tempfile.TemporaryDirectory(prefix=".scale-rootfs-", dir=rootfs.parent) as staging:
                image = Path(staging) / "bootstrap.ext4"
                with image.open("wb") as disk:
                    disk.truncate(2 * 1024**3)
                sudo("mkfs.ext4", "-F", "-q", "-d", str(rootfs_tree), str(image))
                image.chmod(0o644)
                os.replace(image, rootfs)


def default_uplink() -> str:
    for line in subprocess.check_output(["ip", "-4", "route", "show", "default"], text=True).splitlines():
        fields = line.split()
        if "dev" in fields:
            return fields[fields.index("dev") + 1]
    raise SystemExit("could not determine the host uplink; pass --network-interface")


class StageNetwork:
    """Give stage VMs a private bridge with NAT limited to the inference host."""

    def __init__(self, subnet: str, inference_endpoint: str, interface: str | None,
                 pid: int, sessions: list[int]) -> None:
        self.network = ipaddress.ip_network(subnet, strict=True)
        self.endpoint_ip = urllib.parse.urlsplit(inference_endpoint).hostname
        if not self.endpoint_ip:
            raise SystemExit("inference endpoint must include a host IP address")
        try:
            ipaddress.ip_address(self.endpoint_ip)
        except ValueError as exc:
            raise SystemExit("inference endpoint hostname must be an IP address so guests need no DNS") from exc
        hosts = list(self.network.hosts())
        if len(hosts) < len(sessions) + 1:
            raise SystemExit(f"--network-subnet {subnet} does not have enough guest addresses")
        self.gateway_ip = str(hosts[0])
        self.sessions = sessions
        self.uplink = interface or default_uplink()
        self.bridge = f"swebr{pid % 100000000:08d}"[:15]
        self.taps = {session: f"swet{pid % 1000000:06d}{session:03d}"[:15] for session in sessions}
        self.guest_ips = {session: str(hosts[index + 1]) for index, session in enumerate(sessions)}
        self.forwarding_before = Path("/proc/sys/net/ipv4/ip_forward").read_text().strip()
        self.rules: list[list[str]] = []
        self.ready = False

    def setup(self) -> None:
        prefix = self.network.prefixlen
        sudo("ip", "link", "add", self.bridge, "type", "bridge")
        sudo("ip", "addr", "add", f"{self.gateway_ip}/{prefix}", "dev", self.bridge)
        sudo("ip", "link", "set", self.bridge, "up")
        self.ready = True
        for session in self.sessions:
            tap = self.taps[session]
            sudo("ip", "tuntap", "add", "dev", tap, "mode", "tap", "user", str(os.getuid()))
            sudo("ip", "link", "set", tap, "master", self.bridge)
            sudo("ip", "link", "set", tap, "up")
        sudo("sysctl", "-w", "net.ipv4.ip_forward=1")
        nat_rule = ["-t", "nat", "-A", "POSTROUTING", "-s", str(self.network), "-d", self.endpoint_ip,
                    "-o", self.uplink, "-j", "MASQUERADE"]
        forward_out = ["-A", "FORWARD", "-i", self.bridge, "-o", self.uplink, "-d", self.endpoint_ip, "-j", "ACCEPT"]
        forward_in = ["-A", "FORWARD", "-i", self.uplink, "-o", self.bridge, "-s", self.endpoint_ip,
                      "-m", "conntrack", "--ctstate", "ESTABLISHED,RELATED", "-j", "ACCEPT"]
        for rule in (nat_rule, forward_out, forward_in):
            sudo("iptables", *rule)
            self.rules.append(rule)

    def config(self, session: int) -> dict[str, str]:
        return {"tap": self.taps[session], "ip": self.guest_ips[session],
                "gateway": self.gateway_ip, "mac": f"02:fc:00:{session // 256:02x}:{session % 256:02x}:01"}

    def close(self) -> None:
        if not self.ready:
            return
        for rule in reversed(self.rules):
            delete = rule.copy()
            delete[delete.index("-A")] = "-D"
            try:
                sudo("iptables", *delete)
            except subprocess.CalledProcessError:
                pass
        for tap in self.taps.values():
            try:
                sudo("ip", "link", "delete", tap)
            except subprocess.CalledProcessError:
                pass
        try:
            sudo("ip", "link", "delete", self.bridge)
        except subprocess.CalledProcessError:
            pass
        try:
            sudo("sysctl", "-w", f"net.ipv4.ip_forward={self.forwarding_before}")
        except subprocess.CalledProcessError:
            pass
        self.ready = False


class HostVsockTcpForwarder:
    """Forward a guest's HTTP proxy TCP stream over Cloud Hypervisor vsock."""

    def __init__(self, socket_path: Path, endpoint: str) -> None:
        parsed = urllib.parse.urlsplit(endpoint)
        self.host = parsed.hostname
        self.port = parsed.port or (443 if parsed.scheme == "https" else 80)
        if not self.host:
            raise ValueError("inference endpoint must include a host")
        self.path = Path(f"{socket_path}_5555")
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(str(self.path))
        self.listener.listen(256)
        self.listener.settimeout(1.0)
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def _serve(self) -> None:
        while not self.stopping.is_set():
            try:
                client, _ = self.listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _handle(self, client: socket.socket) -> None:
        upstream = None
        try:
            client.settimeout(30)
            header = bytearray()
            while not header.endswith(b"\r\n\r\n"):
                byte = client.recv(1)
                if not byte:
                    return
                header.extend(byte)
                if len(header) > 65536:
                    raise ValueError("HTTP proxy request headers exceed 64 KiB")
            lines = bytes(header).split(b"\r\n")
            method, target, version = lines[0].decode("ascii").split(" ", 2)
            parsed = urllib.parse.urlsplit(target)
            if parsed.scheme:
                if parsed.hostname != self.host or (parsed.port or self.port) != self.port:
                    raise ValueError(f"guest requested a different proxy destination: {target}")
                path = parsed.path or "/"
                if parsed.query:
                    path += "?" + parsed.query
                lines[0] = f"{method} {path} {version}".encode("ascii")
                header = bytearray(b"\r\n".join(lines))
            upstream = socket.create_connection((self.host, self.port), timeout=30)
            upstream.settimeout(None)
            client.settimeout(None)
            upstream.sendall(header)
            self._relay(client, upstream)
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            print(f"vsock HTTP forwarder error for {self.host}:{self.port}: {exc}", flush=True)
        finally:
            client.close()
            if upstream is not None:
                upstream.close()

    @staticmethod
    def _relay(left: socket.socket, right: socket.socket) -> None:
        while True:
            readable, _, exceptional = select.select((left, right), [], (left, right), 900)
            if exceptional or not readable:
                return
            for source in readable:
                data = source.recv(65536)
                if not data:
                    return
                (right if source is left else left).sendall(data)

    def close(self) -> None:
        self.stopping.set()
        self.listener.close()
        self.thread.join(timeout=2)
        self.path.unlink(missing_ok=True)


class VM:
    def __init__(self, run_dir: Path, session: int, manifest: dict,
                 memory_ceiling_mib: int, allow_swap: bool, slurm_vsock: bool = False,
                 numa_node: int | None = None, tiered_memory: bool = False,
                 guest_vcpus: int = 0, replay_inference_latency: bool = False,
                 capacity_hold: bool = False) -> None:
        self.run_dir, self.session, self.manifest = run_dir, session, manifest
        self.remote_session_id = uuid.uuid4().hex
        self.vm_dir = run_dir / "vms" / f"session-{session:03d}"; self.vm_dir.mkdir(parents=True)
        self.cgroup = Path(f"/sys/fs/cgroup/swebench-microvm-{os.getpid()}-{session}")
        self.memory_ceiling_mib = memory_ceiling_mib
        self.allow_swap = allow_swap
        self.slurm_vsock = slurm_vsock
        self.numa_node = numa_node if numa_node is not None else "all"
        self.tiered_memory = tiered_memory
        self.guest_vcpus = guest_vcpus
        self.replay_inference_latency = replay_inference_latency
        self.capacity_hold = capacity_hold
        runtime_root = Path(os.environ.get("MICROVM_VSOCK_DIR", "/tmp"))
        self.runtime_dir = runtime_root / f"vm-{os.getpid()}-{session:03d}"
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.forwarder: HostVsockTcpForwarder | None = None
        self.proc: subprocess.Popen | None = None
        self.reactive_telemetry = False

    @property
    def telemetry_path(self) -> Path:
        return self.vm_dir / ("telemetry.log" if getattr(self, "reactive_telemetry", False) else "serial.log")

    def prepare_cgroup(self) -> None:
        if self.slurm_vsock:
            return
        sudo("mkdir", "-p", str(self.cgroup))
        swap_limit = self.cgroup / "memory.swap.max"
        if swap_limit.exists() and not self.allow_swap:
            sudo("sh", "-c", f"echo 0 > {swap_limit}")

    def reactive_command(self, cpus: list[int]) -> list[str]:
        (self.cgroup / "cpuset.mems").write_text(str(self.numa_node))
        if (self.cgroup / "cpuset.mems.effective").read_text().strip() != str(self.numa_node):
            raise RuntimeError(f"cannot restrict VM {self.session} memory to node {self.numa_node}")
        return ["sh", "-ec", 'echo "$$" > "$1/cgroup.procs"; shift; exec "$@"',
                "vm-cgroup", str(self.cgroup), "taskset", "-c", format_cpu_list(cpus)]

    def start(self, rootfs: Path, kernel: Path, initramfs: Path | None,
              network: dict[str, str] | None, inference_endpoint: str,
              artifact_endpoint: str,
              inference_timeout: float, max_turns: int, slurm_vsock: bool = False,
              *, reactive_gate: str | None = None, reactive_cpus: list[int] | None = None,
              idle_every: int = 0, idle_seconds: float = 0,
              reactive_wake_gate: str | None = None, reactive_turn_gate: str | None = None,
              local_artifact: str | None = None, profile_shell: bool = False) -> None:
        cpus = reactive_cpus if reactive_cpus is not None else cpuset()
        self.reactive_telemetry = reactive_gate is not None
        cpu_arg = format_cpu_list(cpus)
        guest_vcpus = self.guest_vcpus or len(cpus)
        guest_cpu_arg = format_cpu_list(range(guest_vcpus))
        command = ["taskset", "-c", cpu_arg]
        if reactive_gate is not None:
            command = self.reactive_command(cpus)
        elif not self.tiered_memory:
            command.extend(["numactl", f"--membind={self.numa_node}"])
        command.extend(["cloud-hypervisor", "--kernel", str(kernel)])
        if initramfs is not None:
            command.extend(["--initramfs", str(initramfs)])
        command.extend(["--disk", f"path={rootfs},image_type=raw,readonly=on"])
        if local_artifact:
            if slurm_vsock:
                raise ValueError("the local artifact disk requires the TAP guest bootstrap")
            command.append(f"path={local_artifact},image_type=raw,readonly=on")
        serial_console = "ttyAMA0" if os.uname().machine in ("aarch64", "arm64") else "ttyS0"
        cmdline = (f"root=/dev/vda rootfstype=ext4 ro fsck.mode=skip init=/sbin/init console={serial_console} panic=-1 "
                   f"microvm_instance={self.manifest['instance_id']} microvm_session={self.remote_session_id} "
                   f"microvm_inference={inference_endpoint} microvm_artifact={artifact_endpoint} "
                   f"microvm_timeout={inference_timeout} microvm_max_turns={max_turns} "
                   f"microvm_replay_latency={int(self.replay_inference_latency)} "
                   f"microvm_capacity_hold={int(self.capacity_hold)}")
        if reactive_gate is not None:
            cmdline += f" microvm_reactive_gate={reactive_gate}/{self.session}"
        if idle_every:
            cmdline += f" microvm_idle_every={idle_every} microvm_idle_seconds={idle_seconds}"
        if reactive_wake_gate is not None:
            cmdline += f" microvm_reactive_wake_gate={reactive_wake_gate}/{self.session}"
        if reactive_turn_gate is not None:
            cmdline += f" microvm_reactive_turn_gate={reactive_turn_gate}/{self.session}"
        if local_artifact:
            cmdline += " microvm_artifact_device=/dev/vdb"
        if profile_shell:
            cmdline += " microvm_profile_shell=1"
        if slurm_vsock:
            vsock_path = self.runtime_dir / "vsock.sock"
            self.forwarder = HostVsockTcpForwarder(vsock_path, inference_endpoint)
            self.forwarder.start()
            command.extend(["--vsock", f"cid=3,socket={vsock_path}"])
        else:
            if network is None:
                raise ValueError("the network configuration is required outside --slurm-vsock mode")
            command.extend(["--net", f"tap={network['tap']},mac={network['mac']}"])
            cmdline += f" microvm_ip={network['ip']} microvm_gateway={network['gateway']}"
        command.extend(["--memory", "size=0", "--memory-zone", f"size={self.memory_ceiling_mib}M,id=mem0",
                        "--numa", f"guest_numa_id=0,cpus={guest_cpu_arg},memory_zones=mem0", "--cpus", f"boot={guest_vcpus},max={guest_vcpus}",
                        "--console", f"file={self.telemetry_path}" if self.reactive_telemetry else "off",
                        "--serial", f"file={self.vm_dir / 'serial.log'}",
                        "--api-socket", f"path={self.runtime_dir / 'api.sock'}", "--cmdline", cmdline])
        launched_at = time.time()
        self.proc = subprocess.Popen(command, stdout=(self.vm_dir / "vmm.stdout").open("w"), stderr=subprocess.STDOUT, start_new_session=True)
        stat = Path(f"/proc/{self.proc.pid}/stat").read_text()
        start_ticks = int(stat[stat.rfind(")") + 2:].split()[19])
        (self.vm_dir / "sandbox.json").write_text(json.dumps({
            "pid": self.proc.pid, "start_ticks": start_ticks,
            "launched_at": launched_at, "instance_id": self.manifest["instance_id"],
            "session": self.session, "remote_session_id": self.remote_session_id,
            "serial_path": str((self.vm_dir / "serial.log").resolve()),
            "telemetry_path": str(self.telemetry_path.resolve()),
            "local_artifact": local_artifact,
            "cpu_affinity": cpu_arg,
            "memory_policy": "default" if self.tiered_memory else f"bind:{self.numa_node}"},
            indent=2) + "\n")
        if not slurm_vsock and reactive_gate is None:
            sudo("sh", "-c", f"echo {self.proc.pid} > {self.cgroup}/cgroup.procs")

    def sample(self) -> dict:
        if self.slurm_vsock:
            pss = process_pss_bytes(self.proc.pid if self.proc else None)
            return {"timestamp": time.time(), "session": self.session, "instance_id": self.manifest["instance_id"],
                    "cgroup_memory_bytes": None, "pss_bytes": pss, "vmm_pss_bytes": pss,
                    "cpu_usage_usec": process_cpu_usec(self.proc.pid if self.proc else None)}
        return {"timestamp": time.time(), "session": self.session, "instance_id": self.manifest["instance_id"],
                "cgroup_memory_bytes": cgroup_value(self.cgroup, "memory.current"), "pss_bytes": pss_bytes(self.cgroup),
                "vmm_pss_bytes": pss_bytes(self.cgroup),
                "cpu_usage_usec": cpu_usage_usec(self.cgroup)}

    def done(self) -> bool:
        return self.proc is not None and self.proc.poll() is not None

    def read_jsonl(self, guest_path: str) -> list[dict]:
        marker_name = {"/replay/guest-turns.jsonl": "REPLAY_TURN",
                       "/replay/guest-tools.jsonl": "REPLAY_TOOL",
                       "/replay/shell-commands.jsonl": "REPLAY_COMMAND"}.get(guest_path)
        if marker_name is None:
            return []
        try:
            return [row for marker, row in decode_guest_telemetry(self.telemetry_path.read_bytes())
                    if marker == marker_name and row is not None]
        except FileNotFoundError:
            return []

    def guest_ready(self) -> bool:
        try:
            serial = (self.vm_dir / "serial.log").read_text(errors="replace")
        except FileNotFoundError:
            return False
        return "ARTIFACT_READY" in serial and "ARTIFACT_FETCH_FAILED" not in serial

    def capacity_held(self) -> bool:
        try:
            return "CAPACITY_HELD" in (self.vm_dir / "serial.log").read_text(errors="replace")
        except FileNotFoundError:
            return False

    def replay_complete(self) -> bool:
        try:
            return b"REPLAY_DONE" in self.telemetry_path.read_bytes()
        except FileNotFoundError:
            return False

    def replay_error(self) -> str | None:
        try:
            errors = [row for marker, row in decode_guest_telemetry(self.telemetry_path.read_bytes())
                      if marker == "REPLAY_ERROR" and row is not None]
            return errors[-1].get("error", "unknown guest error") if errors else None
        except FileNotFoundError:
            return None

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGTERM)
            try: self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)
                self.proc.wait(timeout=10)
        if self.forwarder is not None:
            self.forwarder.close()
            self.forwarder = None
        if not self.slurm_vsock:
            try: sudo("rmdir", str(self.cgroup))
            except subprocess.CalledProcessError: pass


GUEST_TELEMETRY_MARKER = re.compile(rb"(REPLAY_TURN|REPLAY_TOOL|REPLAY_COMMAND|REPLAY_ERROR|REACTIVE_EVENT) ([A-Za-z0-9+/=]*)")


def decode_guest_telemetry(raw: bytes):
    for match in GUEST_TELEMETRY_MARKER.finditer(raw):
        marker = match[1].decode("ascii")
        try:
            value = json.loads(base64.b64decode(match[2], validate=True).decode("utf-8"))
        except ValueError:
            value = None
        yield marker, value if isinstance(value, dict) else None


def nearest_sample(samples: list[dict], timestamp: float, before: bool) -> dict | None:
    candidates = [row for row in samples if (row["timestamp"] <= timestamp) == before]
    return (max(candidates, key=lambda row: row["timestamp"]) if before else min(candidates, key=lambda row: row["timestamp"], default=None)) if candidates else None


def summarize_turns(vm: VM, samples: list[dict]) -> list[dict]:
    rows = []
    for turn in vm.read_jsonl("/replay/guest-turns.jsonl"):
        first, last = nearest_sample(samples, turn["started_at"], True), nearest_sample(samples, turn["finished_at"], False)
        within = [row for row in samples if turn["started_at"] <= row["timestamp"] <= turn["finished_at"]]
        rows.append({"session": vm.session, "instance_id": vm.manifest["instance_id"], **turn,
                     "cpu_seconds": ((last["cpu_usage_usec"] - first["cpu_usage_usec"]) / 1e6 if first and last else None),
                     "peak_cgroup_memory_bytes": (None if vm.slurm_vsock else max((r["cgroup_memory_bytes"] for r in within), default=None)),
                     "peak_vmm_pss_bytes": max((r["vmm_pss_bytes"] for r in within), default=None),
                     "peak_pss_bytes": max((r["pss_bytes"] for r in within), default=None),
                     "sample_count": len(within)})
    return rows


def sessions_for_stage(unique: list[dict], count: int, rng: random.Random) -> list[dict]:
    if count <= len(unique):
        return [dict(manifest, repetition=0) for manifest in unique[:count]]
    result = [dict(manifest, repetition=0) for manifest in unique]
    for manifest in rng.choices(unique, k=count - len(unique)):
        copy = dict(manifest)
        copy["repetition"] = 1
        result.append(copy)
    return result


def session_timing(stage_dir: Path) -> dict:
    """Separate VM startup from remote trace replay for one session."""
    sandbox = json.loads((stage_dir / "vms/session-001/sandbox.json").read_text())
    turns = [json.loads(line) for line in (stage_dir / "turn-resource.jsonl").read_text().splitlines() if line.strip()]
    if not turns:
        raise RuntimeError(f"no replay turns recorded for {sandbox['instance_id']} in {stage_dir}")
    first_turn = min(turn["started_at"] for turn in turns)
    last_turn = max(turn["finished_at"] for turn in turns)
    startup = first_turn - sandbox["launched_at"]
    replay = last_turn - first_turn
    if startup < 0 or replay < 0:
        raise RuntimeError(f"negative end-to-end duration for {sandbox['instance_id']} in {stage_dir}")
    return {"instance_id": sandbox["instance_id"],
            "end_to_end_seconds": startup + replay,
            "startup_seconds": startup,
            "replay_phase_seconds": replay,
            "turns": len(turns)}


def load_admission_schedule(path: Path, count: int) -> dict:
    """Validate a reproducible, ordered launch schedule for one stage."""
    schedule = json.loads(path.read_text())
    if schedule.get("format") != "microvm-admission-schedule-v1":
        raise SystemExit("admission schedule has an unsupported format")
    sessions = schedule.get("sessions")
    if not isinstance(sessions, list) or len(sessions) != count:
        raise SystemExit(f"admission schedule must contain exactly {count} sessions")
    previous = -1.0
    for number, row in enumerate(sessions, 1):
        if not isinstance(row, dict) or row.get("session") != number:
            raise SystemExit("admission schedule session numbers must be consecutive from 1")
        try:
            offset = float(row["launch_offset_seconds"])
        except (KeyError, TypeError, ValueError) as exc:
            raise SystemExit("admission schedule has an invalid launch offset") from exc
        if not math.isfinite(offset) or offset < 0 or offset < previous:
            raise SystemExit("admission schedule offsets must be finite, nonnegative, and ordered")
        previous = offset
    if float(sessions[0]["launch_offset_seconds"]) != 0:
        raise SystemExit("the first admission must start at offset zero")
    return schedule


def admit_staggered(vms, offsets, launch, gate, guard: threading.Event,
                    poll_seconds: float) -> None:
    """Launch by absolute offset without waiting for an earlier guest to boot."""
    epoch = time.monotonic()
    for vm, offset in zip(vms, offsets):
        deadline = epoch + float(offset)
        while not guard.is_set() and time.monotonic() < deadline:
            time.sleep(min(poll_seconds, deadline - time.monotonic()))
        if guard.is_set():
            return
        launch(vm, offset, epoch)
        if vm.done():
            raise RuntimeError(f"session {vm.session} exited before workflow start")


class WorkflowStartGate:
    """Release simultaneous workflows together, or staggered workflows independently."""

    def __init__(self, host: str, sessions: list[int], independent: bool = False,
                 *, polling: bool = False) -> None:
        self.sessions = set(sessions)
        self.independent = independent
        self.arrived: set[int] = set()
        self.started_at: dict[int, float] = {}
        self.lock = threading.Lock()
        self.released = threading.Event()
        self.released_sessions: set[int] = set()
        gate = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                try:
                    session = int(urllib.parse.urlsplit(self.path).path.strip("/"))
                except ValueError:
                    session = -1
                if session not in gate.sessions:
                    self.send_error(404)
                    return
                with gate.lock:
                    gate.arrived.add(session)
                    gate.started_at.setdefault(session, time.time())
                    released = session in gate.released_sessions or gate.released.is_set()
                if polling:
                    self.send_response(204 if released else 202)
                    self.end_headers()
                    return
                if not gate.independent and not gate.released.wait(timeout=900):
                    self.send_error(504)
                    return
                self.send_response(204)
                self.end_headers()

            def log_message(self, format: str, *args) -> None:
                return

        self.server = http.server.ThreadingHTTPServer((host, 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://{host}:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def release_session(self, session: int) -> None:
        if session not in self.sessions:
            raise ValueError(f"unknown workflow session {session}")
        with self.lock:
            self.released_sessions.add(session)

    def ready(self) -> bool:
        with self.lock:
            return self.arrived == self.sessions

    def close(self) -> None:
        self.released.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


def run_stage(stage_dir: Path, manifests: list[dict], args, rootfs: Path, kernel: Path,
              initramfs: Path | None,
              memory_threshold_bytes: int) -> dict:
    stage_dir.mkdir(parents=True)
    memory_capacity = (numa_node_memory_bytes(args.numa_node)[0] if args.numa_node is not None
                       else host_memory_bytes())
    memory_ceiling = args.guest_memory_ceiling_mib or memory_capacity // 1024**2
    vms = [VM(stage_dir, index + 1, manifest, memory_ceiling, args.allow_swap,
              args.slurm_vsock, args.numa_node, args.tiered_memory,
              args.guest_vcpus, args.replay_inference_latency)
           for index, manifest in enumerate(manifests)]
    local_artifacts = args.local_artifacts
    storage_policy = ("read-only cached workspace disk extracted into per-VM guest tmpfs"
                      if local_artifacts else
                      "minimal read-only bootstrap disk; complete SWE-bench image streamed from the remote server into per-VM guest tmpfs; no per-VM environment disk")
    (stage_dir / "run-plan.json").write_text(json.dumps({"concurrency": len(vms), "sessions": [v.manifest for v in vms], "seed": args.seed,
        "guest_visible_vcpus": args.guest_vcpus or len(cpuset()), "guest_memory_ceiling_mib": memory_ceiling,
        "replay_inference_latency": args.replay_inference_latency,
        "sample_interval_seconds": args.sample_interval_seconds,
        "resource_policy": ("default host memory policy; external tier controller owns page migration"
                            if args.tiered_memory else
                            f"no per-session CPU or memory quota; host memory bound to NUMA node {args.numa_node}"
                            if args.numa_node is not None else
                            "no per-session CPU or memory quota; shared all-NUMA host capacity"),
        "admission_schedule": str(args.admission_schedule) if args.admission_schedule else None,
        "cpu_numa_node": args.cpu_node,
        "host_cpus": cpuset(),
        "memory_numa_node": args.numa_node,
        "cpu_frequency_limits_mhz": ({"node0": args.local_core_frequency_mhz,
                                      f"node{args.remote_node}": args.remote_core_frequency_mhz}
                                     if args.remote_node is not None else None),
        "host_memory_threshold_percent": args.memory_threshold_percent,
        "swap_policy": "allow" if args.allow_swap else "disabled",
        "guest_storage_policy": storage_policy,
        "guest_network_mode": "vsock host proxy" if args.slurm_vsock else "tap with host NAT",
        "resource_sampling": "Cloud Hypervisor process PSS and CPU time" if args.slurm_vsock else "per-VM cgroup",
        "artifact_endpoints": {str(v.session): artifact_url(args.inference_endpoint, v.manifest["instance_id"], args.artifact_endpoint_template, args.artifact_arch) for v in vms},
        "host_numa_nodes": [node.name for node in numa_nodes()]}, indent=2) + "\n")
    samples: dict[int, list[dict]] = {vm.session: [] for vm in vms}; stop = threading.Event()
    oom_guard = threading.Event()
    guard_reason = [None]
    peak_host_used = [host_used_bytes()]
    sampled_node = args.numa_node if args.numa_node is not None else 0 if args.tiered_memory else None
    peak_numa_node_used = [numa_node_memory_bytes(sampled_node)[1] if sampled_node is not None else None]
    peak_slow_node_used = [numa_node_memory_bytes(1)[1] if args.tiered_memory else None]
    peak_resident_sessions = [0]
    phase_dir = stage_dir / "phases"
    if args.tiered_memory:
        phase_dir.mkdir()
    def add_numa_sample(row: dict) -> None:
        if sampled_node is not None:
            total, used = numa_node_memory_bytes(sampled_node)
            row.update({"memory_numa_node": sampled_node,
                        "numa_node_memory_total_bytes": total,
                        "numa_node_memory_used_bytes": used})
            peak_numa_node_used[0] = max(peak_numa_node_used[0] or 0, used)
        if args.tiered_memory:
            total, used = numa_node_memory_bytes(1)
            row.update({"slow_memory_numa_node": 1,
                        "slow_node_memory_total_bytes": total,
                        "slow_node_memory_used_bytes": used})
            peak_slow_node_used[0] = max(peak_slow_node_used[0] or 0, used)
    def monitor_sessions() -> None:
        with (stage_dir / "session-samples.jsonl").open("w") as stream:
            while not stop.wait(args.sample_interval_seconds):
                for vm in vms:
                    row = vm.sample(); samples[vm.session].append(row); stream.write(json.dumps(row) + "\n")
                stream.flush()

    def publish_phases() -> None:
        offsets = {vm.session: 0 for vm in vms}
        partial = {vm.session: b"" for vm in vms}
        current: dict[int, str] = {}
        while not stop.wait(1.0):
            for vm in vms:
                if vm.proc is None or vm.proc.poll() is not None:
                    continue
                try:
                    with (vm.vm_dir / "serial.log").open("rb") as serial:
                        serial.seek(offsets[vm.session])
                        chunk = serial.read()
                        offsets[vm.session] = serial.tell()
                except OSError:
                    continue
                if chunk:
                    lines = (partial[vm.session] + chunk).split(b"\n")
                    partial[vm.session] = lines.pop()
                    for line in lines:
                        if b"REPLAY_REQUEST " in line:
                            current[vm.session] = "waiting_llm_inference"
                        elif b"REPLAY_INFERENCE_DONE " in line:
                            current[vm.session] = "running_tool"
                phase = current.get(vm.session)
                if phase is not None:
                    path = phase_dir / f"session-{vm.session:03d}.json"
                    tmp = phase_dir / f".session-{vm.session:03d}.tmp"
                    tmp.write_text(json.dumps({"phase": phase, "updated_at": time.time()}) + "\n")
                    os.replace(tmp, path)

    def monitor_host() -> None:
        with (stage_dir / "host-samples.jsonl").open("w") as host_stream:
            baseline = host_resource_sample()
            baseline["resident_sessions"] = 0
            add_numa_sample(baseline)
            host_stream.write(json.dumps(baseline) + "\n"); host_stream.flush()
            next_sample = time.monotonic() + args.sample_interval_seconds
            while not stop.is_set():
                delay = max(0.0, next_sample - time.monotonic())
                if stop.wait(delay):
                    break
                host_row = host_resource_sample()
                host_row["resident_sessions"] = sum(vm.proc is not None and vm.proc.poll() is None
                                                    for vm in vms)
                peak_resident_sessions[0] = max(peak_resident_sessions[0], host_row["resident_sessions"])
                add_numa_sample(host_row)
                host_stream.write(json.dumps(host_row) + "\n"); host_stream.flush()
                host_used = host_row["host_memory_used_bytes"]
                peak_host_used[0] = max(peak_host_used[0], host_used)
                guarded_used = (host_row["numa_node_memory_used_bytes"] if args.numa_node is not None
                                else host_used)
                fast_free = (host_row["numa_node_memory_total_bytes"] - host_row["numa_node_memory_used_bytes"]
                             if args.tiered_memory else None)
                reason = ("host_memory_threshold" if guarded_used >= memory_threshold_bytes else
                          "fast_node_reserve" if fast_free is not None and
                          fast_free <= args.fast_node_min_free_gib * 1024**3 else None)
                if reason is not None:
                    oom_guard.set()
                    guard_reason[0] = reason
                    guard_row = dict(host_row)
                    guard_row.update({"event": "memory_guard", "reason": reason,
                                      "fast_node_free_bytes": fast_free,
                                      "guarded_memory_used_bytes": guarded_used,
                                      "threshold_bytes": memory_threshold_bytes})
                    host_stream.write(json.dumps(guard_row) + "\n")
                    host_stream.flush()
                next_sample += args.sample_interval_seconds
                if next_sample <= time.monotonic():
                    next_sample = time.monotonic() + args.sample_interval_seconds
    for vm in vms: vm.prepare_cgroup()
    network = None
    if not args.slurm_vsock:
        network = StageNetwork(args.network_subnet, args.inference_endpoint, args.network_interface,
                               os.getpid(), [vm.session for vm in vms])
        try:
            network.setup()
        except BaseException:
            network.close()
            raise
    session_monitor_thread = threading.Thread(target=monitor_sessions, daemon=True)
    host_monitor_thread = threading.Thread(target=monitor_host, daemon=True)
    phase_thread = threading.Thread(target=publish_phases, daemon=True) if args.tiered_memory else None
    session_monitor_thread.start(); host_monitor_thread.start()
    if phase_thread: phase_thread.start()
    started = time.time()
    try:
        launch_errors: list[BaseException] = []
        def launch(vm: VM) -> None:
            try:
                vm.start(rootfs, kernel, initramfs, network.config(vm.session) if network else None, args.inference_endpoint,
                         artifact_url(args.inference_endpoint, vm.manifest["instance_id"], args.artifact_endpoint_template, args.artifact_arch),
                         args.inference_timeout_seconds, args.max_turns, args.slurm_vsock,
                         local_artifact=local_artifacts.get(vm.manifest["instance_id"]),
                         idle_every=args.idle_every, idle_seconds=args.idle_seconds,
                         profile_shell=args.profile_shell_commands)
            except BaseException as exc:
                launch_errors.append(exc)
        if args.admission_schedule_data is None:
            # Baseline stages launch from one barrier to preserve simultaneous admission.
            launch_gate = threading.Barrier(len(vms))
            def simultaneous_launch(vm: VM) -> None:
                launch_gate.wait()
                launch(vm)
            launchers = [threading.Thread(target=simultaneous_launch, args=(vm,)) for vm in vms]
            for thread in launchers: thread.start()
            for thread in launchers: thread.join()
        else:
            def timed_launch(vm: VM, offset: float, epoch: float) -> None:
                launch(vm)
                if launch_errors:
                    raise RuntimeError("failed to launch staggered stage") from launch_errors[0]
            admit_staggered(vms,
                            [row["launch_offset_seconds"] for row in args.admission_schedule_data["sessions"]],
                            timed_launch, None, oom_guard, 0.1)
        if launch_errors: raise RuntimeError("failed to launch stage") from launch_errors[0]
        launched_vms = [vm for vm in vms if vm.proc is not None]
        while not all(vm.done() for vm in launched_vms):
            if oom_guard.is_set():
                for vm in launched_vms:
                    if not vm.done(): vm.stop()
                break
            time.sleep(0.2)
        if not oom_guard.is_set():
            invalid = [vm.session for vm in launched_vms if not vm.guest_ready()]
            if invalid:
                raise RuntimeError(f"SWE-bench artifact was not loaded into guest tmpfs for sessions {invalid}")
            errors = {vm.session: vm.replay_error() for vm in launched_vms if vm.replay_error()}
            incomplete = [vm.session for vm in launched_vms if not vm.replay_complete()]
            if errors or incomplete:
                raise RuntimeError(f"remote inference failed: errors={errors}, incomplete_sessions={incomplete}")
    finally:
        stop.set(); session_monitor_thread.join(timeout=2); host_monitor_thread.join(timeout=2)
        if phase_thread: phase_thread.join(timeout=2)
        for vm in vms:
            samples[vm.session].append(vm.sample())
            vm.stop()
        if network:
            network.close()
    turn_rows = [row for vm in vms for row in summarize_turns(vm, samples[vm.session])]
    (stage_dir / "turn-resource.jsonl").write_text("".join(json.dumps(row) + "\n" for row in turn_rows))
    with (stage_dir / "tool-resource.jsonl").open("w") as stream:
        for vm in vms:
            for row in vm.read_jsonl("/replay/guest-tools.jsonl"):
                stream.write(json.dumps({"trace_id": vm.manifest["instance_id"], **row}) + "\n")
    if args.profile_shell_commands:
        with (stage_dir / "shell-command-resource.jsonl").open("w") as stream:
            for vm in vms:
                for row in vm.read_jsonl("/replay/shell-commands.jsonl"):
                    stream.write(json.dumps({"trace_id": vm.manifest["instance_id"], **row}) + "\n")
    result = {"concurrency": len(vms), "elapsed_seconds": time.time() - started, "sessions_completed": sum(vm.replay_complete() for vm in vms),
              "sessions_launched": sum(vm.proc is not None for vm in vms),
              "sessions_exited": sum(vm.done() for vm in vms),
              "peak_resident_sessions": peak_resident_sessions[0],
              "turns_measured": len(turn_rows), "memory_guard_triggered": oom_guard.is_set(),
              "memory_guard_reason": guard_reason[0],
              "peak_host_used_bytes": peak_host_used[0],
              "memory_numa_node": sampled_node,
              "peak_numa_node_used_bytes": peak_numa_node_used[0],
              "peak_slow_node_used_bytes": peak_slow_node_used[0],
              "peak_aggregate_cgroup_memory_bytes": (None if args.slurm_vsock else
                  max((sum(r["cgroup_memory_bytes"] for r in group) for group in zip(*samples.values())), default=0)),
              "peak_aggregate_vmm_pss_bytes": max((sum(r["vmm_pss_bytes"] for r in group) for group in zip(*samples.values())), default=0)}
    (stage_dir / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def run_capacity_stage(stage_dir: Path, manifests: list[dict], args, rootfs: Path,
                       kernel: Path, initramfs: Path | None) -> dict:
    """Admit fully loaded guest tmpfs sandboxes and hold them simultaneously."""
    stage_dir.mkdir(parents=True)
    system_wide = args.numa_node is None
    # Keep guest-visible RAM identical in both placement cases. Only the host
    # NUMA placement and the amount of host RAM available to admit VMs change.
    memory_ceiling = args.guest_memory_ceiling_mib or numa_node_memory_bytes(0)[0] // 1024**2
    max_sessions = len(manifests)
    network_sessions = list(range(1, max_sessions + 1))
    (stage_dir / "run-plan.json").write_text(json.dumps({
        "mode": "resident_sandbox_capacity", "max_sessions": max_sessions,
        "sessions": manifests, "host_cpus": cpuset(),
        "cpu_numa_node": args.cpu_node,
        "memory_policy": "all host NUMA nodes" if system_wide else "bind:0",
        "guest_memory_ceiling_mib": memory_ceiling,
        "memory_threshold_percent": args.memory_threshold_percent,
        "swap_policy": "host and per-VM cgroup swap disabled",
        "guest_state": "SWE-bench artifact extracted into tmpfs; guest held before replay",
    }, indent=2) + "\n")

    def memory_state() -> dict:
        node0_total, node0_used = numa_node_memory_bytes(0)
        node1_total, node1_used = numa_node_memory_bytes(1)
        host_total, host_used = host_memory_bytes(), host_used_bytes()
        threshold = args.memory_threshold_percent / 100.0
        node0_headroom = int(node0_total * threshold) - node0_used
        host_headroom = int(host_total * threshold) - host_used
        return {"timestamp": time.time(), "node0_total_bytes": node0_total,
                "node0_used_bytes": node0_used, "node1_total_bytes": node1_total,
                "node1_used_bytes": node1_used, "host_total_bytes": host_total,
                "host_used_bytes": host_used,
                "node0_headroom_bytes": node0_headroom,
                "host_headroom_bytes": host_headroom,
                "limit_reached": host_headroom <= 0 if system_wide else node0_headroom <= 0,
                "guarded_pool": "host_total" if system_wide else "node0"}

    network = StageNetwork(args.network_subnet, args.inference_endpoint,
                           args.network_interface, os.getpid(), network_sessions)
    active: list[VM] = []
    held: list[VM] = []
    checkpoints = []
    attempted_launches = 0
    reason = "max_sessions_reached"
    try:
        network.setup()
        for index, manifest in enumerate(manifests, 1):
            state = memory_state()
            if state["limit_reached"]:
                reason = "memory_threshold_reached_before_admission"
                break
            vm = VM(stage_dir, index, manifest, memory_ceiling, False, False,
                    args.numa_node, False, args.guest_vcpus, False, capacity_hold=True)
            vm.prepare_cgroup()
            active.append(vm)
            vm.start(rootfs, kernel, initramfs, network.config(vm.session),
                     args.inference_endpoint,
                     artifact_url(args.inference_endpoint, vm.manifest["instance_id"],
                                  args.artifact_endpoint_template, args.artifact_arch),
                     args.inference_timeout_seconds, args.max_turns, False)
            attempted_launches += 1
            deadline = time.monotonic() + args.capacity_load_timeout_seconds
            while not vm.capacity_held():
                if memory_state()["limit_reached"]:
                    reason = "memory_threshold_reached_during_admission"
                    break
                if any(loaded.done() for loaded in held):
                    raise RuntimeError("an earlier held sandbox exited during admission")
                if vm.done():
                    raise RuntimeError(f"session {vm.session} exited before its SWE-bench sandbox was held; see {vm.vm_dir / 'serial.log'}")
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"session {vm.session} did not load its SWE-bench sandbox within {args.capacity_load_timeout_seconds} seconds")
                time.sleep(0.25)
            if reason == "memory_threshold_reached_during_admission":
                break
            time.sleep(args.capacity_settle_seconds)
            state = memory_state()
            if state["limit_reached"]:
                reason = "memory_threshold_reached_after_loading"
                break
            if any(loaded.done() or not loaded.capacity_held() for loaded in held + [vm]):
                raise RuntimeError("a held sandbox exited before the capacity checkpoint")
            held.append(vm)
            state.update({"resident_sandboxes": len(held),
                          "aggregate_cgroup_memory_bytes": sum(
                              cgroup_value(loaded.cgroup, "memory.current") for loaded in held),
                          "instance_id": vm.manifest["instance_id"]})
            checkpoints.append(state)
            with (stage_dir / "capacity-checkpoints.jsonl").open("a") as stream:
                stream.write(json.dumps(state) + "\n")
            print(f"{stage_dir.name}: {len(held)} distinct sandboxes held, "
                  f"system RAM used {state['host_used_bytes'] / 1024**3:.1f} GiB", flush=True)
        result = {"max_resident_sandboxes": len(held),
                  "attempted_vm_launches": attempted_launches,
                  "max_sessions_tested": max_sessions, "stop_reason": reason,
                  "bounded_by_memory": reason.startswith("memory_threshold"),
                  "memory_threshold_percent": args.memory_threshold_percent,
                  "memory_policy": "all host NUMA nodes" if system_wide else "bind:0",
                  "sandbox_placements": [{"instance_id": vm.manifest["instance_id"],
                                          "session": vm.session, "memory_policy": vm.numa_node,
                                          "cgroup_memory_bytes": cgroup_value(vm.cgroup, "memory.current")}
                                         for vm in held],
                  "host_swap_bytes": swap_bytes(), "last_safe_checkpoint": checkpoints[-1] if checkpoints else None,
                  "final_memory_state": memory_state()}
        (stage_dir / "capacity-summary.json").write_text(json.dumps(result, indent=2) + "\n")
        return result
    finally:
        cleanup_errors = []
        for vm in reversed(active):
            try:
                vm.stop()
            except Exception as exc:
                cleanup_errors.append(f"session {vm.session}: {exc}")
        try:
            network.close()
        except Exception as exc:
            cleanup_errors.append(f"network: {exc}")
        if cleanup_errors:
            if sys.exc_info()[1] is None:
                raise RuntimeError("capacity cleanup failed: " + "; ".join(cleanup_errors))
            print("capacity cleanup also failed: " + "; ".join(cleanup_errors), file=sys.stderr)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path,
                        help="experiment output directory (required for --run/plan; not needed by --serve)")
    parser.add_argument("--serve", action="store_true",
                        help="serve YIG workflows as the remote inference origin")
    parser.add_argument("--trace-root", type=Path, default=DEFAULT_TRACE_ROOT,
                        help="YIG trace root used by --serve")
    parser.add_argument("--serve-host", default="0.0.0.0")
    parser.add_argument("--serve-port", type=int, default=8080)
    parser.add_argument("--inference-endpoint", default=os.environ.get(
        "MICROVM_INFERENCE_ENDPOINT", DEFAULT_INFERENCE_ENDPOINT),
        help="remote trace-backed inference endpoint (default: %(default)s)")
    parser.add_argument("--artifact-endpoint-template",
                        default=os.environ.get("MICROVM_ARTIFACT_ENDPOINT_TEMPLATE"),
                        help="remote artifact URL template using {instance_id}, {arch}, or {architecture}; defaults to /v1/artifacts/<id> beside inference")
    parser.add_argument("--arch", "--artifact-arch", dest="artifact_arch", choices=("x86_64", "arm64"),
                        default=os.environ.get("MICROVM_ARTIFACT_ARCH", "x86_64"),
                        help="architecture of SWE-bench environment artifacts served remotely")
    parser.add_argument("--instance-catalog-url",
                        help="GET endpoint returning the remote instance-id list; defaults to /v1/instances")
    parser.add_argument("--instance-ids-file", type=Path,
                        help="optional newline-delimited instance IDs; no local traces are read")
    parser.add_argument("--instance-id", dest="instance_ids", action="append", default=[],
                        help="explicit remote instance ID (repeatable; no local traces are read)")
    parser.add_argument("--stages", type=int, nargs="+", default=DEFAULT_STAGES)
    parser.add_argument("--serial-sessions", type=int,
                        help="run this many traces one VM at a time and report mean launch-to-last-turn time")
    parser.add_argument("--local-artifact-cache", type=Path,
                        help="load workspaces from read-only artifact disks in this cache")
    parser.add_argument("--idle-every", type=int, default=0,
                        help="insert a synthetic user wait after every N turns (0 disables it)")
    parser.add_argument("--idle-seconds", type=float, default=10.0,
                        help="duration of each synthetic user wait")
    parser.add_argument("--capacity-hold", action="store_true",
                        help="admit one sandbox at a time, hold each after its artifact loads into tmpfs, and measure simultaneous RAM capacity")
    parser.add_argument("--capacity-load-timeout-seconds", type=float, default=900.0)
    parser.add_argument("--capacity-settle-seconds", type=float, default=3.0)
    parser.add_argument("--admission-schedule", type=Path,
                        help="ordered session launch offsets for a single stage")
    parser.add_argument("--tiered-memory", action="store_true",
                        help="start VMMs on local node-0 memory with default policy, allowing tier migration")
    parser.add_argument("--guest-vcpus", type=int, default=0,
                        help="guest vCPUs per VM; 0 uses all CPUs in the host affinity set")
    parser.add_argument("--replay-inference-latency", action="store_true",
                        help="wait for each trace's recorded inference duration before running its tools")
    parser.add_argument("--profile-shell-commands", action="store_true",
                        help="measure CPU time for individual external commands in guest tool calls")
    parser.add_argument("--fast-node-min-free-gib", type=float, default=5.0,
                        help="stop tiered admission if node 0 free memory reaches this reserve")
    parser.add_argument("--seed", type=int, default=20261001)
    parser.add_argument("--sample-interval-seconds", type=float, default=0.25)
    parser.add_argument("--ram-root", type=Path, default=Path("/dev/shm"))
    parser.add_argument("--memory-threshold-percent", type=float, default=90.0)
    parser.add_argument("--guest-memory-ceiling-mib", type=int)
    parser.add_argument("--numa-node", type=int,
                        help="bind host allocations and the memory guard to this NUMA node")
    parser.add_argument("--cpu-node", type=int,
                        help="pin microVM VMMs to the available CPUs listed for this NUMA node")
    parser.add_argument("--remote-node", type=int,
                        help="bind memory to this node, set local/remote CPUFreq limits for the run, then restore them; combine with --cpu-node to select compute")
    parser.add_argument("--local-core-frequency-mhz", type=int, default=2000,
                        help="NUMA node 0 CPU frequency limit in remote-node mode (default: 2000 MHz)")
    parser.add_argument("--remote-core-frequency-mhz", type=int, default=1400,
                        help="remote NUMA node CPU frequency limit (default: 1400 MHz)")
    parser.add_argument("--inference-timeout-seconds", type=float, default=120.0)
    parser.add_argument("--max-turns", type=int, default=1000)
    parser.add_argument("--network-subnet", default="10.250.0.0/24",
                        help="private per-stage VM subnet; it is NATed only to the inference host")
    parser.add_argument("--network-interface",
                        help="host uplink for inference NAT; defaults to the default IPv4 route")
    parser.add_argument("--prepare-guest", action="store_true")
    parser.add_argument("--slurm-vsock", action="store_true",
                        help="rootless GH200 mode: use guest-to-host vsock proxy and process PSS sampling")
    parser.add_argument("--allow-swap", action="store_true",
                        help="permit host and VM swap; default runs require swap to be disabled")
    parser.add_argument("--run", action="store_true")
    args = parser.parse_args()
    if args.serve:
        if args.run:
            raise SystemExit("--serve and --run are mutually exclusive")
        if not 1 <= args.serve_port <= 65535:
            raise SystemExit("serve port must be in [1, 65535]")
        serve_traces(args.trace_root, args.serve_host, args.serve_port)
        return
    if args.remote_node is not None:
        if args.remote_node == 0:
            raise SystemExit("--remote-node must identify a NUMA node other than node 0")
        if args.tiered_memory:
            raise SystemExit("--remote-node cannot be combined with --tiered-memory")
        if args.numa_node is not None and args.numa_node != args.remote_node:
            raise SystemExit("--remote-node and --numa-node specify different memory nodes")
        if args.cpu_node is not None and args.cpu_node not in (0, args.remote_node):
            raise SystemExit("--remote-node compute must use node 0 or the selected remote node")
        if args.local_core_frequency_mhz <= 0 or args.remote_core_frequency_mhz <= 0:
            raise SystemExit("CPU frequency limits must be positive MHz values")
        args.numa_node = args.remote_node
        if args.cpu_node is None:
            args.cpu_node = 0
    if args.capacity_hold:
        if args.serial_sessions is not None or args.admission_schedule or args.tiered_memory or args.slurm_vsock:
            raise SystemExit("--capacity-hold cannot be combined with serial sessions, admission schedule, tiered memory, or slurm-vsock")
        if args.remote_node is not None or args.allow_swap:
            raise SystemExit("--capacity-hold uses the existing host frequency policy and requires swap disabled")
        if len(args.stages) != 1 or args.stages[0] < 1:
            raise SystemExit("--capacity-hold requires one positive --stages count")
        if args.cpu_node != 0 or args.numa_node not in (None, 0):
            raise SystemExit("--capacity-hold requires --cpu-node 0 and optional --numa-node 0")
        if args.capacity_load_timeout_seconds <= 0 or args.capacity_settle_seconds < 0:
            raise SystemExit("capacity timeout must be positive and settle time nonnegative")
    if args.cpu_node is not None:
        if os.environ.get("MICROVM_CPUSET"):
            raise SystemExit("--cpu-node cannot be combined with MICROVM_CPUSET")
        node_cpus_file = Path(f"/sys/devices/system/node/node{args.cpu_node}/cpulist")
        if not node_cpus_file.is_file():
            raise SystemExit(f"NUMA node {args.cpu_node} does not have a readable CPU list")
        node_cpus = parse_cpu_list(node_cpus_file.read_text().strip())
        allowed_cpus = set(os.sched_getaffinity(0))
        selected_cpus = sorted(set(node_cpus) & allowed_cpus)
        if not selected_cpus:
            raise SystemExit(f"no CPUs from NUMA node {args.cpu_node} are available to this process")
        os.environ["MICROVM_CPUSET"] = format_cpu_list(selected_cpus)
    if args.output is None:
        raise SystemExit("--output is required unless --serve is used")
    if args.serial_sessions is not None:
        if args.serial_sessions < 1:
            raise SystemExit("--serial-sessions must be positive")
        if args.admission_schedule:
            raise SystemExit("--serial-sessions cannot be combined with --admission-schedule")
        if tuple(args.stages) != DEFAULT_STAGES:
            raise SystemExit("--serial-sessions cannot be combined with --stages")
        args.stages = [1]
    if args.admission_schedule:
        if len(args.stages) != 1 or args.stages[0] < 1:
            raise SystemExit("--admission-schedule requires one positive --stages count")
        args.admission_schedule_data = load_admission_schedule(args.admission_schedule, args.stages[0])
    else:
        if args.serial_sessions is None and not args.capacity_hold and tuple(args.stages) != DEFAULT_STAGES:
            raise SystemExit(f"stages must be exactly {DEFAULT_STAGES} without --admission-schedule")
        args.admission_schedule_data = None
    if args.tiered_memory and args.numa_node is not None:
        raise SystemExit("--tiered-memory cannot be combined with --numa-node")
    if args.guest_vcpus < 0 or args.guest_vcpus > len(cpuset()):
        raise SystemExit("guest vCPUs must fit within the host CPU affinity set")
    if not math.isfinite(args.fast_node_min_free_gib) or args.fast_node_min_free_gib < 0:
        raise SystemExit("fast-node free reserve must be finite and nonnegative")
    if args.sample_interval_seconds <= 0: raise SystemExit("sample interval must be positive")
    if not 1.0 <= args.memory_threshold_percent < 100.0: raise SystemExit("memory threshold must be in [1, 100)")
    if args.inference_timeout_seconds <= 0: raise SystemExit("inference timeout must be positive")
    if args.max_turns <= 0: raise SystemExit("max-turns must be positive")
    if args.idle_every < 0 or not math.isfinite(args.idle_seconds) or args.idle_seconds < 0:
        raise SystemExit("synthetic user wait settings must be nonnegative and finite")
    if args.local_artifact_cache and (args.slurm_vsock or args.capacity_hold):
        raise SystemExit("--local-artifact-cache requires TAP replay mode")
    if args.profile_shell_commands and (args.slurm_vsock or args.capacity_hold):
        raise SystemExit("--profile-shell-commands requires TAP replay mode")
    validate_inference_endpoint(args.inference_endpoint)
    if args.slurm_vsock:
        if args.artifact_arch != "arm64":
            raise SystemExit("--slurm-vsock on GH200 requires --artifact-arch arm64")
        inference_host = urllib.parse.urlsplit(args.inference_endpoint).hostname
        if args.artifact_endpoint_template:
            artifact_host = urllib.parse.urlsplit(artifact_url(
                args.inference_endpoint, "example", args.artifact_endpoint_template,
                args.artifact_arch)).hostname
            if artifact_host and artifact_host != inference_host:
                raise SystemExit("--slurm-vsock requires artifact and inference endpoints to share one host")
        if args.network_interface:
            raise SystemExit("--network-interface cannot be combined with --slurm-vsock")
    rootfs_tree, rootfs = ROOT / "microvm-assets/rootfs-tree", ROOT / "microvm-assets/replay-rootfs.img"
    kernel = Path(os.environ.get("MICROVM_KERNEL", ROOT / "microvm-assets/vmlinuz"))
    initramfs = None if args.slurm_vsock else ensure_guest_initramfs(kernel)
    # Provisioning the bootstrap image is deliberately independent of the
    # remote corpus. The guest fetches each OCI export only after it boots.
    if args.prepare_guest and not args.run:
        instance_ids = []
    else:
        instance_ids = load_instance_ids(args.inference_endpoint, args.instance_catalog_url,
                                         args.instance_ids_file, args.instance_ids)
    if args.run and not instance_ids:
        raise SystemExit("the remote catalog must contain at least one trace")
    args.local_artifacts = {}
    unique = [{"instance_id": instance_id, "repetition": 0} for instance_id in instance_ids]
    rng = random.Random(args.seed); rng.shuffle(unique)
    args.output.mkdir(parents=True, exist_ok=False)
    plan = {"stages": list(args.stages), "serial_sessions": args.serial_sessions,
            "capacity_hold": args.capacity_hold,
            "remote_instances": len(unique), "seed": args.seed,
            "admission_schedule": str(args.admission_schedule) if args.admission_schedule else None,
            "tiered_memory": args.tiered_memory,
            "guest_vcpus": args.guest_vcpus or len(cpuset()),
            "replay_inference_latency": args.replay_inference_latency,
            "profile_shell_commands": args.profile_shell_commands,
            "idle_every": args.idle_every, "idle_seconds": args.idle_seconds,
            "local_artifact_cache": str(args.local_artifact_cache) if args.local_artifact_cache else None,
            "fast_node_min_free_gib": args.fast_node_min_free_gib if args.tiered_memory else None,
            "arch": args.artifact_arch,
            "inference_endpoint": args.inference_endpoint,
            "instance_catalog_url": args.instance_catalog_url or catalog_url(args.inference_endpoint),
            "selection": "distinct traces until the remote pool is exhausted; seeded trace repeats above pool size",
            "guest_execution": ("artifact loaded into guest tmpfs and held before inference"
                                if args.capacity_hold else
                                "remote turn-by-turn inference; returned bash tools execute locally"),
            "artifact_endpoint_template": args.artifact_endpoint_template or "<inference-origin>/v1/artifacts/{instance_id}?arch={architecture}",
            "artifact_arch": args.artifact_arch,
            "guest_storage": ("read-only cached workspace disk extracted into per-VM guest tmpfs"
                              if args.local_artifact_cache else
                              "minimal read-only bootstrap disk; complete SWE-bench image streamed from the remote server into per-VM guest tmpfs; no trace data or environment disk packaged on the client"),
            "guest_network": {"subnet": args.network_subnet, "nat_destination": urllib.parse.urlsplit(args.inference_endpoint).hostname},
            "guest_initramfs": str(initramfs) if initramfs else None,
            "guest_network_mode": "vsock host proxy" if args.slurm_vsock else "tap with host NAT",
            "memory_threshold_percent": args.memory_threshold_percent,
            "cpu_numa_node": args.cpu_node,
            "memory_numa_node": args.numa_node,
            "remote_node_mode": args.remote_node is not None,
            "cpu_frequency_limits_mhz": ({"node0": args.local_core_frequency_mhz,
                                          f"node{args.remote_node}": args.remote_core_frequency_mhz}
                                         if args.remote_node is not None else None),
            "memory_capacity_bytes": (numa_node_memory_bytes(args.numa_node)[0]
                                       if args.numa_node is not None else host_memory_bytes()),
            "host_numa_nodes": [node.name for node in numa_nodes()],
            "host_cpus": cpuset(),
            "host_memory_bytes": host_memory_bytes()}
    (args.output / "experiment-plan.json").write_text(json.dumps(plan, indent=2) + "\n")
    # Rebuild on every execution run so the guest behavior and host-side
    # result parser always match.  `--prepare-guest` supports a separate
    # provisioning-only invocation.
    if args.prepare_guest or args.run: prepare_guest(rootfs_tree, rootfs, args.slurm_vsock)
    if not args.run: print(args.output); return
    if not Path("/dev/kvm").exists() or not rootfs.is_file() or not kernel.is_file() or (initramfs and not initramfs.is_file()):
        raise SystemExit("--run requires /dev/kvm, a kernel, and a prepared bootstrap rootfs (plus an initramfs outside --slurm-vsock)")
    required = ("cloud-hypervisor", "numactl", "taskset") if args.slurm_vsock else ("cloud-hypervisor", "numactl", "ip", "iptables")
    if not all(shutil.which(x) for x in required): raise SystemExit(f"missing required host tools: {', '.join(x for x in required if not shutil.which(x))}")
    if swap_bytes() and not args.allow_swap:
        raise SystemExit("swap is enabled; disable host swap before an in-memory run")
    if args.local_artifact_cache:
        args.local_artifacts = cache_workspace_artifacts(args.local_artifact_cache,
                                                        args.inference_endpoint, instance_ids)
    if args.numa_node is not None:
        node_total, node_used = numa_node_memory_bytes(args.numa_node)
        memory_threshold_bytes = int(node_total * args.memory_threshold_percent / 100.0)
        if node_used >= memory_threshold_bytes:
            raise SystemExit(f"NUMA node {args.numa_node} is already above its memory threshold")
    else:
        memory_threshold_bytes = int(host_memory_bytes() * args.memory_threshold_percent / 100.0)
    frequency_controller = None
    previous_signal_handlers = {}

    def restore_before_exit(signum, frame):
        raise KeyboardInterrupt(f"received signal {signum}")

    try:
        if args.remote_node is not None or args.capacity_hold:
            for signum in (signal.SIGTERM, signal.SIGHUP):
                previous_signal_handlers[signum] = signal.getsignal(signum)
                signal.signal(signum, restore_before_exit)
        if args.remote_node is not None:
            frequency_controller = CpuFrequencyController(
                local_node=0, remote_node=args.remote_node,
                local_mhz=args.local_core_frequency_mhz,
                remote_mhz=args.remote_core_frequency_mhz)
            plan["cpu_frequency_policies"] = frequency_controller.apply()
            (args.output / "experiment-plan.json").write_text(json.dumps(plan, indent=2) + "\n")
        if args.capacity_hold:
            result = run_capacity_stage(args.output / f"capacity-{args.stages[0]:03d}",
                                        sessions_for_stage(unique, args.stages[0], rng),
                                        args, rootfs, kernel, initramfs)
            (args.output / "experiment-summary.json").write_text(json.dumps([result], indent=2) + "\n")
            print(f"Maximum held sandboxes: {result['max_resident_sandboxes']} "
                  f"({result['stop_reason']})", flush=True)
            return
        results = []
        timing_samples = []
        run_counts = [1] * args.serial_sessions if args.serial_sessions is not None else args.stages
        for sample_index, count in enumerate(run_counts, 1):
            current_used = (numa_node_memory_bytes(args.numa_node)[1] if args.numa_node is not None
                            else host_used_bytes())
            if current_used >= memory_threshold_bytes:
                results.append({"concurrency": count, "skipped": True, "stop_reason": "host memory guard reached before admission"})
                break
            if args.tiered_memory:
                node_total, node_used = numa_node_memory_bytes(0)
                if node_total - node_used <= args.fast_node_min_free_gib * 1024**3:
                    results.append({"concurrency": count, "skipped": True,
                                    "stop_reason": "fast node free-memory reserve reached before admission"})
                    break
            try:
                stage_dir = args.output / (f"sample-{sample_index:03d}" if args.serial_sessions is not None else f"sessions-{count:03d}")
                manifests = ([unique[(sample_index - 1) % len(unique)]] if args.serial_sessions is not None
                             else sessions_for_stage(unique, count, rng))
                result = run_stage(stage_dir, manifests, args, rootfs, kernel, initramfs, memory_threshold_bytes)
                results.append(result)
                if args.serial_sessions is not None and result["sessions_completed"] == 1:
                    timing_samples.append({"sample": sample_index, **session_timing(stage_dir)})
                if result.get("memory_guard_triggered"):
                    results.append({"skipped_remaining": True, "stop_reason": "host memory guard reached during stage"})
                    break
            except MemoryGuard as exc:
                results.append({"concurrency": count, "skipped": True, "stop_reason": str(exc)})
                break
        (args.output / "experiment-summary.json").write_text(json.dumps(results, indent=2) + "\n")
        if args.serial_sessions is not None:
            durations = [row["end_to_end_seconds"] for row in timing_samples]
            replay_durations = [row["replay_phase_seconds"] for row in timing_samples]
            startup_durations = [row["startup_seconds"] for row in timing_samples]
            timing = {"requested_sessions": args.serial_sessions, "completed_sessions": len(durations),
                      "mean_end_to_end_seconds": statistics.fmean(durations) if durations else None,
                      "median_end_to_end_seconds": statistics.median(durations) if durations else None,
                      "mean_startup_seconds": statistics.fmean(startup_durations) if startup_durations else None,
                      "mean_replay_phase_seconds": statistics.fmean(replay_durations) if replay_durations else None,
                      "measurement": "VM launch through completion of the last replay turn; includes boot and artifact load",
                      "replay_phase_measurement": "first replay turn request through completion of the last replay turn; excludes boot and artifact loading",
                      "samples": timing_samples}
            (args.output / "session-timing-summary.json").write_text(json.dumps(timing, indent=2) + "\n")
            print(f"Completed {len(durations)}/{args.serial_sessions} sessions; "
                  f"mean end-to-end: {timing['mean_end_to_end_seconds']} seconds")
    finally:
        try:
            if frequency_controller is not None:
                frequency_controller.restore()
        finally:
            for signum, handler in previous_signal_handlers.items():
                signal.signal(signum, handler)
    print(args.output)


if __name__ == "__main__": main()
