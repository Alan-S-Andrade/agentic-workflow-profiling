"""Capture resident guest process pages and file origins at replay checkpoints."""
import array
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import signal
import sys
import time
from urllib.request import ProxyHandler, Request, build_opener

PAGE = 4096
MASK = (1 << 55) - 1
ZERO = bytes(PAGE)


def snapshot(label):
    started = time.monotonic()
    own = os.getpid()
    processes = []
    stopped = []
    pages = {}
    errors = []
    exited = set()
    parents={};states={}
    pids = sorted(int(p.name) for p in Path('/proc').iterdir() if p.name.isdigit()
                  and int(p.name) != own and (p / 'exe').exists())
    try:
        for pid in pids:
            try:
                # The replay parent is waiting for this helper. Preserve any
                # process which was already stopped before the sample.
                status = Path(f'/proc/{pid}/status').read_text()
                state = next((s for s in status.splitlines() if s.startswith('State:')), None)
                if state is None:
                    exited.add(pid)
                    continue
                states[pid]=state
                parents[pid]=int(next(s.split()[1] for s in status.splitlines() if s.startswith('PPid:')))
            except (ProcessLookupError, FileNotFoundError):
                exited.add(pid)
        def depth(pid):
            visited=set()
            while pid in parents and pid not in visited:
                visited.add(pid);pid=parents[pid]
            return len(visited)
        # Pause ancestors first and resume descendants first. Otherwise an
        # interactive shell can observe its still-stopped foreground job and
        # exit under `set -e`, changing the replay's behavior.
        for pid in sorted(states,key=depth):
            if pid!=1 and '\tT' not in states[pid] and '\tt' not in states[pid]:
                try:
                    os.kill(pid,signal.SIGSTOP);stopped.append(pid)
                except ProcessLookupError:exited.add(pid)
        for pid in pids:
            if pid in exited:
                continue
            try:
                base = Path(f'/proc/{pid}')
                rollup = {}
                for line in (base / 'smaps_rollup').read_text().splitlines():
                    if ':' in line:
                        key, value = line.split(':', 1)
                        if value.strip().endswith('kB'):
                            rollup[key] = int(value.split()[0]) * 1024
                mappings = (base / 'maps').read_text().splitlines()
                processes.append({'pid': pid, 'comm': (base / 'comm').read_text().strip(),
                                  'mapping_count': len(mappings), 'memory': rollup,
                                  'argv':[s.decode(errors='replace') for s in (base/'cmdline').read_bytes().split(b'\0') if s]})
                with (base / 'pagemap').open('rb', buffering=0) as pm, (base / 'mem').open('rb', buffering=0) as memory:
                    for mapping in mappings:
                        parts = mapping.split(None, 5)
                        bounds, perms, offset = parts[:3]
                        if 'r' not in perms:
                            continue
                        start, end = (int(x, 16) for x in bounds.split('-'))
                        path = parts[5] if len(parts) == 6 else '[anonymous]'
                        entries = array.array('Q')
                        entries.frombytes(os.pread(pm.fileno(), (end-start)//PAGE*8, start//PAGE*8))
                        for index, entry in enumerate(entries):
                            if not entry & (1 << 63) or not entry & MASK:
                                continue
                            pfn = entry & MASK
                            origin = [pid, path, int(offset, 16) + index*PAGE, perms]
                            key = str(pfn)
                            if key in pages:
                                pages[key]['origins'].append(origin)
                                continue
                            try:
                                data = os.pread(memory.fileno(), PAGE, start + index*PAGE)
                                if len(data) != PAGE:
                                    raise OSError('short page read')
                            except OSError:
                                errors.append({'pid': pid, 'path': path, 'address': start+index*PAGE,
                                               'error': 'unreadable resident page'})
                                continue
                            pages[key] = {'sha256': hashlib.sha256(data).hexdigest(),
                                          'zero': data == ZERO, 'origins': [origin],
                                          'pagemap_file_or_shmem': bool(entry&(1<<61)),
                                          'pagemap_exclusive': bool(entry&(1<<56)),
                                          'pagemap_soft_dirty': bool(entry&(1<<55))}
            except (ProcessLookupError, FileNotFoundError):
                exited.add(pid)
            except (OSError, ValueError) as exc:
                errors.append({'pid': pid, 'error': str(exc)})
        try:
            if pages:
                with open('/proc/kpageflags','rb',buffering=0) as flags:
                    for pfn,page in pages.items():
                        value=os.pread(flags.fileno(),8,int(pfn)*8)
                        page['kpageflags']=int.from_bytes(value,sys.byteorder) if len(value)==8 else None
        except OSError as exc:
            errors.append({'scope':'guest_kpageflags','error':str(exc)})
    finally:
        for pid in reversed(stopped):
            try:
                os.kill(pid, signal.SIGCONT)
            except ProcessLookupError:
                pass
    return {'label': label, 'page_size': PAGE, 'pages': pages, 'processes': processes,
            'errors': errors, 'capture_seconds': time.monotonic()-started,
            'exited_during_capture': sorted(exited),
            'pause_order':'ancestors first; descendants resumed first to preserve terminal job control',
            'scope': 'resident guest userspace; guest kernel/free RAM not content-hashed',
            'sampler_pid_excluded': own, 'hash_equivalence': 'sha256; potential sharing, not measured dedup savings'}


def main():
    if 'results_replay_page_snapshots=1' not in Path('/proc/cmdline').read_text().split():
        raise RuntimeError('page snapshot helper may run only in an opted-in replay guest')
    endpoint, label = sys.argv[1:]
    # A periodic observer and a turn-boundary request may otherwise stop one
    # another's sampler while holding each other's parent processes.
    with open('/run/results-page-snapshot.lock','a+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        result = snapshot(label)
    data = gzip.compress(json.dumps(result, separators=(',', ':')).encode(), compresslevel=1)
    request = Request(endpoint.removesuffix('/inference') + '/pages', data,
                      {'Content-Type': 'application/gzip'})
    with build_opener(ProxyHandler({})).open(request, timeout=120) as reply:
        reply.read()


if __name__ == '__main__':
    main()
