"""Count mapped physical frames across a cohort via Linux pagemap."""
import ctypes
import os
from collections import Counter
from contextlib import contextmanager

import numpy as np

PAGE_SIZE = os.sysconf("SC_PAGE_SIZE")
PFN_MASK = (1 << 55) - 1
FILE_OR_SHMEM = 1 << 61
PRESENT = 1 << 63
# Sparse physical address space in blocks of 65,536 frames.
BLOCK_SIZE = 1 << 16
ANON, FILE, SHARED = 1, 2, 4


def require_pagemap():
    touched = ctypes.c_ubyte(1)
    with open("/proc/self/pagemap", "rb", buffering=0) as stream:
        entry, = np.frombuffer(os.pread(stream.fileno(), 8, ctypes.addressof(touched) // PAGE_SIZE * 8),
                               dtype=np.dtype("=u8"))
    if not int(entry) & PRESENT or not int(entry) & PFN_MASK:
        raise ValueError("pagemap does not expose PFNs; run the sampler with host CAP_SYS_ADMIN")


class PhysicalPages:
    def __init__(self):
        self.blocks = {}

    def block(self, number):
        if number not in self.blocks:
            self.blocks[number] = np.zeros(BLOCK_SIZE, dtype=np.uint8)
        return self.blocks[number]

    @contextmanager
    def process(self, path):
        with path.open("rb", buffering=0) as stream:
            def scan(start, end):
                self.scan(stream.fileno(), start, end)

            yield scan

    def scan(self, fd, start, end):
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
            cohort[offsets] = existing | block[offsets] | np.where(existing, SHARED, 0).astype(np.uint8)
        return count

    def counts(self):
        counts = Counter({"unique_mapped_pages": 0, "cross_container_shared_pages": 0,
                          "cross_container_shared_anon_pages": 0,
                          "cross_container_shared_file_or_shmem_pages": 0,
                          "cross_container_shared_mixed_class_pages": 0})
        for block in self.blocks.values():
            counts["unique_mapped_pages"] += int(np.count_nonzero(block))
            for pattern, key in (
                (SHARED | ANON, "cross_container_shared_anon_pages"),
                (SHARED | FILE, "cross_container_shared_file_or_shmem_pages"),
                (SHARED | ANON | FILE, "cross_container_shared_mixed_class_pages"),
            ):
                counts[key] += int(np.count_nonzero(block == pattern))
            counts["cross_container_shared_pages"] += int(np.count_nonzero(block & SHARED))
        return dict(counts)
