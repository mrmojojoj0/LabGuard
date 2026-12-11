import json
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from labguard_client.deprecated import storage_scanner
from labguard_client.features.storage import operations, optimized


@pytest.fixture
def storage_tree(tmp_path, monkeypatch):
    volume = tmp_path / "C"
    user_root = volume / "Users" / "alice"
    downloads = user_root / "Downloads"
    first = downloads / "large"
    nested = first / "nested"
    other = volume / "Program Files" / "example"
    nested.mkdir(parents=True)
    other.mkdir(parents=True)
    (nested / "data.bin").write_bytes(b"x" * 123)
    (other / "app.bin").write_bytes(b"y" * 456)
    monkeypatch.setattr(operations, "_fixed_volume_roots", lambda: [volume])
    monkeypatch.setattr(operations, "_mounted_volume_roots", lambda: [volume])
    monkeypatch.setattr(operations.psutil, "disk_usage", lambda _path: type(
        "Usage", (), {"total": 1000, "used": 700, "free": 300})())
    return volume, downloads, first, other


def test_scan_returns_only_volume_children_with_aggregate_directory_sizes(
        storage_tree, monkeypatch):
    volume, _downloads, first, other = storage_tree
    result = storage_scanner.scan_storage_legacy()
    entries = {item["path"]: item for item in result["entries"]}

    assert entries[str(volume / "Users")]["size_bytes"] == 123
    assert entries[str(volume / "Program Files")]["size_bytes"] == 456
    assert str(first) not in entries
    assert entries[str(volume / "Users")]["kind"] == "DIRECTORY"
    assert entries[str(volume / "Users")]["quarantinable"] is False
    assert entries[str(volume / "Program Files")]["quarantinable"] is False
    assert all(item["kind"] == "DIRECTORY" for item in result["entries"])
    assert result["volumes"] == [{
        "root": str(volume), "total_bytes": 1000, "used_bytes": 700, "free_bytes": 300,
    }]
    assert result["partial"] is False


def test_folder_scan_lists_only_immediate_contents_and_aggregate_sizes(storage_tree):
    _volume, downloads, first, _other = storage_tree
    (downloads / "top-level.log").write_bytes(b"z" * 10)

    result = storage_scanner.scan_storage_legacy(str(downloads))
    entries = {item["path"]: item for item in result["entries"]}

    large = downloads / "large"
    nested_file = first / "nested" / "data.bin"
    top_level_file = downloads / "top-level.log"
    assert entries[str(downloads)]["kind"] == "DIRECTORY"
    assert entries[str(large)]["size_bytes"] == 123
    assert entries[str(top_level_file)]["kind"] == "FILE"
    assert entries[str(top_level_file)]["size_bytes"] == 10
    assert entries[str(top_level_file)]["quarantinable"] is True
    assert str(nested_file) not in entries
    assert result["partial"] is False


def test_optimized_folder_scan_preserves_results_and_quarantine_hints(storage_tree):
    _volume, downloads, _first, _other = storage_tree
    (downloads / "top-level.log").write_bytes(b"z" * 10)

    current = storage_scanner.scan_storage_legacy(str(downloads))
    optimized_result = optimized.scan_storage_optimized(str(downloads))

    assert optimized_result["volumes"] == current["volumes"]
    assert optimized_result["entries"] == current["entries"]
    assert optimized_result["partial"] == current["partial"]
    assert optimized_result["truncated"] == current["truncated"]


def test_optimized_volume_overview_preserves_current_results(storage_tree):
    current = storage_scanner.scan_storage_legacy()
    optimized_result = optimized.scan_storage_optimized()

    assert optimized_result["volumes"] == current["volumes"]
    assert optimized_result["entries"] == current["entries"]
    assert optimized_result["partial"] == current["partial"]
    assert optimized_result["truncated"] == current["truncated"]


def test_folder_scan_is_not_limited_by_volume_scan_bounds(storage_tree, monkeypatch):
    _volume, downloads, _first, _other = storage_tree
    monkeypatch.setattr(operations, "MAX_SCAN_DEPTH", 1)
    monkeypatch.setattr(operations, "MAX_SCAN_ENTRIES", 1)
    monkeypatch.setattr(operations, "MAX_SCAN_SECONDS", 0)

    result = storage_scanner.scan_storage_legacy(str(downloads))
    entries = {item["path"]: item for item in result["entries"]}

    assert entries[str(downloads / "large")]["size_bytes"] == 123
    assert result["partial"] is False
    assert result["truncated"] is False


def test_scan_does_not_follow_symlinked_directories(storage_tree, tmp_path):
    volume, _downloads, _first, _other = storage_tree
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.bin").write_bytes(b"x" * 999)
    link = volume / "Users" / "alice" / "Downloads" / "linked"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Symlink creation is not permitted")

    result = storage_scanner.scan_storage_legacy()

    assert all(item["path"] != str(link) for item in result["entries"])
    assert all("secret.bin" not in item["path"] for item in result["entries"])


def test_scan_marks_directory_budget_truncation(storage_tree, monkeypatch):
    monkeypatch.setattr(operations, "MAX_SCAN_ENTRIES", 1)

    result = storage_scanner.scan_storage_legacy()

    assert result["truncated"] is True
    assert result["partial"] is True
    assert len(result["entries"]) <= 1


def test_fixed_volume_roots_include_fixed_logical_drives(monkeypatch):
    drive_types = {"C:\\": 3, "D:\\": 3, "E:\\": 2}
    kernel32 = SimpleNamespace(
        GetLogicalDrives=lambda: (1 << 2) | (1 << 3) | (1 << 4),
        GetDriveTypeW=lambda root: drive_types[root],
    )
    monkeypatch.setattr(operations.platform, "system", lambda: "Windows")
    monkeypatch.setattr(operations.psutil, "disk_partitions", lambda all: [])
    monkeypatch.setattr(operations.ctypes, "windll", SimpleNamespace(kernel32=kernel32), raising=False)

    roots = operations._fixed_volume_roots()

    assert roots == [Path("C:\\"), Path("D:\\")]


def test_mounted_roots_include_all_logical_drive_types_and_mountpoints(monkeypatch):
    drive_types = {"C:\\": 3, "D:\\": 2, "E:\\": 4, "F:\\": 5}
    kernel32 = SimpleNamespace(
        GetLogicalDrives=lambda: (1 << 2) | (1 << 3) | (1 << 4) | (1 << 5),
        GetDriveTypeW=lambda root: drive_types[root],
    )
    monkeypatch.setattr(operations.platform, "system", lambda: "Windows")
    mounted_path = Path("C:\\MountedVolume")
    monkeypatch.setattr(
        operations.psutil,
        "disk_partitions",
        lambda all: [SimpleNamespace(mountpoint=str(mounted_path))] if all else [],
    )
    monkeypatch.setattr(
        operations.ctypes, "windll", SimpleNamespace(kernel32=kernel32), raising=False,
    )

    roots = operations._mounted_volume_roots()

    assert roots == [
        Path("C:\\"), Path("D:\\"), Path("E:\\"), Path("F:\\"), mounted_path,
    ]


def test_volume_overview_keeps_mounted_roots_when_capacity_is_unavailable(
        storage_tree, tmp_path, monkeypatch):
    volume, _downloads, _first, _other = storage_tree
    read_only_volume = tmp_path / "read-only"
    read_only_volume.mkdir()
    monkeypatch.setattr(
        operations, "_mounted_volume_roots", lambda: [volume, read_only_volume])

    def disk_usage(path):
        if Path(path) == read_only_volume:
            raise OSError("capacity unavailable")
        return SimpleNamespace(total=1000, used=700, free=300)

    monkeypatch.setattr(operations.psutil, "disk_usage", disk_usage)

    result = storage_scanner.scan_storage_legacy()

    assert [item["root"] for item in result["volumes"]] == [
        str(volume), str(read_only_volume),
    ]
    assert result["volumes"][1] == {
        "root": str(read_only_volume),
        "total_bytes": None,
        "used_bytes": None,
        "free_bytes": None,
    }
    assert result["partial"] is True


def test_quarantine_and_restore_are_recoverable(storage_tree, tmp_path):
    _volume, _downloads, target, _other = storage_tree
    request_id = str(uuid4())

    quarantined = operations.quarantine_path(
        str(target), request_id, 123, "DIRECTORY", tmp_path / "agent-state")

    assert not target.exists()
    assert Path(quarantined["original_path"]) == target
    assert quarantined["kind"] == "DIRECTORY"
    state_dir = tmp_path / "agent-state"
    index_path = operations._index_path(state_dir)
    legacy_index = json.loads(index_path.read_text(encoding="utf-8"))
    legacy_index[0].pop("kind")
    index_path.write_text(json.dumps(legacy_index), encoding="utf-8")
    items = operations.list_quarantined(state_dir)
    assert len(items) == 1
    assert items[0]["quarantine_id"] == quarantined["quarantine_id"]
    assert items[0]["kind"] == "DIRECTORY"

    restored = operations.restore_quarantined(
        quarantined["quarantine_id"], tmp_path / "agent-state")

    assert target.is_dir()
    assert restored["original_path"] == str(target)
    assert restored["kind"] == "DIRECTORY"
    assert operations.list_quarantined(tmp_path / "agent-state") == []


def test_file_quarantine_and_restore_are_recoverable(storage_tree, tmp_path):
    _volume, _downloads, target, _other = storage_tree
    file_path = target / "nested" / "data.bin"
    state_dir = tmp_path / "agent-state"

    quarantined = operations.quarantine_path(
        str(file_path), str(uuid4()), 123, "FILE", state_dir)

    assert not file_path.exists()
    assert quarantined["kind"] == "FILE"
    assert operations.list_quarantined(state_dir)[0]["kind"] == "FILE"
    restored = operations.restore_quarantined(quarantined["quarantine_id"], state_dir)
    assert file_path.is_file()
    assert restored["kind"] == "FILE"


def test_quarantine_rejects_item_kind_changes(storage_tree, tmp_path):
    _volume, _downloads, target, _other = storage_tree
    file_path = target / "nested" / "data.bin"

    with pytest.raises(operations.StorageOperationError, match="path_type_changed"):
        operations.quarantine_path(
            str(file_path), str(uuid4()), 123, "DIRECTORY",
            tmp_path / "agent-state")

    assert file_path.is_file()


def test_quarantine_rejects_paths_outside_approved_user_roots(storage_tree, tmp_path):
    _volume, _downloads, _target, other = storage_tree

    with pytest.raises(operations.StorageOperationError, match="path_not_allowed"):
        operations.quarantine_path(
            str(other), str(uuid4()), 456, "DIRECTORY",
            tmp_path / "agent-state")

    assert other.is_dir()


def test_quarantine_rejects_reparse_path_even_when_it_is_inside_an_allowed_root(
        storage_tree, tmp_path):
    _volume, downloads, _target, other = storage_tree
    link = downloads / "linked-folder"
    try:
        link.symlink_to(other, target_is_directory=True)
    except OSError:
        pytest.skip("Symlink creation is not permitted")

    with pytest.raises(operations.StorageOperationError, match="path_not_allowed"):
        operations.quarantine_path(
            str(link), str(uuid4()), 456, "DIRECTORY",
            tmp_path / "agent-state")

    assert other.is_dir()


def test_quarantine_request_replay_does_not_move_a_second_folder(
        storage_tree, tmp_path):
    _volume, _downloads, target, _other = storage_tree
    request_id = str(uuid4())
    state_dir = tmp_path / "agent-state"

    first = operations.quarantine_path(str(target), request_id, 123, "DIRECTORY", state_dir)
    replay = operations.quarantine_path(str(target), request_id, 123, "DIRECTORY", state_dir)

    assert replay == first
    assert len(operations.list_quarantined(state_dir)) == 1


def test_bulk_purge_removes_indexed_files_and_folders(storage_tree, tmp_path):
    _volume, downloads, folder, _other = storage_tree
    file_path = downloads / "old.log"
    file_path.write_bytes(b"old")
    state_dir = tmp_path / "agent-state"
    folder_item = operations.quarantine_path(
        str(folder), str(uuid4()), 123, "DIRECTORY", state_dir)
    file_item = operations.quarantine_path(
        str(file_path), str(uuid4()), 3, "FILE", state_dir)

    results = operations.purge_quarantined(
        [folder_item["quarantine_id"], file_item["quarantine_id"]], state_dir)

    assert [item["status"] for item in results] == ["PURGED", "PURGED"]
    assert not folder.exists()
    assert not file_path.exists()
    assert operations.list_quarantined(state_dir) == []


def test_bulk_purge_removes_read_only_files(storage_tree, tmp_path):
    _volume, _downloads, folder, _other = storage_tree
    state_dir = tmp_path / "agent-state"
    item = operations.quarantine_path(
        str(folder), str(uuid4()), 123, "DIRECTORY", state_dir)
    quarantine_path = Path(
        operations._load_quarantine_index(state_dir)[0]["quarantine_path"])
    read_only_file = quarantine_path / "nested" / "data.bin"
    read_only_file.chmod(0o444)

    results = operations.purge_quarantined([item["quarantine_id"]], state_dir)

    assert results[0]["status"] == "PURGED"
    assert not quarantine_path.exists()


def test_bulk_purge_does_not_follow_nested_symlinks(storage_tree, tmp_path):
    _volume, _downloads, folder, _other = storage_tree
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "keep.bin"
    secret.write_bytes(b"keep")
    link = folder / "nested" / "outside-link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Symlink creation is not permitted")
    state_dir = tmp_path / "agent-state"
    item = operations.quarantine_path(
        str(folder), str(uuid4()), 123, "DIRECTORY", state_dir)

    results = operations.purge_quarantined([item["quarantine_id"]], state_dir)

    assert results[0]["status"] == "PURGED"
    assert secret.read_bytes() == b"keep"


def test_bulk_purge_reports_unknown_items_without_deleting_other_data(
        storage_tree, tmp_path):
    _volume, downloads, _folder, _other = storage_tree
    file_path = downloads / "keep.log"
    file_path.write_bytes(b"keep")
    state_dir = tmp_path / "agent-state"

    results = operations.purge_quarantined([str(uuid4())], state_dir)

    assert results[0]["status"] == "FAILED"
    assert results[0]["result_code"] == "quarantine_not_found"
    assert file_path.read_bytes() == b"keep"
