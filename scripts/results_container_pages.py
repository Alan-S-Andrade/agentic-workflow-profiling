"""Count mapped physical frames across a cohort via Linux pagemap."""
import ctypes
import os
from collections import Counter, defaultdict
from contextlib import contextmanager

import numpy as np

PAGE_SIZE = os.sysconf("SC_PAGE_SIZE")
PFN_MASK = (1 << 55) - 1
FILE_OR_SHMEM = 1 << 61
PRESENT = 1 << 63
# Sparse physical address space in blocks of 65,536 frames.
BLOCK_SIZE = 1 << 16
ANON, FILE, SHARED = 1, 2, 4
PAGE_CLASSES = {ANON: "anonymous", FILE: "file_or_shared_anon"}
KPAGEFLAGS = "/proc/kpageflags"
PAGE_FLAGS = {12: "anon", 14: "swapbacked", 21: "ksm", 24: "zero_page"}


def workload_sharing(workloads):
    """Count PFNs by workload ownership, independent of session multiplicity."""
    union = PhysicalPages()
    within = {}
    for name, pages in workloads.items():
        within[name] = pages.counts()
        union.add_container(pages)
    counts = union.counts()
    pairs = []
    names = sorted(workloads)
    for index, left in enumerate(names):
        for right in names[index + 1:]:
            a, b = workloads[left], workloads[right]
            shared = sum(int(np.count_nonzero((a.blocks[number] != 0) & (b.blocks[number] != 0)))
                         for number in a.blocks.keys() & b.blocks.keys())
            pairs.append(dict(left=left, right=right, shared_pages=shared,
                              shared_bytes=shared * PAGE_SIZE))
    origins = []
    for name, pages in workloads.items():
        if pages.mappings is None:
            continue
        # Use global workload-sharing flags while retaining each workload's paths.
        attributed = PhysicalPages(attribute=True)
        attributed.blocks = union.blocks
        attributed.mappings = pages.mappings
        for row in attributed.attribution():
            origins.append(dict(workload=name, mapping=row['mapping'], mode=row['mode'],
                                pagemap_class=row['pagemap_class'], unique_pages=row['unique_pages'],
                                cross_workload_shared_pages=row['cross_container_shared_pages']))
    return dict(unique_pages=counts['unique_mapped_pages'],
                cross_workload_shared_pages=counts['cross_container_shared_pages'],
                cross_workload_shared_bytes=counts['cross_container_shared_pages'] * PAGE_SIZE,
                within_workload=within, pairs=pairs, origins=origins,
                note='Pair overlaps are non-additive; a frame may belong to more than two workloads.')


def require_pagemap():
    touched = ctypes.c_ubyte(1)
    with open("/proc/self/pagemap", "rb", buffering=0) as stream:
        entry, = np.frombuffer(os.pread(stream.fileno(), 8, ctypes.addressof(touched) // PAGE_SIZE * 8),
                               dtype=np.dtype("=u8"))
    if not int(entry) & PRESENT or not int(entry) & PFN_MASK:
        raise ValueError("pagemap does not expose PFNs; run the sampler with host CAP_SYS_ADMIN")


class PhysicalPages:
    def __init__(self, *, attribute=False):
        self.blocks = {}
        self.mappings = defaultdict(list) if attribute else None

    def block(self, number):
        if number not in self.blocks:
            self.blocks[number] = np.zeros(BLOCK_SIZE, dtype=np.uint8)
        return self.blocks[number]

    @contextmanager
    def process(self, path):
        with path.open("rb", buffering=0) as stream:
            def scan(start, end, path, mode):
                self.scan(stream.fileno(), start, end, path, mode)

            yield scan

    def scan(self, fd, start, end, path, mode):
        first, last = start // PAGE_SIZE, end // PAGE_SIZE
        while first < last:
            count = min(last - first, 1 << 18)
            data = os.pread(fd, count * 8, first * 8)
            if len(data) != count * 8:
                raise ProcessLookupError("pagemap became unreadable during sampling")
            entries = np.frombuffer(data, dtype=np.dtype("=u8"))
            entries = entries[(entries & PRESENT) != 0]
            frames = entries & PFN_MASK
            kind = np.where(entries & FILE_OR_SHMEM, FILE, ANON).astype(np.uint8)
            frames, kind = frames[frames != 0], kind[frames != 0]
            if self.mappings is not None:
                for flag, name in PAGE_CLASSES.items():
                    mapped = frames[kind == flag]
                    if len(mapped):
                        self.mappings[path, mode, name].append(mapped)
            # Sort/group addresses once so adding file and anonymous page aliases is idempotent.
            order = frames.argsort()
            frames, kind = frames[order], kind[order]
            blocks = frames // BLOCK_SIZE
            starts = np.flatnonzero(np.r_[True, blocks[1:] != blocks[:-1]]) if len(blocks) else ()
            for index, before in enumerate(starts):
                after = starts[index + 1] if index + 1 < len(starts) else len(frames)
                block = self.block(int(blocks[before]))
                np.bitwise_or.at(block, frames[before:after] % BLOCK_SIZE, kind[before:after])
            first += count

    def add_container(self, pages):
        count = 0
        for number, block in pages.blocks.items():
            offsets = np.flatnonzero(block)
            count += len(offsets)
            cohort = self.block(number)
            existing = cohort[offsets]
            cohort[offsets] = existing | (block[offsets] & (ANON | FILE)) | np.where(existing, SHARED, 0).astype(np.uint8)
        if self.mappings is not None:
            for key, ranges in pages.mappings.items():
                self.mappings[key].append(np.unique(np.concatenate(ranges)))
        return count

    def counts(self):
        counts = Counter({"unique_mapped_pages": 0, "cross_container_shared_pages": 0,
                          "cross_container_shared_anon_pages": 0,
                          "cross_container_shared_file_or_shmem_pages": 0,
                          "cross_container_shared_mixed_class_pages": 0,
                          "single_container_pages": 0, "single_container_anon_pages": 0,
                          "single_container_file_or_shmem_pages": 0,
                          "single_container_mixed_class_pages": 0})
        for block in self.blocks.values():
            counts["unique_mapped_pages"] += int(np.count_nonzero(block))
            for pattern, key in (
                (SHARED | ANON, "cross_container_shared_anon_pages"),
                (SHARED | FILE, "cross_container_shared_file_or_shmem_pages"),
                (SHARED | ANON | FILE, "cross_container_shared_mixed_class_pages"),
                (ANON, "single_container_anon_pages"),
                (FILE, "single_container_file_or_shmem_pages"),
                (ANON | FILE, "single_container_mixed_class_pages"),
            ):
                counts[key] += int(np.count_nonzero(block == pattern))
            counts["cross_container_shared_pages"] += int(np.count_nonzero(block & SHARED))
        counts["single_container_pages"] = counts["unique_mapped_pages"] - counts["cross_container_shared_pages"]
        return dict(counts)

    def attribution(self):
        rows = []
        for (path, mode, kind), containers in self.mappings.items():
            frames, owners = np.unique(np.concatenate(containers), return_counts=True)
            shared = 0
            addresses = frames // BLOCK_SIZE
            boundaries = np.r_[0, np.flatnonzero(addresses[1:] != addresses[:-1]) + 1, len(frames)]
            for before, after in zip(boundaries[:-1], boundaries[1:]):
                flags = self.blocks[int(addresses[before])][frames[before:after] % BLOCK_SIZE]
                shared += int(np.count_nonzero(flags & SHARED))
            rows.append({
                "mapping": path,
                "mode": "shared" if mode == "s" else "private",
                "pagemap_class": kind,
                "containers": len(containers),
                "unique_pages": len(frames),
                "single_container_pages": len(frames) - shared,
                "cross_container_shared_pages": shared,
                "cross_container_shared_with_same_mapping": int(np.count_nonzero(owners >= 2)),
            })
        return sorted(rows, key=lambda row: (-row["cross_container_shared_pages"], row["mapping"],
                                              row["mode"], row["pagemap_class"]))

    def shared_page_flags(self):
        """Count kernel flags on cohort-shared PFNs at the end of the scan."""
        totals = dict.fromkeys(PAGE_FLAGS.values(), 0)
        entries_per_read = PAGE_SIZE // 8
        with open(KPAGEFLAGS, "rb", buffering=0) as stream:
            for number, block in self.blocks.items():
                frames = np.flatnonzero(block & SHARED) + number * BLOCK_SIZE
                chunks = frames // entries_per_read
                if not len(chunks):
                    continue
                boundaries = np.r_[0, np.flatnonzero(chunks[1:] != chunks[:-1]) + 1, len(chunks)]
                for before, after in zip(boundaries[:-1], boundaries[1:]):
                    data = os.pread(stream.fileno(), PAGE_SIZE, int(chunks[before]) * PAGE_SIZE)
                    offsets = frames[before:after] % entries_per_read
                    flags = np.frombuffer(data, dtype=np.dtype("=u8"))
                    if len(flags) <= offsets[-1]:
                        raise OSError("could not read flags for all shared physical frames")
                    for bit, name in PAGE_FLAGS.items():
                        totals[name] += int(np.count_nonzero(flags[offsets] & (1 << bit)))
        return totals
