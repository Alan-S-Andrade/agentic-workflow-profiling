"""Keep a PTY-backed shell alive in the task container across tool calls."""
import json
import fcntl
import os
import pty
import select
import struct
import subprocess
import sys
import termios
import time
from pathlib import Path

image = "results-replay/terminal-task:guest"
identity = Path("/results-replay/terminal-container-id")
local = sys.argv[1:] == ["--local"]
created = not local and not identity.exists()
container = None
if created:
    container = subprocess.check_output(
        ["docker", "run", "-d", "--network", "none", "--entrypoint", "/bin/sh",
         image, "-c", "while :; do sleep 3600; done"], text=True).strip()
elif not local:
    container = identity.read_text().strip()
master, slave = pty.openpty()
fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 48, 240, 0, 0))

def attach_terminal():
    os.setsid()
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


if local:
    shell = subprocess.Popen(["/bin/bash", "-i"], stdin=slave, stdout=slave, stderr=slave,
                             close_fds=True, preexec_fn=attach_terminal)
else:
    shell_args = ["docker", "exec", "-it"]
    if os.environ.get("RESULTS_REPLAY_PROCESS_PROFILE") == "1":
        shell_args += ["-e", "PYTEST_ADDOPTS=--durations=0 -vv"]
    shell = subprocess.Popen(shell_args + [container, "/bin/bash"],
                             stdin=slave, stdout=slave, stderr=slave, close_fds=True)
os.close(slave)
os.set_blocking(master, False)


def send_keystrokes(text):
    # Drain echo while writing: a large paste can fill both PTY queues.
    payload = {'C-c': b'\x03', 'C-d': b'\x04'}.get(text, text.encode())
    sent = 0
    chunks = []
    while sent < len(payload):
        readable, writable, _ = select.select([master], [master], [], .1)
        if readable:
            try:
                chunks.append(os.read(master, 65536))
            except BlockingIOError:
                pass
        if writable:
            try:
                sent += os.write(master, payload[sent:sent + 4096])
            except BlockingIOError:
                pass
        if shell.poll() is not None:
            raise RuntimeError('terminal shell exited while receiving input')
    return b''.join(chunks).decode(errors='replace')

def drain(duration):
    stop = time.monotonic() + duration
    chunks = []
    while time.monotonic() < stop:
        ready, _, _ = select.select([master], [], [], max(0, min(.05, stop - time.monotonic())))
        if ready:
            try:
                chunks.append(os.read(master, 65536))
            except BlockingIOError:
                continue
            except OSError:
                break
    return b"".join(chunks).decode(errors="replace")


def complete_command(initial):
    if os.environ.get("RESULTS_REPLAY_PROCESS_PROFILE") != "1":
        return initial
    output = initial
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline and not output.rstrip().endswith(("#", "$")):
        output += drain(.2)
    return output

def wait_for_prompt():
    ready = ""
    # Bound readiness attempts rather than wall time: page scans can suspend us.
    for _ in range(75):
        if ready.rstrip().endswith(("#", "$")):
            return ready
        ready += drain(.2)
    if ready.rstrip().endswith(("#", "$")):
        return ready
    raise RuntimeError("terminal shell did not reach a prompt")


try:
    ready = wait_for_prompt()
    os.write(master, b"bind 'set enable-bracketed-paste off'\n")
    drain(.5)
    for line in sys.stdin:
        event = json.loads(line)
        if event["name"] != "terminal":
            raise RuntimeError(f"unexpected tool: {event['name']}")
        began = time.process_time()
        echoed = send_keystrokes(event["arguments"]["keystrokes"])
        seconds = max(.1, float(event["arguments"].get("min_wait_seconds", .1)))
        output = complete_command(echoed + drain(seconds))
        print(json.dumps({"output": "New Terminal Output:\n" + output.replace("\r\n", "\n"),
                          "timed_out": False,
                          "cpu_seconds": time.process_time() - began}), flush=True)
finally:
    os.close(master)
    shell.terminate()
    try:
        shell.wait(timeout=5)
    except subprocess.TimeoutExpired:
        shell.kill()
        shell.wait()
    if created:
        subprocess.run(["docker", "rm", "-f", container], stdout=subprocess.DEVNULL)
