"""Stage and install authenticated client wheel updates from the Windows service."""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import importlib.util
import json
import logging
import os
from pathlib import Path
import re
import shutil
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zlib
import zipfile
from datetime import UTC, datetime, timedelta
from email.parser import Parser
from uuid import UUID

from packaging.utils import InvalidWheelFilename, canonicalize_name, parse_wheel_filename
from packaging.version import InvalidVersion, Version

MAX_WHEEL_BYTES = 2 * 1024 * 1024 * 1024
_CAPABILITY = re.compile(r"^[A-Za-z0-9_-]{40,100}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.!+_-]{0,49}$")
_DELIVERY_FIELDS = {
    "delivery_id", "filename", "file_size", "sha256", "capability", "expires_at",
    "purpose", "target_version",
}
_SERVICE_NAME = "LabGuardAgent"
_REQUEST_NAME = "agent-update-request.json"
_RESULT_NAME = "agent-update-result.json"
_STALE_REQUEST_AGE = timedelta(minutes=30)


class AgentUpdateError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _wheel_version(path: Path) -> str:
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            metadata_names = [name for name in names
                              if re.fullmatch(r"labguard_client-[^/]+\.dist-info/METADATA", name)]
            if len(metadata_names) != 1 or len(names) > 10000:
                raise AgentUpdateError("invalid_wheel_metadata")
            info = archive.getinfo(metadata_names[0])
            if info.file_size > 1024 * 1024:
                raise AgentUpdateError("invalid_wheel_metadata")
            metadata = Parser().parsestr(archive.read(info).decode("utf-8"))
    except (OSError, RuntimeError, zlib.error, zipfile.BadZipFile, UnicodeDecodeError) as exc:
        raise AgentUpdateError("invalid_wheel_metadata") from exc
    normalized_name = re.sub(r"[-_.]+", "-", (metadata.get("Name") or "").strip()).casefold()
    raw_version = (metadata.get("Version") or "").strip()
    if normalized_name != "labguard-client" or not _VERSION.fullmatch(raw_version):
        raise AgentUpdateError("invalid_wheel_metadata")
    try:
        return str(Version(raw_version))
    except InvalidVersion as exc:
        raise AgentUpdateError("invalid_wheel_metadata") from exc


def _current_version() -> Version:
    try:
        return Version(importlib.metadata.version("labguard-client"))
    except (importlib.metadata.PackageNotFoundError, InvalidVersion) as exc:
        raise AgentUpdateError("installed_version_unavailable") from exc


def _validated_wheel_filename(filename: object, target: Version) -> str:
    if (not isinstance(filename, str) or len(filename) > 255
            or Path(filename).name != filename or Path(filename).suffix.casefold() != ".whl"
            or any(char in filename for char in ("/", "\\", ":", "\x00", '"', "|", "?", "*"))):
        raise AgentUpdateError("invalid_update_filename")
    try:
        distribution, version, _build, _tags = parse_wheel_filename(filename)
    except InvalidWheelFilename as exc:
        raise AgentUpdateError("invalid_update_filename") from exc
    if canonicalize_name(distribution) != "labguard-client" or version != target:
        raise AgentUpdateError("invalid_update_filename")
    return filename


def _remove_staged_wheel(update_dir: Path, delivery_id: str) -> None:
    (update_dir / f"{delivery_id}.whl").unlink(missing_ok=True)
    shutil.rmtree(update_dir / delivery_id, ignore_errors=True)


def _atomic_json(path: Path, payload: dict) -> None:
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
    os.replace(temp, path)


def _request_age(path: Path, request: dict) -> timedelta:
    try:
        created_at = datetime.fromisoformat(request["created_at"])
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=UTC)
        return datetime.now(UTC) - created_at
    except (KeyError, TypeError, ValueError):
        try:
            return timedelta(seconds=max(0, time.time() - path.stat().st_mtime))
        except OSError:
            return _STALE_REQUEST_AGE + timedelta(seconds=1)


def _download_wheel(server_url: str, ssl_context: ssl.SSLContext,
                    payload: dict, destination: Path) -> None:
    if not isinstance(payload, dict) or set(payload) != _DELIVERY_FIELDS:
        raise AgentUpdateError("invalid_update_offer")
    if payload.get("purpose") != "AGENT_UPDATE":
        raise AgentUpdateError("invalid_update_offer")
    try:
        delivery_id = str(UUID(payload["delivery_id"]))
    except (TypeError, ValueError, AttributeError) as exc:
        raise AgentUpdateError("invalid_update_offer") from exc
    size = payload.get("file_size")
    digest = payload.get("sha256")
    capability = payload.get("capability")
    target_version = payload.get("target_version")
    if type(size) is not int or not 0 < size <= MAX_WHEEL_BYTES:
        raise AgentUpdateError("invalid_update_size")
    if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
        raise AgentUpdateError("invalid_update_digest")
    if not isinstance(capability, str) or not _CAPABILITY.fullmatch(capability):
        raise AgentUpdateError("invalid_update_capability")
    if not isinstance(target_version, str) or not _VERSION.fullmatch(target_version):
        raise AgentUpdateError("invalid_target_version")
    try:
        target = Version(target_version)
    except InvalidVersion as exc:
        raise AgentUpdateError("invalid_target_version") from exc
    filename = _validated_wheel_filename(payload.get("filename"), target)

    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_suffix(destination.suffix + ".part")
    url = server_url.rstrip("/") + "/api/v1/agent/file-delivery/download"
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {capability}"})
    received = 0
    hashed = hashlib.sha256()
    try:
        with urllib.request.urlopen(request, timeout=120, context=ssl_context) as response, partial.open("wb") as output:
            while chunk := response.read(1024 * 1024):
                received += len(chunk)
                if received > size or received > MAX_WHEEL_BYTES:
                    raise AgentUpdateError("update_size_mismatch")
                output.write(chunk)
                hashed.update(chunk)
        if received != size or hashed.hexdigest() != digest:
            raise AgentUpdateError("update_integrity_check_failed")
        wheel_version = Version(_wheel_version(partial))
        if wheel_version != target:
            raise AgentUpdateError("update_version_mismatch")
        os.replace(partial, destination)
    except (OSError, urllib.error.URLError):
        partial.unlink(missing_ok=True)
        raise AgentUpdateError("update_download_failed")
    except AgentUpdateError:
        partial.unlink(missing_ok=True)
        raise


def _python_executable() -> Path:
    prefix = Path(sys.prefix)
    candidates = (
        prefix / "Scripts" / "python.exe",
        prefix / "python.exe",
        Path(getattr(sys, "_base_executable", "")),
    )
    for candidate in candidates:
        if candidate.name.casefold() in {"python.exe", "pythonw.exe"} and candidate.is_file():
            return candidate
    raise AgentUpdateError("python_interpreter_unavailable")


def schedule_agent_update(server_url: str, ssl_context: ssl.SSLContext,
                          payload: dict, state_dir: Path) -> dict:
    try:
        delivery_id = str(UUID(payload.get("delivery_id", ""))) if isinstance(payload, dict) else ""
    except (TypeError, ValueError, AttributeError) as exc:
        raise AgentUpdateError("invalid_update_offer") from exc
    target_version = payload.get("target_version") if isinstance(payload, dict) else None
    if not isinstance(target_version, str):
        raise AgentUpdateError("invalid_update_offer")
    try:
        target = Version(target_version)
    except InvalidVersion as exc:
        raise AgentUpdateError("invalid_target_version") from exc
    current = _current_version()
    request_path = state_dir / _REQUEST_NAME
    result_path = state_dir / _RESULT_NAME
    update_dir = state_dir / "updates"
    filename = _validated_wheel_filename(payload.get("filename"), target)
    wheel_path = update_dir / delivery_id / filename
    if current >= target:
        if request_path.is_file():
            try:
                previous = json.loads(request_path.read_text(encoding="utf-8"))
                if (previous.get("delivery_id") == delivery_id
                        and _request_age(request_path, previous) > _STALE_REQUEST_AGE):
                    request_path.unlink(missing_ok=True)
                    _remove_staged_wheel(update_dir, delivery_id)
            except (OSError, ValueError, AttributeError):
                if _request_age(request_path, {}) > _STALE_REQUEST_AGE:
                    request_path.unlink(missing_ok=True)
        return {
            "status": "DELIVERED", "result_code": None,
            "target_path": f"LabGuard Agent {current} already installed",
        }
    if os.name != "nt":
        raise AgentUpdateError("windows_service_required")
    from labguard_client.features.software.management import running_in_service_session
    if not running_in_service_session():
        raise AgentUpdateError("windows_service_required")

    if result_path.exists():
        try:
            previous_result = json.loads(result_path.read_text(encoding="utf-8"))
            if previous_result.get("delivery_id") == delivery_id:
                return {"status": "SCHEDULED", "result_code": None, "target_path": None}
        except (OSError, ValueError, AttributeError):
            pass
    if request_path.exists():
        try:
            previous = json.loads(request_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, AttributeError):
            if _request_age(request_path, {}) <= _STALE_REQUEST_AGE:
                raise AgentUpdateError("another_update_is_running")
            request_path.unlink(missing_ok=True)
        else:
            if previous.get("delivery_id") != delivery_id:
                raise AgentUpdateError("another_update_is_running")
            if _request_age(request_path, previous) <= _STALE_REQUEST_AGE:
                return {"status": "SCHEDULED", "result_code": None, "target_path": None}
            request_path.unlink(missing_ok=True)
            _remove_staged_wheel(update_dir, delivery_id)

    _download_wheel(server_url, ssl_context, payload, wheel_path)
    request = {
        "delivery_id": delivery_id,
        "target_version": str(target),
        "wheel_path": str(wheel_path.resolve()),
        "created_at": datetime.now(UTC).isoformat(),
    }
    _atomic_json(request_path, request)
    try:
        python = _python_executable()
        log_path = state_dir / "agent-update.log"
        flags = (getattr(subprocess, "CREATE_NO_WINDOW", 0)
                 | getattr(subprocess, "DETACHED_PROCESS", 0)
                 | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        with log_path.open("a", encoding="utf-8") as log_file:
            subprocess.Popen(
                [str(python), "-m", "labguard_client.features.updates.agent_update",
                 "--worker", "--state-dir", str(state_dir)],
                stdin=subprocess.DEVNULL, stdout=log_file, stderr=subprocess.STDOUT,
                close_fds=True, creationflags=flags,
            )
    except (OSError, AgentUpdateError) as exc:
        request_path.unlink(missing_ok=True)
        wheel_path.unlink(missing_ok=True)
        if isinstance(exc, AgentUpdateError):
            raise
        raise AgentUpdateError("update_worker_start_failed") from exc
    return {"status": "SCHEDULED", "result_code": None, "target_path": None}


def load_update_result(state_dir: Path) -> tuple[Path, dict] | None:
    path = state_dir / _RESULT_NAME
    if not path.is_file():
        return None
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
        delivery_id = str(UUID(result.get("delivery_id", "")))
    except (OSError, ValueError, AttributeError):
        return None
    if result.get("status") not in {"DELIVERED", "FAILED"}:
        return None
    if result.get("status") == "DELIVERED":
        if result.get("result_code") is not None or not isinstance(result.get("target_path"), str):
            return None
    elif result.get("target_path") is not None or not isinstance(result.get("result_code"), str):
        return None
    result["delivery_id"] = delivery_id
    return path, result


def _distribution_paths() -> tuple[Path, list[Path]]:
    spec = importlib.util.find_spec("labguard_client")
    if spec is None or not spec.submodule_search_locations:
        raise RuntimeError("Installed LabGuard client package could not be located")
    package = Path(next(iter(spec.submodule_search_locations))).resolve()
    site_packages = package.parent
    dist_info = sorted(site_packages.glob("labguard_client-*.dist-info"))
    if not package.is_dir() or not dist_info:
        raise RuntimeError("Installed LabGuard client package files could not be backed up")
    return package, dist_info


def _backup_distribution(state_dir: Path, delivery_id: str) -> tuple[Path, Path, list[Path]]:
    package, dist_info = _distribution_paths()
    backup = state_dir / "updates" / "rollback" / delivery_id
    backup.mkdir(parents=True, exist_ok=True)
    package_backup = backup / package.name
    shutil.copytree(package, package_backup, dirs_exist_ok=True)
    dist_backups: list[Path] = []
    for source in dist_info:
        target = backup / source.name
        shutil.copytree(source, target, dirs_exist_ok=True)
        dist_backups.append(target)
    return package, package_backup, dist_backups


def _restore_distribution(package: Path, package_backup: Path,
                          dist_backups: list[Path]) -> None:
    site_packages = package.parent
    if package.exists():
        shutil.rmtree(package)
    for path in site_packages.glob("labguard_client-*.dist-info"):
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
    shutil.copytree(package_backup, package)
    for backup in dist_backups:
        shutil.copytree(backup, site_packages / backup.name, dirs_exist_ok=True)


def _service_state(win32service, win32serviceutil) -> int:
    return win32serviceutil.QueryServiceStatus(_SERVICE_NAME)[1]


def _stop_service(win32service, win32serviceutil) -> None:
    state = _service_state(win32service, win32serviceutil)
    if state == win32service.SERVICE_STOPPED:
        return
    win32serviceutil.StopService(_SERVICE_NAME)
    for _ in range(60):
        if _service_state(win32service, win32serviceutil) == win32service.SERVICE_STOPPED:
            return
        time.sleep(0.5)
    raise RuntimeError("service_stop_timeout")


def _start_service(win32service, win32serviceutil) -> None:
    state = _service_state(win32service, win32serviceutil)
    if state == win32service.SERVICE_RUNNING:
        return
    win32serviceutil.StartService(_SERVICE_NAME)
    for _ in range(60):
        if _service_state(win32service, win32serviceutil) == win32service.SERVICE_RUNNING:
            return
        time.sleep(0.5)
    raise RuntimeError("service_start_timeout")


def _write_update_result(state_dir: Path, delivery_id: str, status: str,
                         result_code: str | None, target_path: str | None) -> None:
    _atomic_json(state_dir / _RESULT_NAME, {
        "delivery_id": delivery_id,
        "status": status,
        "result_code": result_code,
        "target_path": target_path,
    })


def _record_worker_failure(state_dir: Path, result_code: str) -> None:
    request_path = state_dir / _REQUEST_NAME
    try:
        request = json.loads(request_path.read_text(encoding="utf-8"))
        delivery_id = str(UUID(request.get("delivery_id", "")))
    except (OSError, ValueError, AttributeError):
        request_path.unlink(missing_ok=True)
        return
    try:
        _write_update_result(state_dir, delivery_id, "FAILED", result_code, None)
    finally:
        request_path.unlink(missing_ok=True)


def _run_worker(state_dir: Path) -> int:
    request_path = state_dir / _REQUEST_NAME
    request = json.loads(request_path.read_text(encoding="utf-8"))
    delivery_id = str(UUID(request["delivery_id"]))
    target_version = str(Version(request["target_version"]))
    wheel_path = Path(request["wheel_path"]).resolve()
    update_root = (state_dir / "updates").resolve()
    expected_wheel_dir = (update_root / delivery_id).resolve()
    try:
        _validated_wheel_filename(wheel_path.name, Version(target_version))
    except AgentUpdateError as exc:
        raise RuntimeError("staged_wheel_invalid") from exc
    if (wheel_path.parent != expected_wheel_dir or not wheel_path.is_file()
            or _wheel_version(wheel_path) != target_version):
        raise RuntimeError("staged_wheel_invalid")

    import win32service
    import win32serviceutil

    time.sleep(3)
    try:
        _stop_service(win32service, win32serviceutil)
    except Exception:
        logging.getLogger("labguard_client.updater").exception("Could not stop LabGuard Agent for OTA")
        _write_update_result(state_dir, delivery_id, "FAILED", "service_stop_failed", None)
        request_path.unlink(missing_ok=True)
        try:
            _start_service(win32service, win32serviceutil)
        except Exception:
            logging.getLogger("labguard_client.updater").exception("Could not recover LabGuard Agent after OTA stop failure")
        return 1
    package = package_backup = None
    dist_backups: list[Path] = []
    backup_ready = False
    result_code: str | None = None
    installed = False
    try:
        package, package_backup, dist_backups = _backup_distribution(state_dir, delivery_id)
        backup_ready = True
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        process = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--no-index", "--no-deps",
             "--disable-pip-version-check", "--force-reinstall", str(wheel_path)],
            capture_output=True, text=True, timeout=900, check=False,
            creationflags=flags,
        )
        if process.returncode != 0:
            diagnostic = (process.stderr or process.stdout or "").strip()
            logging.getLogger("labguard_client.updater").error(
                "OTA package installer exited code %s: %s", process.returncode,
                diagnostic[-4000:] if diagnostic else "no installer output")
            result_code = "package_install_failed"
        else:
            verify = subprocess.run(
                [sys.executable, "-c",
                 "from importlib.metadata import version; print(version('labguard-client'))"],
                capture_output=True, text=True, timeout=30, check=False,
                creationflags=flags,
            )
            if verify.returncode != 0 or verify.stdout.strip() != target_version:
                result_code = "installed_version_mismatch"
            else:
                installed = True
    except subprocess.TimeoutExpired:
        result_code = "package_install_timeout"
    except Exception:
        logging.getLogger("labguard_client.updater").exception("OTA package install failed")
        result_code = "update_worker_error"

    if not installed and backup_ready and package is not None and package_backup is not None:
        try:
            _restore_distribution(package, package_backup, dist_backups)
        except Exception:
            logging.getLogger("labguard_client.updater").exception("OTA rollback failed")
            result_code = "update_rollback_failed"

    restart_failed = False
    try:
        _start_service(win32service, win32serviceutil)
    except Exception:
        logging.getLogger("labguard_client.updater").exception("Could not restart LabGuard Agent after OTA")
        restart_failed = True
        if installed and backup_ready and package is not None and package_backup is not None:
            try:
                _stop_service(win32service, win32serviceutil)
                _restore_distribution(package, package_backup, dist_backups)
                installed = False
                _start_service(win32service, win32serviceutil)
                restart_failed = False
            except Exception:
                logging.getLogger("labguard_client.updater").exception("Could not restore service after OTA restart failure")
                try:
                    _start_service(win32service, win32serviceutil)
                except Exception:
                    logging.getLogger("labguard_client.updater").exception(
                        "Could not start LabGuard Agent after failed OTA rollback")
        result_code = "service_restart_failed"

    if installed and not restart_failed:
        _write_update_result(state_dir, delivery_id, "DELIVERED", None,
                             f"LabGuard Agent {target_version}")
        request_path.unlink(missing_ok=True)
        if package_backup is not None:
            shutil.rmtree(package_backup.parent, ignore_errors=True)
        _remove_staged_wheel(update_root, delivery_id)
        return 0

    _write_update_result(state_dir, delivery_id, "FAILED",
                         result_code or "update_worker_error", None)
    request_path.unlink(missing_ok=True)
    _remove_staged_wheel(update_root, delivery_id)
    if package_backup is not None and not installed:
        shutil.rmtree(package_backup.parent, ignore_errors=True)
    return 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--state-dir", required=True)
    args = parser.parse_args()
    if not args.worker:
        parser.error("This module is an internal service updater.")
    try:
        return _run_worker(Path(args.state_dir).resolve())
    except Exception:
        logging.getLogger("labguard_client.updater").exception("OTA update worker could not complete")
        state_dir = Path(args.state_dir).resolve()
        try:
            _record_worker_failure(state_dir, "update_worker_error")
        except Exception:
            logging.getLogger("labguard_client.updater").exception(
                "Could not persist OTA worker failure")
        try:
            import win32service
            import win32serviceutil

            _start_service(win32service, win32serviceutil)
        except Exception:
            logging.getLogger("labguard_client.updater").exception(
                "Could not recover LabGuard Agent after unexpected OTA worker failure")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
