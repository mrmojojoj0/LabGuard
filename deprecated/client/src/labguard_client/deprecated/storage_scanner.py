"""Archived pre-optimization storage scanner.

This module is retained for reference and is not used by the active agent.
Storage scans now run through ``features.storage.optimized``.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from labguard_client.features.storage import operations


def _scan_volume(root: Path, volume_roots: list[Path], deadline: float | None,
                 entry_budget: list[int] | None, scan_root: Path | None = None,
                 include_files: bool = False, base_depth: int = 0,
                 max_depth: int | None = operations.MAX_SCAN_DEPTH) -> tuple[list[dict], bool]:
    """Run the deprecated scanner implementation for comparison/reference."""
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
                    if child.name.casefold() == operations.QUARANTINE_DIRECTORY.casefold():
                        continue
                    if operations._is_reparse_or_link(child):
                        partial = True
                        continue
                    try:
                        if child.is_dir(follow_symlinks=False):
                            if ((entry_budget is not None and entry_budget[0] <= 0)
                                    or (max_depth is not None and depth >= max_depth)):
                                partial = True
                                continue
                            if entry_budget is not None:
                                entry_budget[0] -= 1
                            child_dirs.append(Path(child.path))
                        else:
                            size_bytes = max(0, child.stat(follow_symlinks=False).st_size)
                            direct_bytes += size_bytes
                            if include_files and path == scan_root:
                                if ((entry_budget is not None and entry_budget[0] <= 0)
                                        or (max_depth is not None and depth >= max_depth)):
                                    partial = True
                                    continue
                                if entry_budget is not None:
                                    entry_budget[0] -= 1
                                child_files.append((Path(child.path), size_bytes))
                    except OSError:
                        partial = True
        except OSError:
            partial = True
        if deadline is not None and time.monotonic() >= deadline:
            partial = True
        if entry_budget is not None and entry_budget[0] <= 0:
            partial = True
        child_dirs.sort(key=lambda child_path: (
            not any(child_path == volume or operations._is_within(volume, child_path)
                    for volume in volume_roots),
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
                    "quarantinable": operations._is_quarantinable(file_path, volume_roots),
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
                    "quarantinable": operations._is_quarantinable(path, volume_roots),
                })
            else:
                partial = True
        return total_bytes

    visit(scan_root, base_depth)
    return entries, partial


def scan_storage_legacy(path: str | None = None) -> dict:
    """Run the archived scanner; never called by active storage workflows."""
    return operations._scan_storage(path, _scan_volume)
