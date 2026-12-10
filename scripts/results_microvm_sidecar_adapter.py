"""Start embedded service roots before invoking the original replay adapter."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.request import ProxyHandler, build_opener


def enter_service(service):
    os.chroot(service['root'])
    os.chdir(service['workdir'])
    os.setgroups([])
    os.setgid(service['gid'])
    os.setuid(service['uid'])


def main():
    plan = json.loads(Path('/vm-services/plan.json').read_text())
    processes = []
    http = build_opener(ProxyHandler({}))
    try:
        subprocess.run(['/results-replay/busybox', 'ip', 'link', 'set', 'lo', 'up'], check=True)
        for service in plan['services']:
            root = Path(service['root'])
            for name in ('proc', 'dev', 'sys'):
                (root / name).mkdir(exist_ok=True)
                subprocess.run(['/results-replay/busybox', 'mount', '-o', 'rbind',
                                '/' + name, str(root / name)], check=True)
            process = subprocess.Popen(service['command'], env=service['env'],
                                       stdout=sys.stderr, stderr=sys.stderr,
                                       preexec_fn=lambda service=service: enter_service(service))
            processes.append(process)
            deadline = time.monotonic() + 120
            while True:
                if process.poll() is not None:
                    raise RuntimeError(f"service {service['name']} exited: {process.returncode}")
                try:
                    with http.open(service['readiness_url'], timeout=2):
                        break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"service {service['name']} not ready")
                    time.sleep(.25)
        # Preserve the adapter's stdin/stdout protocol and recorded routing/seeding.
        result = subprocess.run(plan['adapter'])
        if result.returncode:
            raise RuntimeError(f'original adapter exited: {result.returncode}')
    finally:
        for process in reversed(processes):
            if process.poll() is None:
                process.terminate()
        for process in reversed(processes):
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == '__main__':
    main()
