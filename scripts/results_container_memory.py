"""Read Linux cgroup v2 and smaps for host-local Docker containers."""
import os
import re
from collections import Counter
from contextlib import nullcontext
from pathlib import Path

PROC = Path("/proc")
CGROUP = Path("/sys/fs/cgroup")
HEADER = re.compile(
    r"^([0-9a-f]+)-([0-9a-f]+)\s+([r-][w-][x-][sp])\s+[0-9a-f]+\s+\S+\s+(\d+)[ \t]*(.*)$"
)
SMAPS_FIELDS = {
    "Rss": "rss_bytes", "Pss": "pss_bytes", "Anonymous": "anonymous_bytes",
    "Shared_Clean": "shared_clean_bytes", "Shared_Dirty": "shared_dirty_bytes",
    "Private_Clean": "private_clean_bytes", "Private_Dirty": "private_dirty_bytes",
    "Shared_Hugetlb": "shared_hugetlb_bytes", "Private_Hugetlb": "private_hugetlb_bytes",
}
COUNTS = ("vmas", "anonymous_backed_vmas", "file_backed_vmas", "map_shared_vmas", "map_private_vmas",
          "resident_anonymous_vmas", "resident_shared_vmas")


def smaps(lines, scan_pages=None):
    totals = Counter(dict.fromkeys((*SMAPS_FIELDS.values(), *COUNTS), 0))
    mapping = {}
    header = None
    for line in lines:
        match = HEADER.match(line)
        if match:
            if header:
                add_mapping(totals, header, mapping, scan_pages)
            header = match.groups()
            mapping = {}
        elif header:
            name, _, value = line.partition(":")
            if name in SMAPS_FIELDS:
                mapping[SMAPS_FIELDS[name]] = int(value.split()[0]) * 1024
    if header:
        add_mapping(totals, header, mapping, scan_pages)
    return totals


def add_mapping(totals, header, mapping, scan_pages):
    start, end, perms, inode, path = header
    totals.update(mapping)
    totals["vmas"] += 1
    totals["anonymous_backed_vmas" if inode == "0" else "file_backed_vmas"] += 1
    totals["map_shared_vmas" if perms.endswith("s") else "map_private_vmas"] += 1
    totals["resident_anonymous_vmas"] += mapping.get("anonymous_bytes", 0) > 0
    totals["resident_shared_vmas"] += any(mapping.get(field, 0) for field in (
        "shared_clean_bytes", "shared_dirty_bytes", "shared_hugetlb_bytes"))
    if scan_pages and any(mapping.get(field, 0) for field in (
        "rss_bytes", "shared_hugetlb_bytes", "private_hugetlb_bytes"
    )):
        scan_pages(int(start, 16), int(end, 16), path or "[anonymous]", perms[-1])


def cgroup_path(pid):
    for line in (PROC / str(pid) / "cgroup").read_text().splitlines():
        if line.startswith("0::/"):
            path = CGROUP / line.removeprefix("0::/")
            if path.is_relative_to(CGROUP) and ".." not in path.parts:
                return path
    raise ValueError(f"no cgroup v2 path for PID {pid}")


def sample(pid, container_id, pages=None):
    root = cgroup_path(pid)
    if root.name not in {container_id, f"docker-{container_id}.scope"}:
        raise ValueError(f"container {container_id} has no matching local cgroup for PID {pid}")
    pids = set()
    for directory, _, _ in os.walk(root, onerror=raise_error):
        try:
            pids.update(map(int, (Path(directory) / "cgroup.procs").read_text().split()))
        except FileNotFoundError:
            if Path(directory) == root:
                raise
    totals = Counter()
    errors = []
    measured = vanished = 0
    for member in sorted(pids):
        try:
            if not cgroup_path(member).is_relative_to(root):
                vanished += 1
                continue
            path = PROC / str(member)
            page_scan = pages.process(path / "pagemap") if pages is not None else nullcontext()
            with (path / "smaps").open() as stream, page_scan as scan:
                stats = smaps(stream, scan)
            if not stats["vmas"] or not cgroup_path(member).is_relative_to(root):
                vanished += 1
                continue
        except (FileNotFoundError, ProcessLookupError):
            vanished += 1
            continue
        except (OSError, ValueError) as exc:
            errors.append(f"PID {member}: {exc}")
            continue
        totals.update(stats)
        measured += 1
    current = int((root / "memory.current").read_text())
    stats = dict(line.split() for line in (root / "memory.stat").read_text().splitlines())
    return {
        **totals, "processes": measured, "vanished_processes": vanished, "errors": errors,
        "cgroup_current_bytes": current,
        **{f"cgroup_{field}_bytes": int(stats[field]) for field in ("anon", "file", "shmem")},
    }


def raise_error(error):
    raise error
