from __future__ import annotations

import os
import stat
import time
from pathlib import Path

from . import operations


def _is_quarantinable_candidate(path: Path, allowed_roots: list[Path]) -> bool:
    lexical = Path(os.path.abspath(path))
    for root in allowed_roots:
        lexical_root = Path(os.path.abspath(root))
        if lexical != lexical_root and operations._is_within(lexical, lexical_root):
            return True
    return False


def _scan_volume_optimized(
        root: Path, allowed_roots: list[Path], deadline: float | None,
        entry_budget: list[int] | None, scan_root: Path | None = None,
        include_files: bool = False, base_depth: int = 0,
        max_depth: int | None = operations.MAX_SCAN_DEPTH) -> tuple[list[dict], bool]:
    entries: list[dict] = []
    partial = False
    scan_root = scan_root or root

    def visit(path: Path, depth: int) -> int:
        nonlocal partial
        if ((deadline is not None and time.monotonic() >= deadline)
                or (max_depth is not None and depth > max_depth)):
            partial = True
            return 0

        direct_bytes = 0
        child_files: list[tuple[Path, int]] = []
        child_dirs: list[Path] = []
        try:
            with os.scandir(path) as children:
                for child in children:
                    if deadline is not None and time.monotonic() >= deadline:
                        partial = True
                        break
                    if child.name == operations.QUARANTINE_DIRECTORY:
                        continue
                    try:
                        metadata = child.stat(follow_symlinks=False)
                    except OSError:
                        partial = True
                        continue
                    if (stat.S_ISLNK(metadata.st_mode)
                            or getattr(metadata, "st_file_attributes", 0) & 0x400):
                        partial = True
                        continue

                    if stat.S_ISDIR(metadata.st_mode):
                        if ((entry_budget is not None and entry_budget[0] <= 0)
                                or (max_depth is not None and depth >= max_depth)):
                            partial = True
                            continue
                        if entry_budget is not None:
                            entry_budget[0] -= 1
                        child_dirs.append(Path(child.path))
                    elif stat.S_ISREG(metadata.st_mode):
                        size_bytes = max(0, metadata.st_size)
                        direct_bytes += size_bytes
                        if include_files and path == scan_root:
                            if ((entry_budget is not None and entry_budget[0] <= 0)
                                    or (max_depth is not None and depth >= max_depth)):
                                partial = True
                                continue
                            if entry_budget is not None:
                                entry_budget[0] -= 1
                            child_files.append((Path(child.path), size_bytes))
                    else:
                        partial = True
        except OSError:
            partial = True

        if deadline is not None and time.monotonic() >= deadline:
            partial = True
        if entry_budget is not None and entry_budget[0] <= 0:
            partial = True
        if entry_budget is not None:
            child_dirs.sort(key=lambda child_path: (
                not any(child_path == allowed
                        or operations._is_within(allowed, child_path)
                        for allowed in allowed_roots),
                child_path.name.casefold(),
            ))

        total_bytes = direct_bytes
        for child_path in child_dirs:
            total_bytes += visit(child_path, depth + 1)

        for file_path, size_bytes in child_files:
            path_text = str(file_path)
            if len(path_text) <= 1024:
                entries.append({
                    "path": path_text,
                    "parent_path": str(path),
                    "volume_root": str(root),
                    "name": file_path.name[:256],
                    "size_bytes": size_bytes,
                    "depth": depth + 1,
                    "kind": "FILE",
                    "quarantinable": _is_quarantinable_candidate(
                        file_path, allowed_roots),
                })
            else:
                partial = True

        if path != root and (path == scan_root or path.parent == scan_root):
            path_text = str(path)
            if len(path_text) <= 1024:
                entries.append({
                    "path": path_text,
                    "parent_path": str(path.parent),
                    "volume_root": str(root),
                    "name": path.name[:256],
                    "size_bytes": total_bytes,
                    "depth": max(depth, 1),
                    "kind": "DIRECTORY",
                    "quarantinable": _is_quarantinable_candidate(
                        path, allowed_roots),
                })
            else:
                partial = True
        return total_bytes

    visit(scan_root, base_depth)
    return entries, partial


def scan_storage_optimized(path: str | None = None) -> dict:
    return operations._scan_storage(path, _scan_volume_optimized)
