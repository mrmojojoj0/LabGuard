from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
import concurrent.futures
import functools
import hashlib
import hmac
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import platform
import random
import re
import socket
import ssl
import subprocess
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from websockets.asyncio.client import ClientConnection, connect

from labguard_client.core.identity import DeviceIdentity
from labguard_client.core.instance import IdentityProcessLock
from labguard_client.features.telemetry.collector import active_windows_username, collect_network_interfaces, collect_system_telemetry
from labguard_client.features.software.inventory import (
    SoftwareInventory,
    batch_entries,
    collect_software_inventory,
    inventory_digest,
    registered_gui_uninstaller,
)
from labguard_client.features.software.management import (PackageManagerUnavailable, SoftwareJobOffer,
                                                 UnsupportedExecutionContext, execute_package_job,
                                                 running_in_service_session)
from labguard_client.features.software.gui_automation import (
    CLICK_ACTION_DELAY, INITIAL_LAUNCH_DELAY, INTERACTION_ACTION_DELAY,
    PROCESS_MONITOR_INTERVAL,
    SERVER_DATA_REQUEST_INTERVAL, USER_INTERACTION_TIMEOUT, ActivitySample,
    AutomationState, CapturedUI, GuiAutomationError, WaitingStateTracker,
    has_meaningful_activity, has_wait_keyword, interactive_controls,
    validate_interaction_response, validate_postcondition,
)
from labguard_client.features.software.gui_session import (
    GuiAutomationSession, active_console_user_profile, active_console_user_sid,
)
from labguard_client.features.remote_access.rdp import cleanup_expired_rdp_access, prepare_rdp_access
from labguard_client.features.remote_desktop.input import validate_remote_input
from labguard_client.features.processes.control import MAX_PROCESSES, list_processes, terminate_process
from labguard_client.features.peripherals.collector import collect_peripherals
from labguard_client.features.screenshots.capture import (
    MAX_STREAM_IMAGE_BYTES,
    capture_screenshot,
    encode_screen_stream_packet,
    start_screen_stream_capture,
)
from labguard_client.features.files.delivery import receive_file_delivery
from labguard_client.features.network.events import WfpEventReader
from labguard_client.features.storage.operations import (
    MAX_STORAGE_DOWNLOAD_BYTES,
    open_storage_file,
    StorageOperationError,
    list_quarantined,
    purge_quarantined,
    quarantine_path,
    read_storage_file_chunk,
    verify_storage_file_unchanged,
    prepare_storage_folder_zip,
    restore_quarantined,
    write_storage_folder_zip,
)
from labguard_client.features.storage.optimized import scan_storage_optimized
from labguard_client.features.storage.cache import (
    load_storage_scan_cache,
    save_storage_scan_cache,
)
from labguard_client.features.terminal import TerminalManager

GUI_UNINSTALL_VERIFICATION_TIMEOUT_SECONDS = 120
GUI_UNINSTALL_VERIFICATION_RETRY_SECONDS = 5
STORAGE_DOWNLOAD_CHUNK_BYTES = 512 * 1024
STORAGE_FOLDER_DOWNLOAD_CHUNK_BYTES = 512 * 1024
STORAGE_FOLDER_DOWNLOAD_TIMEOUT_SECONDS = 2 * 60 * 60
STORAGE_DOWNLOAD_TIMEOUT_SECONDS = 2 * 60 * 60


def _uninstaller_command_for_log(executable: str, arguments: tuple[str, ...]) -> str:
    secret_names = r"(?:password|passwd|token|secret|api[_-]?key|client[_-]?secret)"
    secret_key = re.compile(rf"^(?:--?|/)?{secret_names}$", re.IGNORECASE)
    assignment = re.compile(rf"^((?:--?|/)?{secret_names})([=:]).*$", re.IGNORECASE)
    command_parts = [str(executable)]
    redact_next = False
    for argument in arguments:
        value = str(argument)
        if redact_next:
            command_parts.append("[redacted]")
            redact_next = False
            continue
        assigned_secret = assignment.match(value)
        if assigned_secret:
            command_parts.append(f"{assigned_secret.group(1)}{assigned_secret.group(2)}[redacted]")
        else:
            command_parts.append(value)
            redact_next = bool(secret_key.fullmatch(value))
    command = subprocess.list2cmdline(command_parts)
    command = re.sub(r"(?i)(https?://)[^/@\s:]+:[^/@\s]+@", r"\1[redacted]@", command)
    command = "".join(char if char.isprintable() else " " for char in command)
    return command[:1000]


def _remap_pending_control_id(original_snapshot: dict, current_snapshot: dict,
                              control_id: str) -> str:
    original_controls = interactive_controls(original_snapshot.get("component_tree"))
    current_controls = interactive_controls(current_snapshot.get("component_tree"))
    original_matches = [item for item in original_controls if item["control_id"] == control_id]
    if len(original_matches) != 1:
        raise GuiAutomationError("interaction_sequence_interrupted")

    original_control = original_matches[0]
    control_type = original_control["control_type"]
    if control_type == "Edit":
        original_group = [item for item in original_controls
                          if item["control_type"] == control_type]
        current_group = [item for item in current_controls
                         if item["control_type"] == control_type]
    else:
        original_group = [
            item for item in original_controls
            if item["control_type"] == control_type and item["text"] == original_control["text"]
        ]
        current_group = [
            item for item in current_controls
            if item["control_type"] == control_type and item["text"] == original_control["text"]
        ]
    original_positions = [
        index for index, item in enumerate(original_group)
        if item["control_id"] == control_id
    ]
    if len(original_positions) != 1 or len(original_group) != len(current_group):
        raise GuiAutomationError("interaction_sequence_interrupted")

    current_control = current_group[original_positions[0]]
    if (control_type in {"Edit", "Button"}
            and current_control["current_state"] != "enabled"):
        raise GuiAutomationError("interaction_sequence_interrupted")
    return current_control["control_id"]


def _gui_uninstall_inventory_contains_target(identity: dict, entries: list[dict]) -> bool:
    expected = identity.get("display_name")
    if not isinstance(expected, str) or not expected.strip():
        return False
    return any(
        str(item.get("name", "")).casefold() == expected.casefold()
        and (item.get("publisher") or "").casefold()
        == (identity.get("publisher") or "").casefold()
        and (item.get("version") or "").casefold()
        == (identity.get("version") or "").casefold()
        and (item.get("architecture") or "").casefold()
        == (identity.get("architecture") or "").casefold()
        and item.get("installation_scope") == identity.get("installation_scope")
        for item in entries
    )


async def _wait_for_gui_uninstall_inventory(identity: dict,
                                             timeout_seconds: float,
                                             on_scan: Callable[
                                                 [int, SoftwareInventory, bool], None
                                             ] | None = None) -> SoftwareInventory:
    loop = asyncio.get_running_loop()
    timeout = min(
        GUI_UNINSTALL_VERIFICATION_TIMEOUT_SECONDS,
        max(0, timeout_seconds),
    )
    verification_deadline = loop.time() + timeout
    attempt = 0
    while True:
        inventory = await asyncio.to_thread(collect_software_inventory)
        target_present = _gui_uninstall_inventory_contains_target(identity, inventory.entries)
        attempt += 1
        if on_scan is not None:
            on_scan(attempt, inventory, target_present)
        remaining = verification_deadline - loop.time()
        if (inventory.complete and not target_present) or remaining <= 0:
            return inventory
        logging.getLogger("labguard_client").info(
            "GUI uninstall verification is not conclusive; retrying attempt=%d complete=%s target_present=%s",
            attempt, inventory.complete, target_present,
        )
        await asyncio.sleep(min(GUI_UNINSTALL_VERIFICATION_RETRY_SECONDS, remaining))


def _remap_pending_actions(original_snapshot: dict, current_snapshot: dict,
                           pending_actions: list[dict],
                           original_control_ids: dict[int, str]) -> None:
    if (current_snapshot.get("title") != original_snapshot.get("title")
            or current_snapshot.get("process_id") != original_snapshot.get("process_id")):
        raise GuiAutomationError("interaction_sequence_interrupted")

    for action in pending_actions:
        action["control_id"] = _remap_pending_control_id(
            original_snapshot, current_snapshot,
            original_control_ids[action["sequence"]],
        )

    current_controls = interactive_controls(current_snapshot.get("component_tree"))
    live_positions = {
        item["control_id"]: position
        for position, item in enumerate(current_controls)
    }
    pending_positions = [live_positions.get(item["control_id"], -1) for item in pending_actions]
    if (-1 in pending_positions or pending_positions != sorted(pending_positions)):
        raise GuiAutomationError("interaction_sequence_interrupted")


def _edit_field_entries(snapshot: dict) -> list[tuple[dict, tuple[str, int] | None]]:
    entries: list[tuple[dict, tuple[str, int] | None]] = []
    label_counts: dict[str, int] = {}

    def visit(component: dict) -> None:
        children = component.get("children", [])
        if not isinstance(children, list):
            return
        for index, child in enumerate(children):
            if not isinstance(child, dict):
                continue
            if str(child.get("type") or "").casefold() == "edit":
                label = str(child.get("field_label") or "").strip()
                if not label:
                    for sibling in reversed(children[:index]):
                        if not isinstance(sibling, dict) or sibling.get("visible") is False:
                            continue
                        sibling_type = str(sibling.get("type") or "").casefold()
                        if sibling_type == "text":
                            label = str(
                                sibling.get("text") or sibling.get("name") or ""
                            ).strip()
                            if label:
                                break
                        if sibling_type in {"edit", "button", "checkbox", "radiobutton"}:
                            break
                key = None
                if label:
                    normalized = " ".join(label.split()).casefold().rstrip(":")
                    occurrence = label_counts.get(normalized, 0)
                    label_counts[normalized] = occurrence + 1
                    key = (normalized, occurrence)
                entries.append((child, key))
            visit(child)

    tree = snapshot.get("component_tree")
    if isinstance(tree, dict):
        visit(tree)
    return entries


def _is_password_edit(snapshot: dict, control_id: str) -> bool:
    for component, key in _edit_field_entries(snapshot):
        if component.get("control_id") == control_id:
            return bool(key and re.search(
                r"\b(?:password|passphrase)\b", key[0], re.I))
    return False


def _remember_edit_value(known_values: dict[tuple[str, int], str],
                         snapshot: dict, control_id: str, value: str) -> None:
    for component, key in _edit_field_entries(snapshot):
        if component.get("control_id") == control_id:
            if key is not None:
                known_values[key] = value
            return


def _restore_known_edit_values(known_values: dict[tuple[str, int], str],
                               snapshot: dict) -> None:
    for component, key in _edit_field_entries(snapshot):
        if (key is not None and key in known_values and not component.get("value")
                and not component.get("text")):
            component["value"] = known_values[key]


class AgentClient:
    def __init__(self, server_url: str, identity: DeviceIdentity, *, agent_version: str = "0.1.0",
                 heartbeat_interval: float = 10.0, telemetry_interval_seconds: float = 10.0,
                 software_inventory_interval_seconds: float = 6 * 60 * 60,
                 timeout: float = 15.0, allow_insecure_dev: bool = False):
        parsed_server_url = urlsplit(server_url)
        if (parsed_server_url.scheme not in {"http", "https"} or not parsed_server_url.hostname
                or parsed_server_url.username or parsed_server_url.password
                or parsed_server_url.query or parsed_server_url.fragment):
            raise ValueError("Server URL must be a valid HTTP or HTTPS URL without credentials, query, or fragment")
        self.server_url = server_url.rstrip("/")
        self.identity = identity
        self.agent_version = agent_version
        self.heartbeat_interval = heartbeat_interval
        if not 10 <= telemetry_interval_seconds <= 3600:
            raise ValueError("Telemetry interval must be between 10 and 3600 seconds")
        self.telemetry_interval_seconds = telemetry_interval_seconds
        if not 300 <= software_inventory_interval_seconds <= 604800:
            raise ValueError("Software inventory interval must be between 300 and 604800 seconds")
        self.software_inventory_interval_seconds = software_inventory_interval_seconds
        self.timeout = timeout
        self.boot_id = str(uuid4())
        self.ssl_context = ssl.create_default_context()
        identity_state = getattr(identity, "state_file", None)
        self.wfp_reader = WfpEventReader(identity_state.parent / "wfp-event-cursor.json") if identity_state else None

    def _log_received_software_install_action(self, *, job_id: str, session_id: str,
                                              capture_id: str, request_id: str | None,
                                              source: str, fingerprint: str,
                                              action: dict) -> None:
        identity_state = getattr(self.identity, "state_file", None)
        if identity_state is None:
            logging.getLogger("labguard_client").warning(
                "Software install action log unavailable (persistent state path missing)")
            return

        log_path = Path(identity_state).parent / "labguard-software-install-actions.log"
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            logger_key = hashlib.sha256(str(log_path.resolve()).encode("utf-8")).hexdigest()
            action_logger = logging.getLogger(
                f"labguard_client.software_install_actions.{logger_key}")
            action_logger.setLevel(logging.INFO)
            action_logger.propagate = False
            resolved_path = str(log_path.resolve())
            if not any(getattr(handler, "baseFilename", None) == resolved_path
                       for handler in action_logger.handlers):
                handler = RotatingFileHandler(
                    log_path, maxBytes=2_000_000, backupCount=4,
                    encoding="utf-8", delay=True)
                handler.setFormatter(logging.Formatter("%(message)s"))
                action_logger.addHandler(handler)
        except OSError as exc:
            logging.getLogger("labguard_client").warning(
                "Software install action log unavailable (%s)", type(exc).__name__)
            return

        record = {
            "received_at": datetime.now(UTC).isoformat(),
            "operation": "INSTALL",
            "job_id": job_id,
            "session_id": session_id,
            "capture_id": capture_id,
            "request_id": request_id,
            "source": source,
            "fingerprint": fingerprint,
            "server_action": action,
        }
        action_logger.info("%s", json.dumps(
            record, ensure_ascii=False, separators=(",", ":"), sort_keys=True))

    def _log_software_uninstall_diagnostic(self, job_id: str, event: str,
                                           details: dict[str, Any]) -> None:
        identity_state = getattr(self.identity, "state_file", None)
        if identity_state is None:
            logging.getLogger("labguard_client").warning(
                "Software uninstall diagnostic log unavailable (persistent state path missing)")
            return

        log_path = Path(identity_state).parent / "labguard-software-uninstall.log"
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            logger_key = hashlib.sha256(str(log_path.resolve()).encode("utf-8")).hexdigest()
            diagnostic_logger = logging.getLogger(
                f"labguard_client.software_uninstall.{logger_key}")
            diagnostic_logger.setLevel(logging.INFO)
            diagnostic_logger.propagate = False
            resolved_path = str(log_path.resolve())
            handler_added = not any(
                getattr(handler, "baseFilename", None) == resolved_path
                for handler in diagnostic_logger.handlers
            )
            if handler_added:
                handler = RotatingFileHandler(
                    log_path, maxBytes=2_000_000, backupCount=4,
                    encoding="utf-8", delay=True)
                handler.setFormatter(logging.Formatter("%(message)s"))
                diagnostic_logger.addHandler(handler)
        except OSError as exc:
            logging.getLogger("labguard_client").warning(
                "Software uninstall diagnostic log unavailable (%s)", type(exc).__name__)
            return

        if handler_added:
            logging.getLogger("labguard_client").info(
                "Software uninstall diagnostics file=%s", log_path)
        record = {
            "schema_version": 1,
            "recorded_at": datetime.now(UTC).isoformat(),
            "job_id": job_id,
            "event": event,
            "details": details,
        }
        diagnostic_logger.info("%s", json.dumps(
            record, ensure_ascii=True, separators=(",", ":"), sort_keys=True))

    def _post(self, path: str, data: dict) -> dict:
        url = self.server_url + path
        request = urllib.request.Request(url, data=json.dumps(data).encode(), headers={"Content-Type": "application/json"}, method="POST")
        context = self.ssl_context if url.startswith("https://") else None
        try:
            with urllib.request.urlopen(request, timeout=self.timeout, context=context) as response:
                return json.loads(response.read(64 * 1024))
        except urllib.error.HTTPError as exc:
            body = exc.read(4096).decode("utf-8", "replace")
            raise RuntimeError(f"Server rejected request ({exc.code}): {body}") from exc

    def enroll(self, enrollment_code: str, *, hostname: str | None = None) -> dict:
        return self._post("/api/v1/enrollment/request", {"enrollment_code": enrollment_code,
            "device_id": self.identity.device_id, "public_key": self.identity.public_key_pem(),
            "hostname": hostname or socket.gethostname(), "agent_version": self.agent_version})

    def _ticket(self) -> str:
        challenge = self._post("/api/v1/agent/challenge", {"device_id": self.identity.device_id})
        nonce_hash = hashlib.sha256(challenge["nonce"].encode("ascii")).hexdigest()
        message = f"labguard.device.auth.v1\n{self.identity.device_id}\n{challenge['challenge_id']}\n{nonce_hash}".encode("ascii")
        signature = self.identity.sign(message)
        encoded = base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")
        result = self._post("/api/v1/agent/ticket", {"device_id": self.identity.device_id,
            "challenge_id": challenge["challenge_id"], "signature": encoded})
        return result["ticket"]

    def _envelope(self, event_type: str, payload: dict) -> dict:
        return {"protocol": "labguard.agent", "schema_version": 1, "event_id": str(uuid4()),
                "device_id": self.identity.device_id, "sequence": self.identity.next_sequence(),
                "sent_at": datetime.now(UTC).isoformat(), "type": event_type, "payload": payload}

    async def connect_once(self) -> ClientConnection:
        ticket = await asyncio.to_thread(self._ticket)
        scheme = "wss" if self.server_url.startswith("https://") else "ws"
        parsed = urllib.parse.urlsplit(self.server_url)
        endpoint = scheme + "://" + parsed.netloc + "/api/v1/agent/session"
        ws = await connect(endpoint, additional_headers={"Authorization": f"Bearer {ticket}"},
                           open_timeout=self.timeout, close_timeout=3, max_size=64 * 1024,
                           ping_interval=20, ping_timeout=20, ssl=self.ssl_context if scheme == "wss" else None)
        await ws.send(json.dumps(self._envelope("client.hello", {"agent_version": self.agent_version,
                            "boot_id": self.boot_id, "protocol_versions": [1]}), separators=(",", ":")))
        welcome = json.loads(await asyncio.wait_for(ws.recv(), timeout=self.timeout))
        if welcome.get("type") != "server.welcome" or welcome.get("device_id") != self.identity.device_id:
            await ws.close()
            raise RuntimeError("Server did not return a valid welcome")
        self.heartbeat_interval = float(welcome["payload"]["heartbeat_interval_seconds"])
        # Consume hello acknowledgement before returning the established session.
        ack = json.loads(await asyncio.wait_for(ws.recv(), timeout=self.timeout))
        if ack.get("type") != "server.ack" or not ack.get("payload", {}).get("accepted"):
            await ws.close()
            raise RuntimeError("Server did not acknowledge hello")
        return ws

    async def heartbeat(self, ws: ClientConnection) -> dict:
        await ws.send(json.dumps(self._envelope("client.heartbeat", {"health": "ok"}), separators=(",", ":")))
        ack = json.loads(await asyncio.wait_for(ws.recv(), timeout=self.timeout))
        if ack.get("type") != "server.ack" or not ack.get("payload", {}).get("accepted"):
            raise RuntimeError("Heartbeat was not acknowledged")
        return ack

    async def _read_session_acks(self, ws: ClientConnection, pending: dict[str, asyncio.Future],
                                 inventory_requests: asyncio.Queue, job_offers: asyncio.Queue | None = None,
                                 rdp_requests: asyncio.Queue | None = None,
                                 process_requests: asyncio.Queue | None = None,
                                 screenshot_requests: asyncio.Queue | None = None,
                                 exam_browser_scans: asyncio.Queue | None = None,
                                 network_interface_requests: asyncio.Queue | None = None,
                                 shutdown_requests: asyncio.Queue | None = None,
                                 restart_requests: asyncio.Queue | None = None,
                                 file_deliveries: asyncio.Queue | None = None,
                                 gui_actions: asyncio.Queue | None = None,
                                 software_job_cancellations: asyncio.Queue | None = None,
                                 storage_requests: asyncio.Queue | None = None,
                                 terminal_requests: asyncio.Queue | None = None,
                                 screen_stream_requests: asyncio.Queue | None = None,
                                 remote_desktop_requests: asyncio.Queue | None = None,
                                 lock_requests: asyncio.Queue | None = None,
                                 unlock_requests: asyncio.Queue | None = None):
        while True:
            message = json.loads(await ws.recv())
            if message.get("type") == "server.software_job.offer":
                if (message.get("protocol") != "labguard.agent"
                        or message.get("schema_version") != 1
                        or message.get("device_id") != self.identity.device_id
                        or job_offers is None):
                    logging.getLogger("labguard_client").warning("Rejected software job offer envelope")
                    continue
                try:
                    job_offers.put_nowait(message.get("payload"))
                except asyncio.QueueFull:
                    logging.getLogger("labguard_client").warning("Software job offer queue is full")
                continue
            if message.get("type") == "server.software_job.cancel":
                if (message.get("protocol") != "labguard.agent"
                        or message.get("schema_version") != 1
                        or message.get("device_id") != self.identity.device_id
                        or software_job_cancellations is None):
                    logging.getLogger("labguard_client").warning(
                        "Rejected software job cancellation envelope")
                    continue
                payload = message.get("payload")
                if not isinstance(payload, dict) or not isinstance(payload.get("job_id"), str):
                    logging.getLogger("labguard_client").warning(
                        "Rejected malformed software job cancellation")
                    continue
                try:
                    software_job_cancellations.put_nowait(payload)
                except asyncio.QueueFull:
                    logging.getLogger("labguard_client").warning(
                        "Software job cancellation queue is full")
                continue
            if message.get("type") == "server.software_inventory.refresh":
                payload = message.get("payload", {})
                request_id = payload.get("request_id") if isinstance(payload, dict) else None
                inventory_requests.put_nowait(request_id if isinstance(request_id, str) else None)
                continue
            if message.get("type") == "server.rdp.access.request":
                if (message.get("protocol") != "labguard.agent"
                        or message.get("schema_version") != 1
                        or message.get("device_id") != self.identity.device_id
                        or rdp_requests is None):
                    logging.getLogger("labguard_client").warning("Rejected RDP request envelope")
                    continue
                try:
                    rdp_requests.put_nowait(message.get("payload"))
                except asyncio.QueueFull:
                    logging.getLogger("labguard_client").warning("RDP request queue is full")
                continue
            if message.get("type") == "server.process.request":
                if (message.get("protocol") != "labguard.agent"
                        or message.get("schema_version") != 1
                        or message.get("device_id") != self.identity.device_id
                        or process_requests is None):
                    logging.getLogger("labguard_client").warning("Rejected process request envelope")
                    continue
                try:
                    process_requests.put_nowait(message.get("payload"))
                except asyncio.QueueFull:
                    logging.getLogger("labguard_client").warning("Process request queue is full")
                continue
            if message.get("type") == "server.network.interfaces.request":
                if (message.get("protocol") != "labguard.agent"
                        or message.get("schema_version") != 1
                        or message.get("device_id") != self.identity.device_id
                        or network_interface_requests is None):
                    logging.getLogger("labguard_client").warning("Rejected live network interface request envelope")
                    continue
                try:
                    network_interface_requests.put_nowait(message.get("payload"))
                except asyncio.QueueFull:
                    logging.getLogger("labguard_client").warning("Live network interface request queue is full")
                continue
            if message.get("type") == "server.storage.request":
                if (message.get("protocol") != "labguard.agent"
                        or message.get("schema_version") != 1
                        or message.get("device_id") != self.identity.device_id
                        or storage_requests is None):
                    logging.getLogger("labguard_client").warning("Rejected storage request envelope")
                    continue
                try:
                    storage_requests.put_nowait(message.get("payload"))
                except asyncio.QueueFull:
                    logging.getLogger("labguard_client").warning("Storage request queue is full")
                continue
            if message.get("type") == "server.terminal.command":
                payload = message.get("payload")
                if (message.get("protocol") != "labguard.agent"
                        or message.get("schema_version") != 1
                        or message.get("device_id") != self.identity.device_id
                        or terminal_requests is None
                        or not isinstance(payload, dict)):
                    logging.getLogger("labguard_client").warning("Rejected terminal command envelope")
                    continue
                try:
                    terminal_requests.put_nowait(payload)
                except asyncio.QueueFull:
                    logging.getLogger("labguard_client").warning("Terminal command queue is full")
                continue
            if message.get("type") == "server.device.shutdown.request":
                if (message.get("protocol") != "labguard.agent"
                        or message.get("schema_version") != 1
                        or message.get("device_id") != self.identity.device_id
                        or shutdown_requests is None):
                    logging.getLogger("labguard_client").warning("Rejected device shutdown request envelope")
                    continue
                try:
                    shutdown_requests.put_nowait(message.get("payload"))
                except asyncio.QueueFull:
                    logging.getLogger("labguard_client").warning("Device shutdown request queue is full")
                continue
            if message.get("type") == "server.device.restart.request":
                if (message.get("protocol") != "labguard.agent"
                        or message.get("schema_version") != 1
                        or message.get("device_id") != self.identity.device_id
                        or restart_requests is None):
                    logging.getLogger("labguard_client").warning("Rejected device restart request envelope")
                    continue
                try:
                    restart_requests.put_nowait(message.get("payload"))
                except asyncio.QueueFull:
                    logging.getLogger("labguard_client").warning("Device restart request queue is full")
                continue
            if message.get("type") == "server.device.lock.request":
                if (message.get("protocol") != "labguard.agent"
                        or message.get("schema_version") != 1
                        or message.get("device_id") != self.identity.device_id
                        or lock_requests is None):
                    logging.getLogger("labguard_client").warning("Rejected device lock request envelope")
                    continue
                try:
                    lock_requests.put_nowait(message.get("payload"))
                except asyncio.QueueFull:
                    logging.getLogger("labguard_client").warning("Device lock request queue is full")
                continue
            if message.get("type") == "server.device.unlock.request":
                if (message.get("protocol") != "labguard.agent"
                        or message.get("schema_version") != 1
                        or message.get("device_id") != self.identity.device_id
                        or unlock_requests is None):
                    logging.getLogger("labguard_client").warning("Rejected device unlock request envelope")
                    continue
                try:
                    unlock_requests.put_nowait(message.get("payload"))
                except asyncio.QueueFull:
                    logging.getLogger("labguard_client").warning("Device unlock request queue is full")
                continue
            if message.get("type") == "server.file.delivery.offer":
                if (message.get("protocol") != "labguard.agent"
                        or message.get("schema_version") != 1
                        or message.get("device_id") != self.identity.device_id
                        or file_deliveries is None):
                    logging.getLogger("labguard_client").warning("Rejected file delivery offer envelope")
                    continue
                try:
                    file_deliveries.put_nowait(message.get("payload"))
                except asyncio.QueueFull:
                    logging.getLogger("labguard_client").warning("File delivery queue is full")
                continue
            if message.get("type") == "server.gui.action":
                if (message.get("protocol") != "labguard.agent"
                        or message.get("schema_version") != 1
                        or message.get("device_id") != self.identity.device_id
                        or gui_actions is None
                        or not isinstance(message.get("payload"), dict)):
                    logging.getLogger("labguard_client").warning("Rejected GUI interaction action envelope")
                    continue
                try:
                    gui_actions.put_nowait(message["payload"])
                except asyncio.QueueFull:
                    logging.getLogger("labguard_client").warning("GUI interaction action queue is full")
                continue
            if message.get("type") == "server.screenshot.request":
                if (message.get("protocol") != "labguard.agent"
                        or message.get("schema_version") != 1
                        or message.get("device_id") != self.identity.device_id
                        or screenshot_requests is None):
                    logging.getLogger("labguard_client").warning("Rejected screenshot request envelope")
                    continue
                try:
                    screenshot_requests.put_nowait(message.get("payload"))
                except asyncio.QueueFull:
                    logging.getLogger("labguard_client").warning("Screenshot request queue is full")
                continue
            if message.get("type") == "server.screen_stream.command":
                payload = message.get("payload")
                if (message.get("protocol") != "labguard.agent"
                        or message.get("schema_version") != 1
                        or message.get("device_id") != self.identity.device_id
                        or screen_stream_requests is None
                        or not isinstance(payload, dict)):
                    logging.getLogger("labguard_client").warning("Rejected screen stream command envelope")
                    continue
                operation = payload.get("operation")
                valid = False
                start_fields = {
                    "operation", "stream_id", "target_fps", "width", "height", "quality",
                }
                if (operation == "start" and frozenset(payload) in {
                            frozenset(start_fields),
                            frozenset(start_fields | {"transport"}),
                            frozenset(start_fields | {"max_frame_bytes"}),
                            frozenset(start_fields | {"transport", "max_frame_bytes"}),
                        }):
                    try:
                        UUID(payload["stream_id"])
                        transport = payload.get("transport", "webrtc")
                        max_frame_bytes = payload.get(
                            "max_frame_bytes",
                            MAX_STREAM_IMAGE_BYTES,
                        )
                        valid = (
                            payload["target_fps"] == 24
                            and (payload["width"], payload["height"]) in {
                                (1280, 720), (1920, 1080),
                            }
                            and type(payload["quality"]) is int
                            and 20 <= payload["quality"] <= 80
                            and transport in {"mjpeg", "webrtc"}
                            and type(max_frame_bytes) is int
                            and max_frame_bytes in {
                                512 * 1024,
                                MAX_STREAM_IMAGE_BYTES,
                            }
                        )
                    except (TypeError, ValueError):
                        valid = False
                elif operation == "stop" and set(payload) == {"operation", "stream_id"}:
                    try:
                        UUID(payload["stream_id"])
                        valid = True
                    except (TypeError, ValueError):
                        valid = False
                if not valid:
                    logging.getLogger("labguard_client").warning("Rejected malformed screen stream command")
                    continue
                try:
                    screen_stream_requests.put_nowait(payload)
                except asyncio.QueueFull:
                    if operation == "stop":
                        try:
                            screen_stream_requests.get_nowait()
                            screen_stream_requests.put_nowait(payload)
                        except asyncio.QueueEmpty:
                            pass
                    else:
                        logging.getLogger("labguard_client").warning("Screen stream command queue is full")
                continue
            if message.get("type") == "server.remote_desktop.command":
                payload = message.get("payload")
                if (message.get("protocol") != "labguard.agent"
                        or message.get("schema_version") != 1
                        or message.get("device_id") != self.identity.device_id
                        or remote_desktop_requests is None
                        or not isinstance(payload, dict)):
                    logging.getLogger("labguard_client").warning(
                        "Rejected remote desktop command envelope")
                    continue
                operation = payload.get("operation")
                valid = False
                start_fields = {
                    "operation", "session_id", "target_fps", "width", "height", "quality",
                }
                if (operation == "start"
                        and set(payload) in (
                            start_fields,
                            start_fields | {"video_transport"},
                            start_fields | {"ice_servers"},
                            start_fields | {"video_transport", "ice_servers"},
                        )):
                    try:
                        from labguard_client.features.remote_desktop.ice import (
                            normalize_ice_server_payload,
                        )

                        UUID(payload["session_id"])
                        normalize_ice_server_payload(payload.get("ice_servers"))
                        valid = (
                            payload["target_fps"] == 24
                            and (payload["width"], payload["height"]) in {
                                (1280, 720), (1920, 1080),
                            }
                            and type(payload["quality"]) is int
                            and 20 <= payload["quality"] <= 80
                            and payload.get("video_transport", "webrtc") in {"webrtc", "mjpeg"}
                        )
                    except (TypeError, ValueError):
                        valid = False
                elif operation == "stop" and set(payload) == {
                    "operation", "session_id",
                }:
                    try:
                        UUID(payload["session_id"])
                        valid = True
                    except (TypeError, ValueError):
                        valid = False
                elif operation == "input" and set(payload) == {
                    "operation", "session_id", "events",
                }:
                    try:
                        UUID(payload["session_id"])
                        events = payload["events"]
                        if not isinstance(events, list) or not 1 <= len(events) <= 32:
                            raise ValueError("remote_input_invalid")
                        if len(json.dumps(events, separators=(",", ":")).encode("utf-8")) > 48 * 1024:
                            raise ValueError("remote_input_invalid")
                        for event in events:
                            validated = validate_remote_input(event)
                            if validated["kind"] == "clipboard.enabled":
                                raise ValueError("remote_input_invalid")
                        valid = True
                    except (TypeError, ValueError):
                        valid = False
                elif operation == "clipboard" and set(payload) == {
                    "operation", "session_id", "enabled",
                }:
                    try:
                        UUID(payload["session_id"])
                        valid = type(payload["enabled"]) is bool
                    except (TypeError, ValueError):
                        valid = False
                if not valid:
                    logging.getLogger("labguard_client").warning(
                        "Rejected malformed remote desktop command")
                    continue
                try:
                    remote_desktop_requests.put_nowait(payload)
                except asyncio.QueueFull:
                    if operation == "stop":
                        try:
                            remote_desktop_requests.get_nowait()
                            remote_desktop_requests.put_nowait(payload)
                        except asyncio.QueueEmpty:
                            pass
                    else:
                        logging.getLogger("labguard_client").warning(
                            "Remote desktop command queue is full")
                continue
            if message.get("type") == "server.exam.browser_scan":
                if (message.get("protocol") != "labguard.agent"
                        or message.get("schema_version") != 1
                        or message.get("device_id") != self.identity.device_id
                        or exam_browser_scans is None):
                    logging.getLogger("labguard_client").warning("Rejected exam browser scan envelope")
                    continue
                try:
                    exam_browser_scans.put_nowait(message.get("payload"))
                except asyncio.QueueFull:
                    logging.getLogger("labguard_client").warning("Exam browser scan queue is full")
                continue
            if message.get("type") != "server.ack":
                continue
            event_id = message.get("payload", {}).get("event_id")
            future = pending.pop(event_id, None) if isinstance(event_id, str) else None
            if future is not None and not future.done():
                future.set_result(message.get("payload", {}))

    async def _send_session_event(self, ws: ClientConnection, event_type: str, payload: dict,
                                  pending: dict[str, asyncio.Future], send_lock: asyncio.Lock,
                                  *, timeout: float | None = None):
        event_id = None
        future = None
        try:
            async with send_lock:
                envelope = self._envelope(event_type, payload)
                encoded = json.dumps(envelope, separators=(",", ":"))
                encoded_size = len(encoded.encode("utf-8"))
                max_frame_size = (
                    760 * 1024
                    if event_type in {
                        "client.storage.download.chunk",
                        "client.storage.folder_download.chunk",
                    }
                    else 128 * 1024
                    if event_type in {
                        "client.screen_stream.offer",
                        "client.remote_desktop.offer",
                    }
                    else 60 * 1024
                )
                if encoded_size > max_frame_size and event_type == "client.telemetry":
                    connections = payload.get("network_connections")
                    if isinstance(connections, list):
                        low, high = 0, len(connections)
                        best_count = -1
                        best_encoded = None
                        while low <= high:
                            count = (low + high) // 2
                            candidate_payload = {**payload, "network_connections": connections[:count]}
                            envelope["payload"] = candidate_payload
                            candidate = json.dumps(envelope, separators=(",", ":"))
                            if len(candidate.encode("utf-8")) <= max_frame_size:
                                best_count = count
                                best_encoded = candidate
                                low = count + 1
                            else:
                                high = count - 1
                        if best_encoded is None:
                            envelope["payload"] = {
                                key: value for key, value in payload.items()
                                if key != "network_connections"
                            }
                            encoded = json.dumps(envelope, separators=(",", ":"))
                            encoded_size = len(encoded.encode("utf-8"))
                        else:
                            encoded = best_encoded
                            if best_count < len(connections):
                                logging.getLogger("labguard_client").warning(
                                    "Telemetry frame limit truncated network connection details (%d of %d sent)",
                                    best_count, len(connections),
                                )
                            encoded_size = len(encoded.encode("utf-8"))
                if encoded_size > max_frame_size:
                    raise ValueError(
                        f"Telemetry/event frame is {encoded_size} bytes; the safe limit is {max_frame_size} bytes"
                    )
                event_id = envelope["event_id"]
                future = asyncio.get_running_loop().create_future()
                pending[event_id] = future
                await ws.send(encoded)
            return await asyncio.wait_for(future, timeout=timeout or self.timeout)
        finally:
            if event_id is not None:
                pending.pop(event_id, None)
            if future is not None and not future.done():
                future.cancel()

    async def _run_connected_session(self, ws: ClientConnection, stop: asyncio.Event):
        logger = logging.getLogger("labguard_client")
        pending: dict[str, asyncio.Future] = {}
        send_lock = asyncio.Lock()
        inventory_requests: asyncio.Queue[str | None] = asyncio.Queue()
        job_offers: asyncio.Queue[dict] = asyncio.Queue(maxsize=8)
        rdp_requests: asyncio.Queue[dict] = asyncio.Queue(maxsize=4)
        process_requests: asyncio.Queue[dict] = asyncio.Queue(maxsize=4)
        network_interface_requests: asyncio.Queue[dict] = asyncio.Queue(maxsize=2)
        storage_requests: asyncio.Queue[dict] = asyncio.Queue(maxsize=2)
        terminal_requests: asyncio.Queue[dict] = asyncio.Queue(maxsize=64)
        shutdown_requests: asyncio.Queue[dict] = asyncio.Queue(maxsize=1)
        restart_requests: asyncio.Queue[dict] = asyncio.Queue(maxsize=1)
        lock_requests: asyncio.Queue[dict] = asyncio.Queue(maxsize=1)
        unlock_requests: asyncio.Queue[dict] = asyncio.Queue(maxsize=1)
        file_deliveries: asyncio.Queue[dict] = asyncio.Queue(maxsize=4)
        gui_actions: asyncio.Queue[dict] = asyncio.Queue(maxsize=16)
        software_job_cancellations: asyncio.Queue[dict] = asyncio.Queue(maxsize=32)
        active_job_cancellations: dict[str, asyncio.Event] = {}
        pending_job_cancellations: set[str] = set()
        screenshot_requests: asyncio.Queue[dict] = asyncio.Queue(maxsize=8)
        screen_stream_requests: asyncio.Queue[dict] = asyncio.Queue(maxsize=4)
        remote_desktop_requests: asyncio.Queue[dict] = asyncio.Queue(maxsize=4)
        exam_browser_scans: asyncio.Queue[dict] = asyncio.Queue(maxsize=1)

        async def send_terminal_event(payload: dict) -> dict:
            return await self._send_session_event(
                ws, "client.terminal.event", payload, pending, send_lock)

        terminal_manager = TerminalManager(send_terminal_event)

        async def heartbeat_loop():
            while not await self._wait_or_stop(stop, self.heartbeat_interval):
                ack = await self._send_session_event(ws, "client.heartbeat", {"health": "ok"}, pending, send_lock)
                if not ack.get("accepted"):
                    raise RuntimeError("Heartbeat was not acknowledged")

        async def telemetry_loop():
            while not stop.is_set():
                try:
                    snapshot = await asyncio.to_thread(collect_system_telemetry)
                    ack = await self._send_session_event(ws, "client.telemetry", snapshot, pending, send_lock)
                    if not ack.get("accepted"):
                        logger.warning("Telemetry was rejected by server (%s)", ack.get("reason", "unknown"))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    # A collection or telemetry acknowledgement failure is isolated from heartbeats.
                    logger.warning("Telemetry collection/transmission failed (%s: %s)", type(exc).__name__, str(exc)[:160])
                if await self._wait_or_stop(stop, self.telemetry_interval_seconds):
                    break

        async def wfp_event_loop():
            if self.wfp_reader is None:
                logger.warning("WFP event collection unavailable (persistent device state path missing)")
                await stop.wait()
                return
            while not stop.is_set():
                try:
                    await asyncio.to_thread(self.wfp_reader.poll)
                    batch = self.wfp_reader.next_batch()
                    if batch is not None:
                        ack = await self._send_session_event(ws, "client.network.wfp", batch, pending, send_lock)
                        if ack.get("accepted"):
                            await asyncio.to_thread(self.wfp_reader.acknowledge, batch)
                        else:
                            logger.warning("WFP event batch rejected by server (%s)", ack.get("reason", "unknown"))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("WFP event collection/transmission failed (%s)", type(exc).__name__)
                delay = 0.01 if self.wfp_reader.pending.qsize() else 2
                if await self._wait_or_stop(stop, delay):
                    break

        async def software_inventory_loop():
            first_collection = True
            while not stop.is_set():
                if first_collection:
                    request_id, force = None, False
                    first_collection = False
                else:
                    try:
                        request_id = await asyncio.wait_for(inventory_requests.get(),
                                                            timeout=self.software_inventory_interval_seconds)
                        force = request_id is not None
                    except TimeoutError:
                        request_id, force = None, False
                try:
                    await self._collect_and_send_software_inventory(ws, pending, send_lock,
                        request_id=request_id, force=force)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Software inventory collection/transmission failed (%s)", type(exc).__name__)

        async def software_job_loop():
            while not stop.is_set():
                payload = await job_offers.get()
                job_id = payload.get("job_id") if isinstance(payload, dict) else None
                try:
                    job_id = str(UUID(job_id))
                except (TypeError, ValueError, AttributeError):
                    job_id = None
                cancellation = asyncio.Event()
                if job_id is not None:
                    active_job_cancellations[job_id] = cancellation
                    if job_id in pending_job_cancellations:
                        pending_job_cancellations.discard(job_id)
                        cancellation.set()
                try:
                    await self._run_software_job(
                        payload, ws, pending, send_lock, gui_actions, cancellation)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.exception("Software job processing failed (%s)", type(exc).__name__)
                finally:
                    if job_id is not None:
                        active_job_cancellations.pop(job_id, None)

        async def software_job_cancel_loop():
            while not stop.is_set():
                payload = await software_job_cancellations.get()
                try:
                    job_id = str(UUID(payload.get("job_id")))
                except (TypeError, ValueError, AttributeError):
                    continue
                cancellation = active_job_cancellations.get(job_id)
                if cancellation is not None:
                    cancellation.set()
                else:
                    pending_job_cancellations.add(job_id)
                    if len(pending_job_cancellations) > 256:
                        pending_job_cancellations.pop()

        async def rdp_access_loop():
            while not stop.is_set():
                payload = await rdp_requests.get()
                await self._run_rdp_access_request(payload, ws, pending, send_lock)

        async def process_request_loop():
            while not stop.is_set():
                payload = await process_requests.get()
                try:
                    await self._run_process_request(payload, ws, pending, send_lock)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.exception("Process request failed (%s)", type(exc).__name__)

        async def network_interface_request_loop():
            while not stop.is_set():
                payload = await network_interface_requests.get()
                try:
                    if not isinstance(payload, dict) or set(payload) != {"request_id"}:
                        continue
                    request_id = str(UUID(payload["request_id"]))
                    try:
                        interfaces = await asyncio.to_thread(collect_network_interfaces)
                        error_code = None
                    except Exception as exc:
                        logger.warning("Live interface collection failed (%s)", type(exc).__name__)
                        interfaces = []
                        error_code = "collection_failed"
                    ack = await self._send_session_event(ws, "client.network.interfaces.result", {
                        "request_id": request_id,
                        "collected_at": datetime.now(UTC).isoformat(),
                        "interfaces": interfaces,
                        "error_code": error_code,
                    }, pending, send_lock)
                    if not ack.get("accepted"):
                        logger.warning("Live interface result was rejected by server (%s)", ack.get("reason", "unknown"))
                except asyncio.CancelledError:
                    raise
                except (TypeError, ValueError, AttributeError):
                    logger.warning("Rejected invalid live network interface request")
                except Exception as exc:
                    logger.exception("Live network interface request failed (%s)", type(exc).__name__)

        async def storage_request_loop():
            while not stop.is_set():
                payload = await storage_requests.get()
                try:
                    await self._run_storage_request(payload, ws, pending, send_lock)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.exception("Storage request failed (%s)", type(exc).__name__)

        async def terminal_command_loop():
            while not stop.is_set():
                payload = await terminal_requests.get()
                try:
                    await terminal_manager.handle_command(payload)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Terminal command failed (%s)", type(exc).__name__)

        async def power_request_loop(requests: asyncio.Queue, command_switch: str,
                                    result_event: str, unavailable_code: str,
                                    failed_code: str):
            while not stop.is_set():
                payload = await requests.get()
                if not isinstance(payload, dict) or set(payload) != {"request_id", "delay_seconds"}:
                    logger.warning("Rejected malformed device power request")
                    continue
                try:
                    request_id = str(UUID(payload["request_id"]))
                    if type(payload["delay_seconds"]) is not int or payload["delay_seconds"] != 60:
                        raise ValueError("unsupported power action delay")
                    if platform.system() != "Windows":
                        status, error_code = "FAILED", unavailable_code
                    else:
                        try:
                            result = await asyncio.to_thread(subprocess.run, [
                                "shutdown.exe", command_switch, "/t", "60", "/c",
                                "Power action requested by a LabGuard administrator",
                            ], capture_output=True, timeout=10, check=False, shell=False,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                            status, error_code = (("ACCEPTED", None) if result.returncode == 0
                                                  else ("FAILED", failed_code))
                        except (OSError, subprocess.SubprocessError):
                            status, error_code = "FAILED", failed_code
                    ack = await self._send_session_event(ws, result_event, {
                        "request_id": request_id, "status": status, "error_code": error_code,
                    }, pending, send_lock)
                    if not ack.get("accepted"):
                        logger.warning("Device power action result was rejected by server (%s)",
                                       ack.get("reason", "unknown"))
                except (TypeError, ValueError, AttributeError):
                    logger.warning("Rejected invalid device power request")
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.exception("Device power request failed (%s)", type(exc).__name__)

        async def shutdown_request_loop():
            await power_request_loop(shutdown_requests, "/s", "client.device.shutdown.result",
                                     "shutdown_unavailable", "shutdown_failed")

        async def restart_request_loop():
            await power_request_loop(restart_requests, "/r", "client.device.restart.result",
                                     "restart_unavailable", "restart_failed")

        async def lock_request_loop():
            while not stop.is_set():
                payload = await lock_requests.get()
                if not isinstance(payload, dict) or set(payload) != {"request_id"}:
                    logger.warning("Rejected malformed device lock request")
                    continue
                try:
                    request_id = str(UUID(payload["request_id"]))
                except (TypeError, ValueError, AttributeError):
                    logger.warning("Rejected invalid device lock request")
                    continue
                try:
                    if platform.system() != "Windows":
                        status, error_code = "FAILED", "lock_unavailable"
                    else:
                        try:
                            from labguard_client.features.power import lock_workstation
                            locked = await asyncio.to_thread(lock_workstation)
                            status, error_code = (("ACCEPTED", None) if locked
                                                  else ("FAILED", "lock_failed"))
                        except Exception:
                            logger.exception("Windows workstation lock failed")
                            status, error_code = "FAILED", "lock_failed"
                    ack = await self._send_session_event(ws, "client.device.lock.result", {
                        "request_id": request_id, "status": status, "error_code": error_code,
                    }, pending, send_lock)
                    if not ack.get("accepted"):
                        logger.warning("Device lock result was rejected by server (%s)",
                                       ack.get("reason", "unknown"))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.exception("Device lock request failed (%s)", type(exc).__name__)

        async def unlock_request_loop():
            while not stop.is_set():
                payload = await unlock_requests.get()
                if not isinstance(payload, dict) or set(payload) != {"request_id"}:
                    logger.warning("Rejected malformed device unlock request")
                    continue
                try:
                    request_id = str(UUID(payload["request_id"]))
                except (TypeError, ValueError, AttributeError):
                    logger.warning("Rejected invalid device unlock request")
                    continue
                try:
                    from labguard_client.features.power import unlock_workstation
                    error_code = await asyncio.to_thread(unlock_workstation)
                    status = "ACCEPTED" if error_code is None else "FAILED"
                    ack = await self._send_session_event(ws, "client.device.unlock.result", {
                        "request_id": request_id, "status": status, "error_code": error_code,
                    }, pending, send_lock)
                    if not ack.get("accepted"):
                        logger.warning("Device unlock result was rejected by server (%s)",
                                       ack.get("reason", "unknown"))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.exception("Device unlock request failed (%s)", type(exc).__name__)

        async def file_delivery_loop():
            while not stop.is_set():
                payload = await file_deliveries.get()
                try:
                    delivery_id = str(UUID(payload.get("delivery_id", ""))) if isinstance(payload, dict) else ""
                    try:
                        result = await asyncio.to_thread(receive_file_delivery,
                            self.server_url, self.ssl_context, payload)
                        result_code = result["result_code"]
                        target_path = result["target_path"]
                    except (OSError, ValueError, urllib.error.URLError) as exc:
                        result, result_code, target_path = {"status": "FAILED"}, type(exc).__name__.lower(), None
                    ack = await self._send_session_event(ws, "client.file.delivery.result", {
                        "delivery_id": delivery_id, "status": result["status"],
                        "result_code": result_code, "target_path": target_path,
                    }, pending, send_lock)
                    if not ack.get("accepted"):
                        logger.warning("File delivery result was rejected by server (%s)", ack.get("reason", "unknown"))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.exception("File delivery failed (%s)", type(exc).__name__)

        async def screenshot_request_loop():
            capture_limit = asyncio.Semaphore(4)
            active_captures: set[asyncio.Task] = set()

            async def run_capture(payload):
                try:
                    async with capture_limit:
                        await self._run_screenshot_request(payload, ws, pending, send_lock)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.exception("Screenshot request processing failed (%s)", type(exc).__name__)

            try:
                while not stop.is_set():
                    payload = await screenshot_requests.get()
                    task = asyncio.create_task(run_capture(payload))
                    active_captures.add(task)
                    task.add_done_callback(active_captures.discard)
            finally:
                for task in active_captures:
                    task.cancel()
                if active_captures:
                    await asyncio.gather(*active_captures, return_exceptions=True)

        async def run_screen_stream(payload: dict):
            capture = None
            peer_connection = None
            capture_task = asyncio.create_task(
                asyncio.to_thread(
                    start_screen_stream_capture,
                    payload["width"],
                    payload["height"],
                    payload["quality"],
                    max_frame_bytes=payload.get(
                        "max_frame_bytes",
                        MAX_STREAM_IMAGE_BYTES,
                    ),
                ),
            )
            try:
                try:
                    capture = await asyncio.shield(capture_task)
                except asyncio.CancelledError:
                    capture = await capture_task
                    raise
                stream_id = UUID(payload["stream_id"])
                if payload.get("transport", "webrtc") == "mjpeg":
                    frame_number = 0
                    while not stop.is_set():
                        content = await asyncio.to_thread(capture.read_frame)
                        frame_number += 1
                        packet = encode_screen_stream_packet(
                            stream_id,
                            frame_number,
                            content,
                        )
                        async with send_lock:
                            await ws.send(packet)
                    return
                from aiortc import (
                    RTCConfiguration,
                    RTCPeerConnection,
                    RTCSessionDescription,
                    RTCRtpSender,
                )
                from labguard_client.features.screenshots.webrtc import (
                    ScreenCaptureVideoTrack,
                )

                peer_connection = RTCPeerConnection(
                    RTCConfiguration(iceServers=[]),
                )
                track = ScreenCaptureVideoTrack(
                    capture,
                    fps=payload["target_fps"],
                )
                sender = peer_connection.addTrack(track)
                h264_codecs = [
                    codec
                    for codec in RTCRtpSender.getCapabilities("video").codecs
                    if codec.mimeType.lower() == "video/h264"
                ]
                if not h264_codecs:
                    raise RuntimeError("h264_encoder_unavailable")
                for transceiver in peer_connection.getTransceivers():
                    if transceiver.sender is sender:
                        transceiver.setCodecPreferences(h264_codecs)

                connected = asyncio.Event()
                connection_failed = asyncio.Event()

                @peer_connection.on("connectionstatechange")
                async def on_connection_state_change():
                    if peer_connection.connectionState == "connected":
                        connected.set()
                    elif peer_connection.connectionState == "failed":
                        connection_failed.set()

                offer = await peer_connection.createOffer()
                await peer_connection.setLocalDescription(offer)
                local_description = peer_connection.localDescription
                if local_description is None:
                    raise RuntimeError("screen_stream_offer_unavailable")
                acknowledgement = await self._send_session_event(
                    ws,
                    "client.screen_stream.offer",
                    {
                        "stream_id": str(stream_id),
                        "type": local_description.type,
                        "sdp": local_description.sdp,
                    },
                    pending,
                    send_lock,
                    timeout=30,
                )
                answer = acknowledgement.get("answer")
                if (
                    not acknowledgement.get("accepted")
                    or not isinstance(answer, dict)
                    or answer.get("type") != "answer"
                    or not isinstance(answer.get("sdp"), str)
                ):
                    raise RuntimeError(
                        acknowledgement.get("reason", "screen_stream_signaling_rejected"),
                    )
                await peer_connection.setRemoteDescription(
                    RTCSessionDescription(
                        sdp=answer["sdp"],
                        type=answer["type"],
                    ),
                )
                await asyncio.wait_for(connected.wait(), timeout=30)
                stop_wait = asyncio.create_task(stop.wait())
                failed_wait = asyncio.create_task(connection_failed.wait())
                try:
                    completed, _pending = await asyncio.wait(
                        {stop_wait, failed_wait},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if failed_wait in completed and not stop.is_set():
                        raise RuntimeError("screen_stream_connection_failed")
                finally:
                    for task in (stop_wait, failed_wait):
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(stop_wait, failed_wait, return_exceptions=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Live screen capture stopped (%s)", type(exc).__name__)
            finally:
                if peer_connection is not None:
                    try:
                        await peer_connection.close()
                    except Exception as exc:
                        logger.warning("Live screen WebRTC cleanup failed (%s)", type(exc).__name__)
                if capture is not None:
                    try:
                        await asyncio.to_thread(capture.stop)
                    except Exception as exc:
                        logger.warning("Live screen capture cleanup failed (%s)", type(exc).__name__)

        async def screen_stream_loop():
            active_stream_id: str | None = None
            active_task: asyncio.Task | None = None
            try:
                while not stop.is_set():
                    command = await screen_stream_requests.get()
                    operation = command["operation"]
                    stream_id = command["stream_id"]
                    if operation == "stop":
                        if stream_id == active_stream_id and active_task is not None:
                            active_task.cancel()
                            await asyncio.gather(active_task, return_exceptions=True)
                            active_task = None
                            active_stream_id = None
                        continue
                    if active_task is not None and not active_task.done():
                        logger.warning("Ignored screen preview start while another stream is active")
                        continue
                    active_stream_id = stream_id
                    active_task = asyncio.create_task(run_screen_stream(command))
            finally:
                if active_task is not None and not active_task.done():
                    active_task.cancel()
                    await asyncio.gather(active_task, return_exceptions=True)

        async def run_remote_desktop(
            payload: dict,
            input_queue: asyncio.Queue[list[dict]],
        ):
            session_id = UUID(payload["session_id"])
            capture = None
            peer_connection = None
            desktop_state_task = None
            mjpeg_task = None
            input_task = None
            capture_start_cancelled = threading.Event()
            capture_task = asyncio.create_task(
                asyncio.to_thread(
                    start_screen_stream_capture,
                    payload["width"],
                    payload["height"],
                    payload["quality"],
                    interactive=True,
                    cancel_event=capture_start_cancelled,
                ),
            )
            try:
                try:
                    capture = await asyncio.shield(capture_task)
                except asyncio.CancelledError:
                    capture_start_cancelled.set()
                    try:
                        capture = await capture_task
                    except Exception as capture_error:
                        logging.getLogger("labguard_client.remote_desktop").info(
                            "Remote Desktop startup canceled during endpoint approval (%s)",
                            type(capture_error).__name__,
                        )
                    raise
                except Exception as capture_error:
                    failure_code = str(capture_error)
                    logging.getLogger("labguard_client.remote_desktop").warning(
                        "Remote Desktop startup failed (%s)",
                        failure_code,
                    )
                    reportable_failure_codes = {
                        "no_active_session",
                        "windows_capture_dependencies_missing",
                        "required_windows_privilege_missing",
                        "desktop_access_denied",
                        "windows_capture_setup_failed",
                        "remote_desktop_uac_cancelled",
                        "remote_desktop_elevation_timeout",
                        "remote_desktop_interactive_user_unavailable",
                        "remote_desktop_interactive_session_privilege_missing",
                        "remote_desktop_elevation_dependencies_missing",
                        "remote_desktop_elevation_broker_start_failed",
                        "remote_desktop_elevation_failed",
                        "remote_desktop_elevation_required",
                        "remote_desktop_start_cancelled",
                        "remote_desktop_elevation_authentication_failed",
                        "remote_desktop_elevation_handshake_invalid",
                        "remote_desktop_elevation_broker_failed",
                    }
                    if failure_code not in reportable_failure_codes:
                        if failure_code.startswith(
                            "remote_desktop_elevation_failed_windows_",
                        ):
                            pass
                        else:
                            failure_code = "remote_desktop_start_failed"
                    try:
                        acknowledgement = await self._send_session_event(
                            ws,
                            "client.remote_desktop.start.failed",
                            {
                                "session_id": str(session_id),
                                "code": failure_code,
                            },
                            pending,
                            send_lock,
                            timeout=10,
                        )
                        if not acknowledgement.get("accepted"):
                            logging.getLogger(
                                "labguard_client.remote_desktop",
                            ).warning(
                                "Server rejected Remote Desktop startup failure "
                                "report (%s)",
                                acknowledgement.get("reason", "unknown"),
                            )
                    except Exception as report_error:
                        logging.getLogger(
                            "labguard_client.remote_desktop",
                        ).warning(
                            "Could not report Remote Desktop startup failure (%s)",
                            type(report_error).__name__,
                        )
                    raise
                video_transport = payload.get("video_transport", "webrtc")
                if video_transport not in {"webrtc", "mjpeg"}:
                    raise ValueError("remote_desktop_video_transport_invalid")
                input_channel = None
                connected = asyncio.Event()
                connection_failed = asyncio.Event()
                if video_transport == "webrtc":
                    from aiortc import (
                        RTCConfiguration,
                        RTCPeerConnection,
                        RTCSessionDescription,
                        RTCRtpSender,
                    )
                    from labguard_client.features.screenshots.webrtc import (
                        ScreenCaptureVideoTrack,
                        configure_h264_sender_bitrate,
                    )
                    from labguard_client.features.remote_desktop.ice import (
                        to_aiortc_ice_servers,
                    )

                    peer_connection = RTCPeerConnection(
                        RTCConfiguration(
                            iceServers=to_aiortc_ice_servers(
                                payload.get("ice_servers"),
                            ),
                        ),
                    )
                    track = ScreenCaptureVideoTrack(
                        capture,
                        fps=payload["target_fps"],
                    )
                    sender = peer_connection.addTrack(track)
                    configure_h264_sender_bitrate(sender)
                    input_channel = peer_connection.createDataChannel(
                        "labguard-input",
                        ordered=True,
                    )
                    h264_codecs = [
                        codec
                        for codec in RTCRtpSender.getCapabilities("video").codecs
                        if codec.mimeType.lower() == "video/h264"
                    ]
                    if not h264_codecs:
                        raise RuntimeError("h264_encoder_unavailable")
                    for transceiver in peer_connection.getTransceivers():
                        if transceiver.sender is sender:
                            transceiver.setCodecPreferences(h264_codecs)

                    @input_channel.on("message")
                    def on_remote_input(message):
                        try:
                            if isinstance(message, bytes):
                                message = message.decode("utf-8")
                            if not isinstance(message, str) or len(message.encode("utf-8")) > 48 * 1024:
                                raise ValueError("remote_input_invalid")
                            event = validate_remote_input(json.loads(message))
                            capture.send_input_event(event)
                            response = {
                                "kind": "ack",
                                "event_id": event["event_id"],
                                "accepted": True,
                            }
                        except (UnicodeDecodeError, ValueError, RuntimeError, OSError) as exc:
                            logging.getLogger("labguard_client.remote_desktop").warning(
                                "Remote input was rejected (%s)",
                                str(exc)[:96],
                            )
                            event_id = None
                            try:
                                decoded = json.loads(message) if isinstance(message, str) else {}
                                event_id = decoded.get("event_id") if isinstance(decoded, dict) else None
                                UUID(event_id)
                            except (TypeError, ValueError):
                                return
                            response = {
                                "kind": "ack",
                                "event_id": event_id,
                                "accepted": False,
                                "code": str(exc)[:64],
                            }
                        if input_channel.readyState == "open":
                            input_channel.send(json.dumps(response, separators=(",", ":")))

                async def send_desktop_state():
                    last_cursor_state = None
                    while not stop.is_set():
                        if video_transport == "mjpeg" or (
                            input_channel is not None
                            and input_channel.readyState == "open"
                        ):
                            try:
                                cursor_state = capture.cursor_state
                                if cursor_state != last_cursor_state:
                                    if video_transport == "mjpeg":
                                        acknowledgement = await self._send_session_event(
                                            ws,
                                            "client.remote_desktop.cursor",
                                            {
                                                "session_id": str(session_id),
                                                "state": cursor_state,
                                            },
                                            pending,
                                            send_lock,
                                            timeout=10,
                                        )
                                        if acknowledgement.get("accepted"):
                                            last_cursor_state = cursor_state
                                    else:
                                        input_channel.send(json.dumps({
                                            "kind": "cursor",
                                            **cursor_state,
                                        }, separators=(",", ":")))
                                        last_cursor_state = cursor_state
                                clipboard_payload = capture.take_clipboard_payload()
                                if clipboard_payload is not None:
                                    try:
                                        if video_transport == "mjpeg":
                                            acknowledgement = await self._send_session_event(
                                                ws,
                                                "client.remote_desktop.clipboard",
                                                {
                                                    "session_id": str(session_id),
                                                    "text_base64": clipboard_payload,
                                                },
                                                pending,
                                                send_lock,
                                                timeout=10,
                                            )
                                            if not acknowledgement.get("accepted"):
                                                capture.restore_clipboard_payload(clipboard_payload)
                                        else:
                                            input_channel.send(json.dumps({
                                                "kind": "clipboard.changed",
                                                "text_base64": clipboard_payload,
                                            }, separators=(",", ":")))
                                    except Exception:
                                        capture.restore_clipboard_payload(clipboard_payload)
                                        raise
                            except Exception as exc:
                                logging.getLogger("labguard_client.remote_desktop").warning(
                                    "Could not send Remote Desktop session metadata (%s)",
                                    type(exc).__name__,
                                )
                        await asyncio.sleep(0.1)

                async def process_server_input():
                    while not stop.is_set():
                        events = await input_queue.get()
                        rejected_events = []
                        for raw_event in events:
                            try:
                                capture.send_input_event(validate_remote_input(raw_event))
                            except (TypeError, ValueError, RuntimeError, OSError) as exc:
                                logging.getLogger("labguard_client.remote_desktop").warning(
                                    "Server-relayed Remote Desktop input was rejected (%s)",
                                    str(exc)[:96],
                                )
                                event_id = raw_event.get("event_id")
                                if isinstance(event_id, str):
                                    rejected_events.append({
                                        "event_id": event_id,
                                        "accepted": False,
                                        "code": str(exc)[:64],
                                    })
                        if rejected_events:
                            try:
                                await self._send_session_event(
                                    ws,
                                    "client.remote_desktop.input.result",
                                    {
                                        "session_id": str(session_id),
                                        "results": rejected_events,
                                    },
                                    pending,
                                    send_lock,
                                    timeout=10,
                                )
                            except Exception as exc:
                                logging.getLogger("labguard_client.remote_desktop").warning(
                                    "Could not report rejected Remote Desktop input (%s)",
                                    type(exc).__name__,
                                )

                async def send_mjpeg_frames():
                    frame_number = 0
                    try:
                        while not stop.is_set():
                            content = await asyncio.to_thread(capture.read_frame)
                            frame_number += 1
                            packet = encode_screen_stream_packet(
                                session_id,
                                frame_number,
                                content,
                            )
                            async with send_lock:
                                await ws.send(packet)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logging.getLogger("labguard_client.remote_desktop").warning(
                            "Remote Desktop MJPEG transport stopped (%s)",
                            type(exc).__name__,
                        )
                        connection_failed.set()

                if video_transport == "mjpeg":
                    mjpeg_task = asyncio.create_task(send_mjpeg_frames())
                    input_task = asyncio.create_task(process_server_input())
                    desktop_state_task = asyncio.create_task(send_desktop_state())
                    acknowledgement = await self._send_session_event(
                        ws,
                        "client.remote_desktop.ready",
                        {"session_id": str(session_id)},
                        pending,
                        send_lock,
                        timeout=15,
                    )
                    if not acknowledgement.get("accepted"):
                        raise RuntimeError(
                            acknowledgement.get(
                                "reason",
                                "remote_desktop_server_channel_unavailable",
                            ),
                        )
                else:
                    @peer_connection.on("connectionstatechange")
                    async def on_connection_state_change():
                        if peer_connection.connectionState == "connected":
                            connected.set()
                        elif peer_connection.connectionState == "failed":
                            connection_failed.set()

                    offer = await peer_connection.createOffer()
                    await peer_connection.setLocalDescription(offer)
                    local_description = peer_connection.localDescription
                    if local_description is None:
                        raise RuntimeError("remote_desktop_offer_unavailable")
                    acknowledgement = await self._send_session_event(
                        ws,
                        "client.remote_desktop.offer",
                        {
                            "session_id": str(session_id),
                            "type": local_description.type,
                            "sdp": local_description.sdp,
                        },
                        pending,
                        send_lock,
                        timeout=30,
                    )
                    answer = acknowledgement.get("answer")
                    if (
                        not acknowledgement.get("accepted")
                        or not isinstance(answer, dict)
                        or answer.get("type") != "answer"
                        or not isinstance(answer.get("sdp"), str)
                    ):
                        raise RuntimeError(
                            acknowledgement.get("reason", "remote_desktop_signaling_rejected"),
                        )
                    await peer_connection.setRemoteDescription(
                        RTCSessionDescription(sdp=answer["sdp"], type=answer["type"]),
                    )
                    desktop_state_task = asyncio.create_task(send_desktop_state())
                    connected_wait = asyncio.create_task(connected.wait())
                    connection_failed_wait = asyncio.create_task(connection_failed.wait())
                    try:
                        connection_events, _pending = await asyncio.wait(
                            {connected_wait, connection_failed_wait},
                            timeout=30,
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        if not connection_events:
                            raise RuntimeError("remote_desktop_connection_timeout")
                        if connection_failed_wait in connection_events:
                            raise RuntimeError("remote_desktop_connection_failed")
                    finally:
                        for task in (connected_wait, connection_failed_wait):
                            if not task.done():
                                task.cancel()
                        await asyncio.gather(
                            connected_wait,
                            connection_failed_wait,
                            return_exceptions=True,
                        )
                stop_wait = asyncio.create_task(stop.wait())
                failed_wait = asyncio.create_task(connection_failed.wait())
                try:
                    completed, _pending = await asyncio.wait(
                        {stop_wait, failed_wait},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if failed_wait in completed and not stop.is_set():
                        raise RuntimeError("remote_desktop_connection_failed")
                finally:
                    for task in (stop_wait, failed_wait):
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(stop_wait, failed_wait, return_exceptions=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "Interactive remote desktop stopped (%s): %s",
                    type(exc).__name__, str(exc)[:256],
                )
            finally:
                if mjpeg_task is not None:
                    mjpeg_task.cancel()
                    await asyncio.gather(mjpeg_task, return_exceptions=True)
                if desktop_state_task is not None:
                    desktop_state_task.cancel()
                    await asyncio.gather(desktop_state_task, return_exceptions=True)
                if input_task is not None:
                    input_task.cancel()
                    await asyncio.gather(input_task, return_exceptions=True)
                if peer_connection is not None:
                    try:
                        await peer_connection.close()
                    except Exception as exc:
                        logger.warning(
                            "Remote desktop WebRTC cleanup failed (%s)",
                            type(exc).__name__,
                        )
                if capture is not None:
                    try:
                        await asyncio.to_thread(capture.stop)
                    except Exception as exc:
                        logger.warning(
                            "Remote desktop capture cleanup failed (%s)",
                            type(exc).__name__,
                        )

        async def remote_desktop_loop():
            active_session_id: str | None = None
            active_task: asyncio.Task | None = None
            active_input_queue: asyncio.Queue[list[dict]] | None = None
            try:
                while not stop.is_set():
                    command = await remote_desktop_requests.get()
                    operation = command["operation"]
                    session_id = command["session_id"]
                    if operation in {"input", "clipboard"}:
                        if (
                            session_id != active_session_id
                            or active_input_queue is None
                            or active_task is None
                            or active_task.done()
                        ):
                            logger.warning(
                                "Ignored stale Remote Desktop %s command for session %s",
                                operation,
                                session_id,
                            )
                            continue
                        events = (
                            command["events"]
                            if operation == "input"
                            else [{
                                "event_id": str(uuid4()),
                                "kind": "clipboard.enabled",
                                "enabled": command["enabled"],
                            }]
                        )
                        try:
                            active_input_queue.put_nowait(events)
                        except asyncio.QueueFull:
                            logger.warning(
                                "Dropped Remote Desktop input because the endpoint queue is full",
                            )
                        continue
                    if operation == "stop":
                        logger.info(
                            "Remote Desktop stop received for session %s",
                            session_id,
                        )
                        if session_id == active_session_id and active_task is not None:
                            active_task.cancel()
                            await asyncio.gather(active_task, return_exceptions=True)
                            active_task = None
                            active_session_id = None
                            active_input_queue = None
                            logger.info(
                                "Remote Desktop session %s stopped",
                                session_id,
                            )
                        elif session_id != active_session_id:
                            logger.info(
                                "Ignored stale Remote Desktop stop for session %s",
                                session_id,
                            )
                        continue
                    if active_task is not None and not active_task.done():
                        logger.warning(
                            "Ignored Remote Desktop start for session %s while "
                            "session %s is still active",
                            session_id,
                            active_session_id,
                        )
                        continue
                    active_session_id = session_id
                    active_input_queue = asyncio.Queue(maxsize=128)
                    active_task = asyncio.create_task(
                        run_remote_desktop(command, active_input_queue),
                    )
            finally:
                if active_task is not None and not active_task.done():
                    active_task.cancel()
                    await asyncio.gather(active_task, return_exceptions=True)

        async def exam_browser_scan_loop():
            while not stop.is_set():
                payload = await exam_browser_scans.get()
                try:
                    if not isinstance(payload, dict) or set(payload) != {"scan_id", "browser_names"}:
                        continue
                    scan_id = str(UUID(payload["scan_id"]))
                    requested = payload["browser_names"]
                    supported = {"msedge.exe", "chrome.exe", "firefox.exe"}
                    if (not isinstance(requested, list) or len(requested) > 8
                            or any(not isinstance(name, str) for name in requested)):
                        continue
                    names = {name.casefold() for name in requested} & supported
                    processes = await asyncio.to_thread(list_processes, limit=MAX_PROCESSES)
                    counts = {}
                    for process in processes:
                        name = str(process.get("name") or "").casefold()
                        if name in names:
                            counts[name] = counts.get(name, 0) + 1
                    result = await self._send_session_event(ws, "client.exam.browser_scan", {
                        "scan_id": scan_id,
                        "browsers": [{"name": name, "count": count}
                                     for name, count in sorted(counts.items())]}, pending, send_lock)
                    if not result.get("accepted"):
                        logger.warning("Exam browser scan was rejected by server (%s)",
                                       result.get("reason", "unknown"))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Exam browser scan failed (%s)", type(exc).__name__)

        async def peripheral_snapshot_loop():
            last_signature = None
            last_sent_at = 0.0
            while not stop.is_set():
                try:
                    peripherals = await asyncio.to_thread(collect_peripherals)
                    if peripherals is not None:
                        signature = json.dumps(peripherals, sort_keys=True, separators=(",", ":"))
                        now = asyncio.get_running_loop().time()
                        if signature != last_signature or now - last_sent_at >= 30:
                            payload = {"collected_at": datetime.now(UTC).isoformat(),
                                       "peripherals": peripherals}
                            ack = await self._send_session_event(
                                ws, "client.peripheral.snapshot", payload, pending, send_lock)
                            if ack.get("accepted"):
                                last_signature = signature
                                last_sent_at = now
                            else:
                                logger.warning("Peripheral snapshot was rejected by server (%s)",
                                               ack.get("reason", "unknown"))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Peripheral monitoring failed (%s)", type(exc).__name__)
                if await self._wait_or_stop(stop, 5):
                    break

        tasks = [asyncio.create_task(self._read_session_acks(ws, pending, inventory_requests, job_offers, rdp_requests, process_requests, screenshot_requests, exam_browser_scans, network_interface_requests, shutdown_requests, restart_requests, file_deliveries, gui_actions, software_job_cancellations, storage_requests, terminal_requests, screen_stream_requests, remote_desktop_requests, lock_requests, unlock_requests)),
                 asyncio.create_task(heartbeat_loop()), asyncio.create_task(telemetry_loop()),
                 asyncio.create_task(software_inventory_loop()),
                 asyncio.create_task(software_job_loop()), asyncio.create_task(software_job_cancel_loop()),
                 asyncio.create_task(rdp_access_loop()),
                 asyncio.create_task(process_request_loop()), asyncio.create_task(network_interface_request_loop()),
                 asyncio.create_task(shutdown_request_loop()), asyncio.create_task(restart_request_loop()),
                 asyncio.create_task(lock_request_loop()),
                 asyncio.create_task(unlock_request_loop()),
                 asyncio.create_task(file_delivery_loop()),
                 asyncio.create_task(stop.wait()),
                 asyncio.create_task(peripheral_snapshot_loop()), asyncio.create_task(wfp_event_loop())]
        tasks.append(asyncio.create_task(screenshot_request_loop()))
        tasks.append(asyncio.create_task(screen_stream_loop()))
        tasks.append(asyncio.create_task(remote_desktop_loop()))
        tasks.append(asyncio.create_task(exam_browser_scan_loop()))
        tasks.append(asyncio.create_task(storage_request_loop()))
        tasks.append(asyncio.create_task(terminal_command_loop()))
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if tasks[8] in done:
                return
            for task in done:
                if task is tasks[0]:
                    await task
                    raise ConnectionError("Authenticated agent session ended")
                await task
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await terminal_manager.close_all()

    def _inventory_digest_path(self):
        state_file = getattr(self.identity, "state_file", None)
        return state_file.parent / "software-inventory.sha256" if state_file else None

    def _read_inventory_digest(self) -> str | None:
        path = self._inventory_digest_path()
        if path is None:
            return None
        try:
            value = path.read_text(encoding="ascii").strip()
            return value if re.fullmatch(r"[0-9a-f]{64}", value) else None
        except OSError:
            return None

    def _save_inventory_digest(self, value: str) -> None:
        path = self._inventory_digest_path()
        if path is None:
            return
        try:
            temp = path.with_suffix(path.suffix + ".tmp")
            temp.write_text(value + "\n", encoding="ascii")
            temp.replace(path)
        except OSError as exc:
            logging.getLogger("labguard_client").warning(
                "Could not persist software inventory fingerprint (%s)", type(exc).__name__)

    async def _send_inventory_event(self, ws: ClientConnection, payload: dict,
                                    pending: dict[str, asyncio.Future], send_lock: asyncio.Lock):
        ack = await self._send_session_event(ws, "client.software_inventory", payload, pending, send_lock)
        if ack.get("reason") != "inventory_rate_limited":
            return ack
        retry_after = ack.get("retry_after_seconds")
        if (not isinstance(retry_after, (int, float)) or isinstance(retry_after, bool)
                or not 1 <= retry_after <= 60):
            return ack
        # Inventory transfer is a background task; a short bounded retry must
        # not block heartbeats or interrupt the authenticated session.
        await asyncio.sleep(retry_after)
        return await self._send_session_event(ws, "client.software_inventory", payload, pending, send_lock)

    async def _collect_and_send_software_inventory(self, ws: ClientConnection, pending: dict,
                                                    send_lock: asyncio.Lock, *, request_id: str | None,
                                                    force: bool, collected=None, job_id: str | None = None) -> bool:
        logger = logging.getLogger("labguard_client")
        started_at = datetime.now(UTC).isoformat()
        collected = collected or await asyncio.to_thread(collect_software_inventory)
        digest = inventory_digest(collected.entries)
        common = {"collection_id": str(uuid4()), "request_id": request_id, "inventory_version": 1,
                  "started_at": started_at, "collection_status": "COMPLETE" if collected.complete else "PARTIAL",
                  "inventory_digest": digest, "errors": collected.errors, "job_id": job_id}
        if not force and collected.complete and digest == self._read_inventory_digest():
            payload = {**common, "batch_index": 0, "batch_count": 1, "unchanged": True, "entries": []}
            ack = await self._send_inventory_event(ws, payload, pending, send_lock)
            if ack.get("accepted"):
                self._save_inventory_digest(digest)
                return True
            if not ack.get("full_refresh_required"):
                logger.warning("Unchanged software inventory report was rejected (%s)", ack.get("reason", "unknown"))
                return False
            common["collection_id"] = str(uuid4())
        batches = batch_entries(collected.entries, common)
        for index, entries in enumerate(batches):
            payload = {**common, "batch_index": index, "batch_count": len(batches),
                       "unchanged": False, "entries": entries}
            ack = await self._send_inventory_event(ws, payload, pending, send_lock)
            if not ack.get("accepted"):
                logger.warning("Software inventory batch was rejected (%s)", ack.get("reason", "unknown"))
                return False
        if collected.complete:
            self._save_inventory_digest(digest)
        logger.info("Software inventory sent entries=%d batches=%d status=%s", len(collected.entries),
                    len(batches), common["collection_status"])
        return True

    def _job_journal_path(self):
        state_file = getattr(self.identity, "state_file", None)
        return state_file.parent / "software-jobs.json" if state_file else None

    def _load_job_journal(self) -> dict[str, dict]:
        path = self._job_journal_path()
        if path is None:
            return {}
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            jobs = value.get("jobs", {}) if isinstance(value, dict) else {}
            return jobs if isinstance(jobs, dict) else {}
        except FileNotFoundError:
            return {}
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            logging.getLogger("labguard_client").warning("Could not read software job journal")
            return {}

    def _save_job_journal(self, jobs: dict[str, dict]) -> None:
        path = self._job_journal_path()
        if path is None:
            raise OSError("Persistent identity state is required for software jobs")
        terminal = [(key, value) for key, value in jobs.items()
                    if value.get("status") in {"SUCCEEDED", "FAILED"}]
        active = [(key, value) for key, value in jobs.items()
                  if value.get("status") not in {"SUCCEEDED", "FAILED"}]
        bounded = dict((active + terminal[-200:])[-205:])
        temp = path.with_suffix(path.suffix + ".tmp")
        temp.write_text(json.dumps({"version": 1, "jobs": bounded}, separators=(",", ":")), encoding="utf-8")
        temp.replace(path)

    @staticmethod
    def _verified_gui_installer_path(offer: SoftwareJobOffer) -> Path:
        if not offer.installer_filename or not offer.installer_sha256:
            raise GuiAutomationError("installer_identity_missing")
        filename = offer.installer_filename
        if (Path(filename).name != filename
                or Path(filename).suffix.casefold() not in {".exe", ".msi", ".msix"}
                or any(char in filename for char in ("/", "\\", ":", "\x00"))):
            raise GuiAutomationError("installer_filename_invalid")
        profile = (
            active_console_user_profile() if running_in_service_session()
            else Path(os.environ.get("USERPROFILE") or Path.home())
        )
        download_dir = profile / "Downloads" / "LabGuard"
        installer_path = download_dir / filename
        try:
            if installer_path.is_symlink() or not installer_path.is_file():
                raise GuiAutomationError("installer_file_unavailable")
            resolved_dir = download_dir.resolve(strict=True)
            resolved_path = installer_path.resolve(strict=True)
            resolved_path.relative_to(resolved_dir)
            digest = hashlib.sha256()
            with resolved_path.open("rb") as stream:
                while chunk := stream.read(1024 * 1024):
                    digest.update(chunk)
        except GuiAutomationError:
            raise
        except (OSError, ValueError) as exc:
            raise GuiAutomationError("installer_file_unavailable") from exc
        if not hmac.compare_digest(digest.hexdigest(), offer.installer_sha256):
            raise GuiAutomationError("installer_integrity_check_failed")
        return resolved_path

    @staticmethod
    def _gui_executable_sha256(executable: Path) -> str:
        try:
            if executable.is_symlink():
                raise GuiAutomationError("registered_uninstaller_unavailable")
            resolved = executable.resolve(strict=True)
            if not resolved.is_file():
                raise GuiAutomationError("registered_uninstaller_unavailable")
            digest = hashlib.sha256()
            with resolved.open("rb") as stream:
                while chunk := stream.read(1024 * 1024):
                    digest.update(chunk)
            return digest.hexdigest()
        except GuiAutomationError:
            raise
        except (OSError, RuntimeError, ValueError) as exc:
            raise GuiAutomationError("registered_uninstaller_unavailable") from exc

    @staticmethod
    def _gui_progress_values(snapshot: dict) -> tuple:
        values = []

        def visit(component):
            if not isinstance(component, dict):
                return
            progress = component.get("progress")
            if component.get("type") == "ProgressBar" and isinstance(progress, dict):
                values.append((
                    component.get("control_id"),
                    progress.get("current"),
                    progress.get("minimum"),
                    progress.get("maximum"),
                ))
            for child in component.get("children", []):
                visit(child)

        visit(snapshot.get("component_tree"))
        return tuple(values)

    @staticmethod
    def _compact_gui_snapshot(snapshot: dict) -> dict:
        compact = json.loads(json.dumps(snapshot, ensure_ascii=True))
        if "window_title" not in compact and isinstance(compact.get("title"), str):
            compact["window_title"] = compact["title"]

        text_components: list[dict] = []

        def collect_text(component):
            if not isinstance(component, dict):
                return
            if str(component.get("type") or "").casefold() == "text":
                text_components.append(component)
            for child in component.get("children", []):
                collect_text(child)

        def normalized_label(value):
            return " ".join(str(value or "").split()).casefold().rstrip(":").strip()

        def nearest_edit_label(component):
            field = component.get("bounds")
            if not isinstance(field, dict):
                return ""
            try:
                left = float(field["left"])
                top = float(field["top"])
                right = float(field.get("right", left + float(field.get("width", 0))))
                bottom = float(field.get("bottom", top + float(field.get("height", 0))))
                field_center_x = (left + right) / 2
                field_center_y = (top + bottom) / 2
                field_height = float(field.get("height", bottom - top))
            except (KeyError, TypeError, ValueError):
                return ""

            candidates = []
            for label_component in text_components:
                label_text = " ".join(str(
                    label_component.get("text") or label_component.get("name") or "").split())
                label = normalized_label(label_text)
                bounds = label_component.get("bounds")
                if not label or not isinstance(bounds, dict):
                    continue
                try:
                    label_left = float(bounds["left"])
                    label_top = float(bounds["top"])
                    label_right = float(bounds.get(
                        "right", label_left + float(bounds.get("width", 0))))
                    label_bottom = float(bounds.get(
                        "bottom", label_top + float(bounds.get("height", 0))))
                except (KeyError, TypeError, ValueError):
                    continue

                label_center_y = (label_top + label_bottom) / 2
                vertical_distance = abs(field_center_y - label_center_y)
                horizontal_gap = left - label_right
                if (0 <= horizontal_gap <= 240
                        and vertical_distance <= max(18, field_height * 1.25)):
                    candidates.append((max(0, horizontal_gap) + vertical_distance * 4, label_text))
                    continue

                vertical_gap = top - label_bottom
                horizontal_overlap = min(right, label_right) - max(left, label_left)
                if -4 <= vertical_gap <= 36 and horizontal_overlap > 0:
                    candidates.append((240 + max(0, vertical_gap)
                                       + abs(field_center_x - (label_left + label_right) / 2), label_text))

            return min(candidates, default=(0, ""), key=lambda item: item[0])[1]

        collect_text(compact.get("component_tree"))

        def trim(component):
            if not isinstance(component, dict):
                return
            if str(component.get("type") or "").casefold() == "edit":
                label = nearest_edit_label(component)
                if label:
                    component["field_label"] = label
                component.pop("is_password", None)
            # Geometry is used locally above to associate labels with edits,
            # but is not useful to the server or dashboard preview.
            component.pop("bounds", None)
            for field, limit in (
                ("name", 500),
                ("text", 500),
                ("value", 1000),
                ("automation_id", 300),
                ("class_name", 300),
            ):
                if isinstance(component.get(field), str):
                    component[field] = component[field][:limit]
            value = component.get("value")
            if (str(component.get("type") or "").casefold() != "edit"
                    and isinstance(value, str)
                    and value in (component.get("text"), component.get("name"))):
                component.pop("value", None)
            for child in component.get("children", []):
                trim(child)

        trim(compact.get("component_tree"))

        def encoded_size() -> int:
            return len(json.dumps(compact, separators=(",", ":"), ensure_ascii=True).encode("utf-8"))

        if encoded_size() > 48 * 1024:
            def reduce_for_limit(component):
                if not isinstance(component, dict):
                    return
                component_type = str(component.get("type", "")).casefold()
                for field in ("name", "text"):
                    if isinstance(component.get(field), str):
                        component[field] = component[field][:180]
                if component_type in {"button", "checkbox", "radiobutton", "text", "edit"}:
                    if isinstance(component.get("value"), str):
                        component["value"] = component["value"][:180]
                else:
                    component.pop("value", None)
                for field in ("automation_id", "class_name"):
                    if isinstance(component.get(field), str):
                        component[field] = component[field][:120]
                for child in component.get("children", []):
                    reduce_for_limit(child)

            reduce_for_limit(compact.get("component_tree"))
            compact["component_data_compacted"] = True
        if encoded_size() > 48 * 1024:
            raise GuiAutomationError("ui_snapshot_too_large")
        return compact

    async def _run_gui_software_job(self, offer: SoftwareJobOffer, ws, pending,
                                    send_lock, gui_actions: asyncio.Queue,
                                    cancellation_event: asyncio.Event | None = None) -> dict:
        logger = logging.getLogger("labguard_client")
        def diagnostic(event: str, **details: Any) -> None:
            if offer.action == "UNINSTALL":
                self._log_software_uninstall_diagnostic(
                    offer.job_id, event, details)

        diagnostic(
            "job_started",
            source=offer.source,
            entry_key=offer.package_id,
            installation_scope=offer.installation_scope,
        )
        if offer.action not in {"INSTALL", "UNINSTALL"}:
            raise GuiAutomationError("gui_operation_unsupported")
        if os.name != "nt":
            raise GuiAutomationError("windows_interactive_session_required")
        use_active_session = running_in_service_session()

        installer_path: Path | None = None
        uninstaller_command = None
        identity = dict(offer.gui_package_identity or {})
        identity.update({"operation": offer.action, "package_id": offer.package_id,
                         "version": offer.version})
        if offer.action == "INSTALL":
            installer_path = await asyncio.to_thread(self._verified_gui_installer_path, offer)
            identity.update({"filename": offer.installer_filename,
                             "sha256": offer.installer_sha256})
        else:
            target = offer.gui_target
            if not isinstance(target, dict):
                raise GuiAutomationError("registry_uninstall_target_invalid")
            environment = dict(os.environ)
            allowed_user_sid = None
            if target.get("installation_scope") == "USER":
                allowed_user_sid = await asyncio.to_thread(active_console_user_sid)
                profile = (
                    await asyncio.to_thread(active_console_user_profile)
                    if use_active_session else Path(os.environ.get("USERPROFILE") or Path.home())
                )
                environment.update({
                    "USERPROFILE": str(profile),
                    "LOCALAPPDATA": str(profile / "AppData" / "Local"),
                    "APPDATA": str(profile / "AppData" / "Roaming"),
                })
            try:
                registered = await asyncio.to_thread(
                    registered_gui_uninstaller,
                    target,
                    allowed_user_sid=allowed_user_sid,
                    environ=environment,
                )
            except RuntimeError as exc:
                code = str(exc)
                if not re.fullmatch(r"[a-z0-9_:-]+", code):
                    code = "registered_uninstaller_unavailable"
                diagnostic("uninstaller_resolution_failed", result_code=code)
                raise GuiAutomationError(code) from exc
            uninstaller_command = {
                "kind": registered.kind,
                "executable": registered.executable,
                "arguments": list(registered.arguments),
            }
            logger.info(
                "Resolved registry uninstall string job_id=%s type=%s command=%s",
                offer.job_id, registered.kind,
                _uninstaller_command_for_log(registered.executable, registered.arguments),
            )
            diagnostic(
                "uninstaller_resolved",
                uninstaller_type=registered.kind,
                command=_uninstaller_command_for_log(
                    registered.executable, registered.arguments),
            )
            identity.update({
                "entry_key": target["entry_key"],
                "display_name": target["name"],
                "publisher": target.get("publisher"),
                "version": target.get("version"),
                "filename": Path(registered.executable).name,
                "sha256": await asyncio.to_thread(
                    self._gui_executable_sha256, Path(registered.executable)),
                "architecture": target.get("architecture"),
                "installation_scope": target["installation_scope"],
                "uninstaller_type": registered.kind,
            })
            diagnostic(
                "target_identity",
                identity={
                    key: identity.get(key)
                    for key in (
                        "entry_key", "display_name", "publisher", "version",
                        "architecture", "installation_scope", "uninstaller_type",
                    )
                },
                executable_sha256=identity["sha256"],
            )
        session_id = str(uuid4())
        session_cache: dict[str, dict] = {}
        known_edit_values: dict[tuple[str, int], str] = {}
        handled_signatures: set[str] = set()
        ignored_signatures: set[str] = set()
        capture_number = 0
        last_server_request_at: float | None = None
        last_state: AutomationState | None = None
        progress_percent = 1
        last_button_text = ""
        saw_completion_text = False
        saw_ui_observation = False
        waiting_signature: str | None = None
        waiting_tracker = WaitingStateTracker()
        activity = ActivitySample(0.0, 0, 0)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + offer.timeout_seconds

        progress_for_state = {
            AutomationState.LAUNCHING: 2,
            AutomationState.INITIAL_DELAY: 5,
            AutomationState.CAPTURING: 10,
            AutomationState.CACHE_LOOKUP: 15,
            AutomationState.EXECUTING_INTERACTIONS: 40,
            AutomationState.WAITING: 55,
            AutomationState.POTENTIALLY_IDLE: 65,
            AutomationState.USER_INTERACTION_REQUIRED: 70,
            AutomationState.VALIDATING: 85,
            AutomationState.COMPLETED: 100,
            AutomationState.FAILED: 90,
        }

        async def transition(state: AutomationState, evidence: str = "") -> None:
            nonlocal last_state, progress_percent
            if state == last_state:
                return
            last_state = state
            progress_percent = max(progress_percent, progress_for_state[state])
            logger.info("GUI installer state=%s at=%s evidence=%s",
                        state.value, datetime.now(UTC).isoformat(), evidence[:200])
            diagnostic(
                "state_transition",
                state=state.value,
                evidence=evidence[:200],
            )
            try:
                ack = await self._send_session_event(ws, "client.job.progress", {
                    "job_id": offer.job_id,
                    "progress_percent": min(progress_percent, 99),
                    "progress_message": f"{state.value}: {evidence}"[:256],
                }, pending, send_lock)
                if not ack.get("accepted"):
                    logger.warning("GUI installer progress rejected (%s)", ack.get("reason", "unknown"))
            except Exception as exc:
                logger.warning("GUI installer progress could not be sent (%s)", type(exc).__name__)

        def ui_call(executor, function, *args, **kwargs):
            return loop.run_in_executor(
                executor, functools.partial(function, *args, **kwargs))

        async def capture(executor, gui_session: GuiAutomationSession,
                          process_id: int, tracked):
            nonlocal saw_ui_observation
            try:
                captured = await ui_call(
                    executor, gui_session.capture, process_id, tracked)
                if captured is not None:
                    saw_ui_observation = True
                    _restore_known_edit_values(known_edit_values, captured.snapshot)
                return captured
            except GuiAutomationError as exc:
                if str(exc) == "installer_window_not_found":
                    diagnostic(
                        "ui_capture_unavailable",
                        result_code="installer_window_not_found",
                        tracked_process_count=len(tracked),
                    )
                    return None
                raise

        async def request_human_interaction(captured: CapturedUI, reason: str):
            nonlocal capture_number, last_server_request_at
            if last_server_request_at is not None:
                elapsed = loop.time() - last_server_request_at
                if elapsed < SERVER_DATA_REQUEST_INTERVAL:
                    await asyncio.sleep(SERVER_DATA_REQUEST_INTERVAL - elapsed)
            capture_number += 1
            capture_id = f"capture-{capture_number:06d}"
            snapshot = self._compact_gui_snapshot(captured.snapshot)
            request_payload = {
                "job_id": offer.job_id,
                "session_id": session_id,
                "capture_id": capture_id,
                "installer_identity": {
                    key: value for key, value in identity.items()
                    if key in {"operation", "package_id", "display_name", "publisher", "version",
                               "filename", "sha256", "entry_key", "architecture",
                               "installation_scope", "uninstaller_type"}
                },
                "snapshot": snapshot,
                "reason": reason,
            }
            diagnostic(
                "ui_observed",
                capture_id=capture_id,
                reason=reason,
                signature=captured.signature,
                interactive_control_count=len(
                    interactive_controls(captured.snapshot.get("component_tree"))),
            )
            last_server_request_at = loop.time()
            logger.info("GUI interaction request reason=%s signature=%s capture=%s",
                        reason, captured.signature, capture_id)
            ack = await self._send_session_event(
                ws, "client.gui.observation", request_payload, pending, send_lock,
                timeout=max(self.timeout, USER_INTERACTION_TIMEOUT),
            )
            if not ack.get("accepted"):
                raise GuiAutomationError("gui_observation_rejected")
            action_info = ack.get("gui_action")
            if not isinstance(action_info, dict):
                raise GuiAutomationError("gui_action_response_missing")
            diagnostic(
                "server_action_received",
                capture_id=capture_id,
                action_kind=action_info.get("kind"),
                request_id=action_info.get("request_id"),
            )
            fingerprint = action_info.get("fingerprint")
            if not isinstance(fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
                raise GuiAutomationError("invalid_server_gui_fingerprint")
            if action_info.get("kind") == "CACHED":
                interaction = action_info.get("interaction")
                if (not isinstance(interaction, dict)
                        or interaction.get("ui_signature") != fingerprint):
                    raise GuiAutomationError("invalid_global_cache_response")
                diagnostic(
                    "interaction_selected",
                    capture_id=capture_id,
                    source="CACHED",
                    fingerprint=fingerprint,
                )
                if offer.action == "INSTALL":
                    self._log_received_software_install_action(
                        job_id=offer.job_id, session_id=session_id,
                        capture_id=capture_id, request_id=None,
                        source="CACHED", fingerprint=fingerprint, action=interaction)
                logger.info("GUI global cache hit fingerprint=%s", fingerprint)
                interaction = {**interaction, "ui_signature": captured.signature}
                return interaction, None, "GLOBAL", fingerprint
            if action_info.get("kind") == "DECISION":
                interaction = action_info.get("interaction")
                request_id = action_info.get("request_id")
                if (not isinstance(interaction, dict) or not isinstance(request_id, str)
                        or interaction.get("ui_signature") != fingerprint):
                    raise GuiAutomationError("invalid_replayed_gui_decision")
                diagnostic(
                    "interaction_selected",
                    capture_id=capture_id,
                    request_id=request_id,
                    source="DECISION",
                    fingerprint=fingerprint,
                )
                if offer.action == "INSTALL":
                    self._log_received_software_install_action(
                        job_id=offer.job_id, session_id=session_id,
                        capture_id=capture_id, request_id=request_id,
                        source="DECISION", fingerprint=fingerprint, action=interaction)
                interaction = {**interaction, "ui_signature": captured.signature}
                return interaction, request_id, "HUMAN", fingerprint
            if action_info.get("kind") != "MANUAL" or not isinstance(action_info.get("request_id"), str):
                raise GuiAutomationError("invalid_gui_action_response")
            request_id = action_info["request_id"]
            diagnostic(
                "interaction_requested",
                capture_id=capture_id,
                request_id=request_id,
                fingerprint=fingerprint,
                reason=reason,
            )
            await transition(AutomationState.USER_INTERACTION_REQUIRED, reason)
            response_deadline = min(deadline, loop.time() + USER_INTERACTION_TIMEOUT)
            while True:
                remaining = response_deadline - loop.time()
                if remaining <= 0:
                    raise GuiAutomationError("user_interaction_timeout")
                try:
                    message = await asyncio.wait_for(gui_actions.get(), timeout=remaining)
                except TimeoutError as exc:
                    raise GuiAutomationError("user_interaction_timeout") from exc
                if (message.get("job_id") != offer.job_id
                        or message.get("request_id") != request_id
                        or message.get("session_id") != session_id
                        or message.get("capture_id") != capture_id
                        or message.get("ui_signature") != fingerprint):
                    logger.warning("Ignored stale or mismatched GUI interaction response")
                    continue
                interaction = message.get("decision")
                if (not isinstance(interaction, dict)
                        or interaction.get("ui_signature") != fingerprint):
                    raise GuiAutomationError("invalid_gui_action_response")
                diagnostic(
                    "interaction_selected",
                    capture_id=capture_id,
                    request_id=request_id,
                    source="MANUAL",
                    fingerprint=fingerprint,
                )
                if offer.action == "INSTALL":
                    self._log_received_software_install_action(
                        job_id=offer.job_id, session_id=session_id,
                        capture_id=capture_id, request_id=request_id,
                        source="MANUAL", fingerprint=fingerprint, action=interaction)
                logger.info("GUI human decision received request=%s", request_id)
                interaction = {**interaction, "ui_signature": captured.signature}
                return interaction, request_id, "HUMAN", fingerprint

        async def report_action_result(request_id: str | None, fingerprint: str,
                                       success: bool, expected_transition: bool,
                                       post_snapshot: dict | None, error_code: str | None):
            payload = {
                "job_id": offer.job_id,
                "request_id": request_id,
                "session_id": session_id,
                "fingerprint": fingerprint,
                "success": success,
                "expected_transition": expected_transition,
                "post_snapshot": (
                    self._compact_gui_snapshot(post_snapshot)
                    if isinstance(post_snapshot, dict) else None
                ),
                "error_code": error_code,
            }
            diagnostic(
                "gui_action_result",
                request_id=request_id,
                fingerprint=fingerprint,
                success=success,
                expected_transition=expected_transition,
                error_code=error_code,
            )
            try:
                result_ack = await self._send_session_event(
                    ws, "client.gui.action_result", payload, pending, send_lock)
                if not result_ack.get("accepted"):
                    logger.warning("GUI action result rejected (%s)",
                                   result_ack.get("reason", "unknown"))
            except Exception as exc:
                logger.warning("GUI action result could not be sent (%s)", type(exc).__name__)

        def completion_text(snapshot: dict) -> bool:
            terms = []

            def visit(component):
                if not isinstance(component, dict):
                    return
                terms.append(str(component.get("text") or ""))
                for child in component.get("children", []):
                    visit(child)

            visit(snapshot.get("component_tree"))
            pattern = (
                r"\b(finished|installation complete|completed successfully|successfully installed)\b"
                if offer.action == "INSTALL" else
                r"\b(finished|uninstallation complete|uninstalled successfully|removed successfully)\b"
            )
            return bool(re.search(pattern, " ".join(terms), re.I))

        async def completed_result(exit_code: int | None):
            if offer.action == "UNINSTALL":
                diagnostic(
                    "process_exited",
                    exit_code=exit_code,
                    ui_observed=saw_ui_observation,
                    tracked_process_count=len(activity.processes),
                )
            if exit_code not in {0, 3010}:
                raise GuiAutomationError(
                    f"software_process_exit_{exit_code if exit_code is not None else 'unknown'}")
            expected = identity.get("display_name")
            if offer.action == "UNINSTALL":
                await transition(AutomationState.VALIDATING, "verifying installed software removal")
                if not isinstance(expected, str) or not expected.strip():
                    raise GuiAutomationError("inventory_identity_missing")

                def log_inventory_scan(attempt: int, inventory: SoftwareInventory,
                                       target_present: bool) -> None:
                    diagnostic(
                        "inventory_scan",
                        attempt=attempt,
                        complete=inventory.complete,
                        entries=len(inventory.entries),
                        errors=inventory.errors,
                        detected_package_managers=inventory.detected_package_managers,
                        target_present=target_present,
                    )

                inventory = await _wait_for_gui_uninstall_inventory(
                    identity,
                    timeout_seconds=max(0, deadline - loop.time()),
                    on_scan=log_inventory_scan,
                )
                report_ok = await self._collect_and_send_software_inventory(
                    ws, pending, send_lock, request_id=None, force=True,
                    collected=inventory, job_id=offer.job_id,
                )
                if not report_ok:
                    raise GuiAutomationError("inventory_report_failed")
                if not inventory.complete:
                    diagnostic("verification_failed", result_code="inventory_verification_incomplete")
                    raise GuiAutomationError("inventory_verification_incomplete")
                if _gui_uninstall_inventory_contains_target(identity, inventory.entries):
                    diagnostic("verification_failed", result_code="inventory_verification_failed")
                    raise GuiAutomationError("inventory_verification_failed")
                diagnostic("verification_succeeded", exit_code=exit_code)
                await transition(AutomationState.COMPLETED, "uninstallation verified by a complete inventory scan")
                return {
                    "status": "SUCCEEDED",
                    "result_code": "verified_success_reboot_required" if exit_code == 3010 else "verified_success",
                    "result_summary": "The uninstaller exited and a complete inventory confirmed removal.",
                    "error_message": None,
                }
            if identity.get("verify_inventory") is True:
                if not isinstance(expected, str) or not expected.strip():
                    raise GuiAutomationError("inventory_identity_missing")
                inventory = await asyncio.to_thread(collect_software_inventory)
                if not any(
                    str(item.get("name", "")).casefold() == expected.casefold()
                    and (not identity.get("publisher")
                         or str(item.get("publisher", "")).casefold()
                         == str(identity["publisher"]).casefold())
                    for item in inventory.entries
                ):
                    raise GuiAutomationError("inventory_verification_failed")
            elif not saw_completion_text and last_button_text.casefold() not in {
                "finish", "done", "exit", "close",
            }:
                raise GuiAutomationError("installer_completion_unverified")
            await transition(AutomationState.COMPLETED, "installer process exited successfully")
            return {
                "status": "SUCCEEDED",
                "result_code": "ui_completed",
                "result_summary": "Installer completion was validated.",
                "error_message": None,
            }

        async def run_response(executor, captured: CapturedUI, response: dict,
                               request_id: str | None, source: str, fingerprint: str,
                               *, waiting: bool) -> CapturedUI | None:
            nonlocal last_button_text, saw_completion_text
            try:
                validate_interaction_response(
                    response,
                    captured.snapshot,
                    captured.signature,
                    allow_cached_state_changes=source in {"SESSION", "GLOBAL"},
                )
                if response.get("status") == "ignored":
                    if request_id is None:
                        raise GuiAutomationError("ignored_decision_request_missing")
                    ignored_signatures.add(captured.signature)
                    await report_action_result(
                        request_id, fingerprint, True, False,
                        captured.snapshot, None)
                    await transition(AutomationState.WAITING, "page ignored; monitoring without interaction")
                    return captured
                if response.get("status") != "approved":
                    raise GuiAutomationError("manual_interaction_required")
                sequence = response["interaction_sequence"]
                actionable = [item for item in sequence if item["action"] != "none"]
                diagnostic(
                    "interaction_plan",
                    source=source,
                    request_id=request_id,
                    fingerprint=fingerprint,
                    expected_transition=response["expected_transition"],
                    actions=[
                        {
                            "sequence": item["sequence"],
                            "control_type": item["control_type"],
                            "action": item["action"],
                        }
                        for item in actionable
                    ],
                )
                if not actionable:
                    if waiting:
                        await report_action_result(
                            request_id, fingerprint, True, False,
                            captured.snapshot, None)
                        return captured
                    raise GuiAutomationError("no_interaction_selected")
                if (any(item["control_type"] == "Button" and item["action"] == "click"
                        for item in actionable)
                        and not response["expected_transition"]):
                    raise GuiAutomationError("button_transition_precondition_required")

                # Keep the server payload in captured order for validation. Apply
                # text fields in order, refreshing the UIA wrappers between actions
                # because some installers rebuild their edit controls after input.
                button_clicks = [
                    item for item in actionable
                    if item["control_type"] == "Button" and item["action"] == "click"
                ]
                if len(button_clicks) > 1:
                    raise GuiAutomationError("multiple_button_clicks_unsupported")
                text_actions = [
                    item for item in actionable
                    if item["control_type"] == "Edit" and item["action"] == "set_text"
                ]
                state_actions = [
                    item for item in actionable
                    if item["control_type"] not in {"Edit", "Button"}
                ]
                execution_actions = text_actions + state_actions + button_clicks
                original_control_ids = {
                    item["sequence"]: item["control_id"] for item in execution_actions
                }

                await transition(AutomationState.EXECUTING_INTERACTIONS, f"source={source}")
                current = captured
                transition_baseline_signature = captured.signature
                for index, action in enumerate(execution_actions):
                    transition_baseline_signature = current.signature
                    if action["control_type"] == "Edit":
                        logger.info(
                            "Applying GUI text field action sequence=%s control=%s",
                            action.get("sequence", index + 1), action.get("control_id"),
                        )
                    try:
                        changed = await ui_call(
                            executor, gui_session.apply, action, current.signature,
                            password_field=(
                                action["control_type"] == "Edit"
                                and _is_password_edit(
                                    current.snapshot, action["control_id"])
                            ),
                        )
                        diagnostic(
                            "interaction_action_applied",
                            sequence=action.get("sequence", index + 1),
                            control_type=action.get("control_type"),
                            action=action.get("action"),
                            changed=changed,
                        )
                        if action["control_type"] == "Edit":
                            text_value = action.get("text_value")
                            if isinstance(text_value, str):
                                _remember_edit_value(
                                    known_edit_values, current.snapshot,
                                    action["control_id"], text_value,
                                )
                    except GuiAutomationError as exc:
                        diagnostic(
                            "interaction_action_failed",
                            sequence=action.get("sequence", index + 1),
                            control_type=action.get("control_type"),
                            result_code=str(exc)[:128],
                        )
                        logger.warning(
                            "GUI interaction action failed sequence=%s type=%s control=%s error=%s",
                            action.get("sequence", index + 1), action.get("control_type"),
                            action.get("control_id"), str(exc),
                        )
                        raise
                    if action["control_type"] == "Button":
                        last_button_text = str(action.get("text") or "")
                    remaining_actions = execution_actions[index + 1:]
                    if remaining_actions:
                        # Give the installer time to process this input before
                        # recapturing and resolving the next control by its ID.
                        await asyncio.sleep(INTERACTION_ACTION_DELAY)
                        current = await capture(
                            executor, gui_session, process_id, activity.processes)
                        if current is None:
                            raise GuiAutomationError("interaction_sequence_interrupted")
                        _remap_pending_actions(
                            captured.snapshot, current.snapshot,
                            remaining_actions, original_control_ids,
                        )
                    elif changed:
                        await asyncio.sleep(CLICK_ACTION_DELAY)
                        current = await capture(
                            executor, gui_session, process_id, activity.processes)
                    if action["control_type"] in {"CheckBox", "RadioButton"}:
                        observed = interactive_controls(
                            current.snapshot.get("component_tree") if current else None)
                        matches = [item for item in observed if item["control_id"] == action["control_id"]]
                        if len(matches) != 1 or matches[0]["current_state"] != action["desired_state"]:
                            raise GuiAutomationError("control_state_validation_failed")
                    if current is None:
                        if execution_actions[index + 1:]:
                            raise GuiAutomationError("interaction_sequence_interrupted")
                        break
                    saw_completion_text = saw_completion_text or completion_text(current.snapshot)

                after_signature = current.signature if current is not None else ""
                if not validate_postcondition(
                    transition_baseline_signature, after_signature,
                    response["expected_transition"]):
                    raise GuiAutomationError("expected_transition_not_observed")
                await transition(AutomationState.VALIDATING, f"signature={after_signature or 'closed'}")
                await report_action_result(
                    request_id, fingerprint, True, response["expected_transition"],
                    current.snapshot if current is not None else None, None)
                logger.info("GUI interaction validated source=%s fingerprint=%s post=%s",
                            source, captured.signature, after_signature or "closed")
                if current is not None and current.signature == captured.signature:
                    handled_signatures.add(captured.signature)
                has_edit_control = any(item.get("control_type") == "Edit" for item in sequence)
                has_text_entry = any(item.get("action") == "set_text" for item in actionable)
                should_cache = (
                    actionable
                    and not has_edit_control
                    and not has_text_entry
                    and (response["expected_transition"] or not any(
                        item["control_type"] == "Button" for item in actionable
                    ))
                )
                if should_cache:
                    cache_entry = {
                        "validation_status": "VALID",
                        "fingerprint": fingerprint,
                        "response": {
                            "schema_version": 1,
                            "status": "approved",
                            "ui_signature": captured.signature,
                            "expected_transition": response["expected_transition"],
                            "interaction_sequence": sequence,
                        },
                        "created_at": datetime.now(UTC).isoformat(),
                        "last_used_at": datetime.now(UTC).isoformat(),
                    }
                    session_cache[captured.signature] = cache_entry
                return current
            except GuiAutomationError as exc:
                after_signature = current.signature if "current" in locals() and current else None
                await report_action_result(
                    request_id, fingerprint, False,
                    bool(response.get("expected_transition")),
                    current.snapshot if "current" in locals() and current else None, str(exc))
                raise
            except Exception as exc:
                after_signature = current.signature if "current" in locals() and current else None
                await report_action_result(
                    request_id, fingerprint, False,
                    bool(response.get("expected_transition")),
                    current.snapshot if "current" in locals() and current else None,
                    "control_action_failed")
                raise GuiAutomationError("control_action_failed") from exc

        executable_label = (
            installer_path.name if installer_path is not None
            else Path(uninstaller_command["executable"]).name
        )
        await transition(
            AutomationState.LAUNCHING,
            f"starting {offer.action.casefold()} UI worker for {executable_label}",
        )
        if use_active_session:
            logger.info("Starting active-session GUI worker job=%s operation=%s",
                        offer.job_id, offer.action)
        with concurrent.futures.ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="labguard-gui-installer") as executor:
            gui_session = await ui_call(
                executor,
                GuiAutomationSession,
                installer_path,
                offer.installer_sha256 if offer.action == "INSTALL" else None,
                identity,
                use_active_session=use_active_session,
                uninstaller_command=uninstaller_command,
            )
            try:
                process_id = await ui_call(executor, gui_session.launch)
                diagnostic(
                    "process_started",
                    process_id=process_id,
                    session_mode="active_console" if use_active_session else "current_session",
                )
                activity = await ui_call(executor, gui_session.sample, process_id)
                await transition(AutomationState.INITIAL_DELAY, f"{INITIAL_LAUNCH_DELAY}s")
                startup_deadline = min(deadline, loop.time() + INITIAL_LAUNCH_DELAY)
                tracked_processes = tuple(dict.fromkeys(activity.processes))
                while loop.time() < startup_deadline:
                    await asyncio.sleep(min(
                        PROCESS_MONITOR_INTERVAL,
                        max(0.0, startup_deadline - loop.time()),
                    ))
                    activity = await ui_call(
                        executor, gui_session.sample, process_id, tracked_processes)
                    tracked_processes = tuple(dict.fromkeys(
                        (*tracked_processes, *activity.processes)))
                    activity = ActivitySample(
                        activity.cpu_seconds,
                        activity.read_bytes,
                        activity.write_bytes,
                        tracked_processes,
                    )
                while loop.time() < deadline:
                    activity = await ui_call(
                        executor, gui_session.sample, process_id, activity.processes)
                    if not activity.processes:
                        exit_code = await ui_call(executor, gui_session.poll)
                        if exit_code is not None:
                            return await completed_result(exit_code)

                    await transition(AutomationState.CAPTURING, "reading accessible installer controls")
                    captured = await capture(
                        executor, gui_session, process_id, activity.processes)
                    if captured is None:
                        await asyncio.sleep(PROCESS_MONITOR_INTERVAL)
                        continue
                    saw_completion_text = saw_completion_text or completion_text(captured.snapshot)
                    if captured.signature in ignored_signatures:
                        await asyncio.sleep(PROCESS_MONITOR_INTERVAL)
                        continue

                    is_waiting = has_wait_keyword(captured.snapshot)
                    force_human = False
                    reason = "unfamiliar_ui"
                    if is_waiting:
                        if captured.signature != waiting_signature:
                            waiting_signature = captured.signature
                            waiting_tracker = WaitingStateTracker()
                        previous_activity = activity
                        previous_progress = self._gui_progress_values(captured.snapshot)
                        while True:
                            await transition(AutomationState.WAITING, "waiting keyword detected")
                            await asyncio.sleep(PROCESS_MONITOR_INTERVAL)
                            activity = await ui_call(
                                executor, gui_session.sample, process_id, activity.processes)
                            if not activity.processes:
                                exit_code = await ui_call(executor, gui_session.poll)
                                if exit_code is not None:
                                    return await completed_result(exit_code)
                            next_capture = await capture(
                                executor, gui_session, process_id, activity.processes)
                            if next_capture is None:
                                continue
                            next_progress = self._gui_progress_values(next_capture.snapshot)
                            progress_changed = next_progress != previous_progress
                            meaningful = has_meaningful_activity(previous_activity, activity)
                            state = waiting_tracker.update(
                                loop.time(),
                                waiting=has_wait_keyword(next_capture.snapshot),
                                active=meaningful or progress_changed,
                            )
                            if next_capture.signature != captured.signature or not has_wait_keyword(next_capture.snapshot):
                                waiting_signature = None
                                captured = next_capture
                                break
                            if state == "POTENTIALLY_IDLE":
                                await transition(
                                    AutomationState.POTENTIALLY_IDLE,
                                    f"idle_seconds={loop.time() - (waiting_tracker.idle_since if waiting_tracker.idle_since is not None else loop.time()):.0f}",
                                )
                            elif state == "USER_INTERACTION_REQUIRED":
                                force_human = True
                                reason = "waiting_idle"
                                captured = next_capture
                                break
                            elif state == "WAITING":
                                await transition(AutomationState.WAITING, "installer activity monitored")
                            previous_activity = activity
                            previous_progress = next_progress
                        if not force_human:
                            continue

                    await transition(AutomationState.CACHE_LOOKUP, captured.signature)
                    response = None
                    source = ""
                    request_id = None
                    fingerprint = None
                    if (not force_human and captured.signature not in handled_signatures):
                        for candidate_source, cache in (
                            ("SESSION", session_cache),
                        ):
                            entry = cache.get(captured.signature)
                            if not isinstance(entry, dict) or entry.get("validation_status") != "VALID":
                                continue
                            try:
                                validate_interaction_response(
                                    entry["response"], captured.snapshot, captured.signature,
                                    allow_cached_state_changes=True)
                            except (KeyError, GuiAutomationError):
                                logger.warning("GUI %s cache preconditions did not match %s",
                                               candidate_source.lower(), captured.signature)
                                continue
                            response = entry["response"]
                            source = candidate_source
                            fingerprint = entry.get("fingerprint")
                            if not isinstance(fingerprint, str) or not re.fullmatch(
                                    r"[0-9a-f]{64}", fingerprint):
                                response = None
                                source = ""
                                fingerprint = None
                                continue
                            entry["last_used_at"] = datetime.now(UTC).isoformat()
                            logger.info("GUI %s cache hit fingerprint=%s",
                                        candidate_source.lower(), captured.signature)
                            break
                    if response is None:
                        response, request_id, source, fingerprint = await request_human_interaction(
                            captured, reason)
                        try:
                            validate_interaction_response(
                                response,
                                captured.snapshot,
                                captured.signature,
                                allow_cached_state_changes=source == "GLOBAL",
                            )
                        except GuiAutomationError as exc:
                            raise GuiAutomationError("human_decision_precondition_mismatch") from exc

                    try:
                        after = await run_response(
                            executor, captured, response, request_id, source, fingerprint,
                            waiting=is_waiting)
                    except GuiAutomationError as exc:
                        if str(exc) in {"manual_interaction_required", "no_interaction_selected"}:
                            raise
                        diagnostic(
                            "interaction_validation_failed",
                            result_code=str(exc)[:128],
                        )
                        logger.warning("GUI interaction validation failed; requesting human review (%s)",
                                       str(exc))
                        fresh_capture = await capture(
                            executor, gui_session, process_id, activity.processes)
                        if fresh_capture is None:
                            raise
                        response, request_id, source, fingerprint = await request_human_interaction(
                            fresh_capture, "validation_failed")
                        try:
                            validate_interaction_response(
                                response, fresh_capture.snapshot, fresh_capture.signature)
                        except GuiAutomationError as decision_error:
                            raise GuiAutomationError(
                                "human_decision_precondition_mismatch") from decision_error
                        after = await run_response(
                            executor, fresh_capture, response, request_id, source, fingerprint,
                            waiting=has_wait_keyword(fresh_capture.snapshot))
                    if after is None:
                        activity = await ui_call(
                            executor, gui_session.sample, process_id, activity.processes)
                        continue
                    if after.signature != captured.signature:
                        waiting_signature = None
                    if loop.time() >= deadline:
                        break
                raise GuiAutomationError("installer_timeout")
            finally:
                if cancellation_event is not None and cancellation_event.is_set():
                    try:
                        await asyncio.shield(ui_call(executor, gui_session.cancel))
                    except Exception as exc:
                        logger.warning("GUI installer cancellation could not reach the process (%s)",
                                       type(exc).__name__)
                await ui_call(executor, gui_session.close)

    async def _send_job_terminal(self, job_id: str, state: dict, ws, pending, send_lock):
        success = state.get("status") == "SUCCEEDED"
        event_type = "client.job.completed" if success else "client.job.failed"
        payload = {"job_id": job_id, "result_code": state.get("result_code"),
                   "result_summary": state.get("result_summary"),
                   "error_message": state.get("error_message")}
        try:
            await self._send_session_event(ws, event_type, payload, pending, send_lock)
        except Exception as exc:
            logging.getLogger("labguard_client").warning(
                "Could not report software job result (%s)", type(exc).__name__)

    async def _run_software_job(self, payload: dict, ws, pending, send_lock,
                                gui_actions: asyncio.Queue | None = None,
                                cancellation_event: asyncio.Event | None = None):
        logger = logging.getLogger("labguard_client")
        try:
            offer = SoftwareJobOffer.parse(payload)
        except (TypeError, ValueError) as exc:
            reason = str(exc)[:128] or type(exc).__name__
            logger.warning("Rejected invalid software job offer reason=%s", reason)
            if isinstance(payload, dict):
                try:
                    from uuid import UUID
                    job_id = str(UUID(payload.get("job_id")))
                except (TypeError, ValueError, AttributeError):
                    job_id = None
                if job_id is not None:
                    rejected = {
                        "status": "FAILED",
                        "result_code": "invalid_job_offer",
                        "result_summary": "The client rejected the software job offer before starting it.",
                        "error_message": "The software job offer failed client validation.",
                    }
                    jobs = self._load_job_journal()
                    jobs[job_id] = rejected
                    self._save_job_journal(jobs)
                    await self._send_job_terminal(job_id, rejected, ws, pending, send_lock)
            return
        jobs = self._load_job_journal()
        current = jobs.get(offer.job_id)
        if cancellation_event is None:
            cancellation_event = asyncio.Event()
        if cancellation_event.is_set():
            cancelled = {
                "status": "CANCELLED", "result_code": "cancelled_by_admin",
                "result_summary": "The software job was cancelled before it started.",
                "error_message": "Software operation cancelled.",
            }
            jobs[offer.job_id] = cancelled
            self._save_job_journal(jobs)
            return
        expires = datetime.fromisoformat(offer.expires_at.replace("Z", "+00:00"))
        if current is None and expires.astimezone(UTC) <= datetime.now(UTC):
            logger.info("Ignored expired software job offer id=%s", offer.job_id)
            return
        if current and current.get("status") in {"SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED"}:
            if current.get("status") in {"SUCCEEDED", "FAILED"}:
                await self._send_job_terminal(offer.job_id, current, ws, pending, send_lock)
            return
        if current and current.get("status") == "RUNNING":
            interrupted = {"status": "FAILED", "result_code": "agent_restart_result_unknown",
                           "result_summary": "Agent restarted while package operation was active; it was not repeated.",
                           "error_message": "The previous operation may have completed; review inventory before retrying."}
            jobs[offer.job_id] = interrupted
            self._save_job_journal(jobs)
            await self._send_job_terminal(offer.job_id, interrupted, ws, pending, send_lock)
            return
        if current is None:
            current = {"status": "ACCEPTED"}
            jobs[offer.job_id] = current
            self._save_job_journal(jobs)
        accepted = await self._send_session_event(ws, "client.job.accepted", {"job_id": offer.job_id},
                                                  pending, send_lock)
        if not accepted.get("accepted"):
            if cancellation_event.is_set() or accepted.get("status") == "CANCELLED":
                jobs[offer.job_id] = {
                    "status": "CANCELLED", "result_code": "cancelled_by_admin",
                    "result_summary": "The software job was cancelled before execution began.",
                    "error_message": "Software operation cancelled.",
                }
                self._save_job_journal(jobs)
            if accepted.get("status") == "RUNNING":
                interrupted = {"status": "FAILED", "result_code": "agent_restart_result_unknown",
                    "result_summary": "Agent restarted while package operation was active; it was not repeated.",
                    "error_message": "Review inventory before retrying."}
                jobs[offer.job_id] = interrupted
                self._save_job_journal(jobs)
                await self._send_job_terminal(offer.job_id, interrupted, ws, pending, send_lock)
            return
        if cancellation_event.is_set():
            jobs[offer.job_id] = {
                "status": "CANCELLED", "result_code": "cancelled_by_admin",
                "result_summary": "The software job was cancelled before execution began.",
                "error_message": "Software operation cancelled.",
            }
            self._save_job_journal(jobs)
            return
        started = await self._send_session_event(ws, "client.job.started", {"job_id": offer.job_id},
                                                 pending, send_lock)
        if not started.get("accepted"):
            if cancellation_event.is_set() or started.get("status") == "CANCELLED":
                jobs[offer.job_id] = {
                    "status": "CANCELLED", "result_code": "cancelled_by_admin",
                    "result_summary": "The software job was cancelled before execution began.",
                    "error_message": "Software operation cancelled.",
                }
                self._save_job_journal(jobs)
            return
        jobs[offer.job_id] = {"status": "RUNNING"}
        self._save_job_journal(jobs)

        if offer.package_manager == "GUI" and offer.source != "REGISTRY_SILENT":
            gui_operation = asyncio.create_task(self._run_gui_software_job(
                offer, ws, pending, send_lock, gui_actions or asyncio.Queue(),
                cancellation_event))
            cancel_wait = asyncio.create_task(cancellation_event.wait())
            try:
                await asyncio.wait(
                    {gui_operation, cancel_wait},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if cancellation_event.is_set():
                    gui_operation.cancel()
                    await asyncio.gather(gui_operation, return_exceptions=True)
                    final = {
                        "status": "CANCELLED", "result_code": "cancelled_by_admin",
                        "result_summary": "The GUI software operation was cancelled.",
                        "error_message": "Software operation cancelled.",
                    }
                else:
                    final = await gui_operation
            except asyncio.CancelledError:
                gui_operation.cancel()
                await asyncio.gather(gui_operation, return_exceptions=True)
                if offer.action == "UNINSTALL":
                    self._log_software_uninstall_diagnostic(
                        offer.job_id,
                        "job_interrupted",
                        {"reason": "task_cancelled"},
                    )
                raise
            except GuiAutomationError as exc:
                raw_code = str(exc)[:128].lower()
                validation_detail = None
                if raw_code.startswith("registered_uninstaller_invalid:"):
                    code, validation_detail = raw_code.split(":", 1)
                    if not re.fullmatch(r"[a-z0-9_:-]{1,48}", validation_detail):
                        validation_detail = None
                else:
                    code = raw_code[:64]
                if not re.fullmatch(r"[a-z0-9_:-]+", code):
                    code = "gui_automation_error"
                if offer.action == "UNINSTALL":
                    self._log_software_uninstall_diagnostic(
                        offer.job_id,
                        "job_error",
                        {
                            "error_type": "GuiAutomationError",
                            "result_code": code,
                            "validation_detail": validation_detail,
                        },
                    )
                logger.warning(
                    "GUI software job stopped job_id=%s operation=%s source=%s reason=%s validation_detail=%s",
                    offer.job_id, offer.action, offer.source, code, validation_detail or "none")
                final = {
                    "status": "FAILED",
                    "result_code": code,
                    "result_summary": (
                        (
                            f"The registered uninstall command failed local validation before launch "
                            f"(reason: {validation_detail})."
                            if validation_detail
                            else "The registered uninstall command failed local validation before launch."
                        ) if code == "registered_uninstaller_invalid"
                        else "The GUI operation stopped without repeating an uncertain action."
                    ),
                    "error_message": code,
                }
            except Exception as exc:
                logger.exception("GUI software job failed unexpectedly (%s)", type(exc).__name__)
                if offer.action == "UNINSTALL":
                    self._log_software_uninstall_diagnostic(
                        offer.job_id,
                        "job_error",
                        {
                            "error_type": type(exc).__name__,
                            "result_code": "gui_automation_error",
                        },
                    )
                final = {
                    "status": "FAILED",
                    "result_code": "gui_automation_error",
                    "result_summary": "The GUI operation could not be completed.",
                    "error_message": "The client could not safely continue the selected software operation.",
                }
            finally:
                cancel_wait.cancel()
                await asyncio.gather(cancel_wait, return_exceptions=True)
            if offer.action == "UNINSTALL" and offer.package_manager == "GUI":
                self._log_software_uninstall_diagnostic(
                    offer.job_id,
                    "job_finished",
                    {
                        "status": final.get("status"),
                        "result_code": final.get("result_code"),
                        "error_message": final.get("error_message"),
                    },
                )
            if final.get("status") == "FAILED":
                logger.info("GUI installer state=%s at=%s evidence=%s",
                            AutomationState.FAILED.value, datetime.now(UTC).isoformat(),
                            final.get("result_code"))
                try:
                    await self._send_session_event(ws, "client.job.progress", {
                        "job_id": offer.job_id,
                        "progress_percent": 90,
                        "progress_message": f"{AutomationState.FAILED.value}: {final.get('result_code')}",
                    }, pending, send_lock)
                except Exception as exc:
                    logger.warning("GUI failure state could not be sent (%s)", type(exc).__name__)
            jobs[offer.job_id] = final
            self._save_job_journal(jobs)
            if final.get("status") != "CANCELLED":
                await self._send_job_terminal(offer.job_id, final, ws, pending, send_lock)
            return

        loop = asyncio.get_running_loop()
        progress_queue: asyncio.Queue[str] = asyncio.Queue()
        cancellation = threading.Event()
        def report_progress(message: str):
            loop.call_soon_threadsafe(progress_queue.put_nowait, message[:256])
        operation = asyncio.create_task(asyncio.to_thread(execute_package_job, offer,
            progress=report_progress, cancellation_event=cancellation))
        async def relay_job_cancellation():
            await cancellation_event.wait()
            cancellation.set()
        cancellation_watcher = asyncio.create_task(relay_job_cancellation())
        percent = 5
        try:
            while not operation.done():
                if cancellation_event.is_set():
                    cancellation.set()
                try:
                    message = await asyncio.wait_for(progress_queue.get(), timeout=2)
                except TimeoutError:
                    continue
                percent = min(90, percent + 10)
                try:
                    await self._send_session_event(ws, "client.job.progress", {
                        "job_id": offer.job_id, "progress_percent": percent,
                        "progress_message": message}, pending, send_lock)
                except Exception as exc:
                    logger.warning("Software job progress could not be sent (%s)", type(exc).__name__)
            result = await operation
        except asyncio.CancelledError:
            cancellation.set()
            try:
                result = await asyncio.wait_for(operation, timeout=7)
            except Exception:
                result = None
            if result is not None and result.cancelled:
                failed = {"status": "FAILED", "result_code": "operation_cancelled",
                          "result_summary": result.output, "error_message": "Agent stopped during package operation."}
                jobs[offer.job_id] = failed
                self._save_job_journal(jobs)
            raise
        except (PackageManagerUnavailable, UnsupportedExecutionContext, ValueError) as exc:
            code = str(exc)[:64].lower()
            if not re.fullmatch(r"[a-z0-9_:-]+", code):
                code = "unsupported_execution_context"
            failed = {"status": "FAILED", "result_code": code,
                      "result_summary": "Package operation was not started.", "error_message": code}
            jobs[offer.job_id] = failed
            self._save_job_journal(jobs)
            await self._send_job_terminal(offer.job_id, failed, ws, pending, send_lock)
            return
        except Exception as exc:
            logger.exception("Software package operation failed unexpectedly (%s)", type(exc).__name__)
            failed = {"status": "FAILED", "result_code": "package_operation_error",
                      "result_summary": "Package operation failed unexpectedly.",
                      "error_message": "The package manager operation could not be completed."}
            jobs[offer.job_id] = failed
            self._save_job_journal(jobs)
            await self._send_job_terminal(offer.job_id, failed, ws, pending, send_lock)
            return
        finally:
            cancellation_watcher.cancel()
            await asyncio.gather(cancellation_watcher, return_exceptions=True)

        if cancellation_event.is_set():
            cancelled = {
                "status": "CANCELLED", "result_code": "cancelled_by_admin",
                "result_summary": result.output or "The package manager was stopped.",
                "error_message": "Software operation cancelled.",
            }
            jobs[offer.job_id] = cancelled
            self._save_job_journal(jobs)
            return

        try:
            collected = await asyncio.to_thread(collect_software_inventory)
            report_ok = await self._collect_and_send_software_inventory(
                ws, pending, send_lock, request_id=None, force=True, collected=collected, job_id=offer.job_id)
        except Exception as exc:
            logger.exception("Post-operation software inventory failed (%s)", type(exc).__name__)
            collected = None
            report_ok = False
        if offer.source == "REGISTRY_SILENT":
            found = bool(collected and any(item.get("entry_key") == offer.package_id
                                           for item in collected.entries))
        else:
            found = bool(collected and any(
                item.get("package_id")
                and item["package_id"].casefold() == offer.package_id.casefold()
                and item.get("source") == "WINGET"
                for item in collected.entries
            ))
        if result.timed_out:
            result_code, error = "package_manager_timeout", "Package manager exceeded the configured operation timeout."
            state = "FAILED"
        elif result.cancelled:
            result_code, error = "operation_cancelled", "Package operation was cancelled."
            state = "FAILED"
        elif result.returncode != 0:
            result_code = f"package_manager_exit_{result.returncode}"
            if offer.action == "UNINSTALL":
                command_name = "Registered silent uninstaller" if offer.source == "REGISTRY_SILENT" else "WinGet"
                error = f"{command_name} exited with code {result.returncode}."
                logger.warning(
                    "Software uninstall command failed job_id=%s manager=%s source=%s exit_code=%d output=%s",
                    offer.job_id, offer.package_manager, offer.source, result.returncode,
                    (result.output or "<no output>")[:1000],
                )
            else:
                error = "Package manager reported failure."
            state = "FAILED"
        elif not report_ok:
            result_code, error = "inventory_report_failed", "Operation completed but refreshed inventory was not accepted by the server."
            state = "FAILED"
        elif collected is None:
            result_code, error, state = "inventory_report_failed", "Could not collect post-operation inventory for verification.", "FAILED"
        elif (offer.action == "INSTALL" and found) or (
                offer.action == "UNINSTALL" and not found and collected.complete):
            result_code, error, state = "verified_success", None, "SUCCEEDED"
        else:
            result_code, error, state = "inventory_verification_failed", "Package manager exited successfully, but the refreshed inventory did not confirm the requested result.", "FAILED"
        if result.output:
            result_summary = result.output
        elif offer.action == "UNINSTALL" and result_code.startswith("package_manager_exit_"):
            command_name = "Registered silent uninstaller" if offer.source == "REGISTRY_SILENT" else "WinGet"
            result_summary = f"{command_name} exited with code {result.returncode}; it returned no diagnostic output."
        else:
            result_summary = "Package manager operation finished."
        final = {"status": state, "result_code": result_code,
                 "result_summary": result_summary,
                 "error_message": error}
        jobs[offer.job_id] = final
        self._save_job_journal(jobs)
        await self._send_job_terminal(offer.job_id, final, ws, pending, send_lock)

    async def _run_rdp_access_request(self, payload: dict, ws, pending, send_lock):
        logger = logging.getLogger("labguard_client")
        if not isinstance(payload, dict) or set(payload) != {"request_id", "expires_at", "access_expires_at"}:
            logger.warning("Rejected malformed RDP access request")
            return
        try:
            request_id = str(UUID(payload["request_id"]))
            expires = datetime.fromisoformat(payload["expires_at"].replace("Z", "+00:00"))
            access_expires_at = datetime.fromisoformat(payload["access_expires_at"].replace("Z", "+00:00"))
            if expires.astimezone(UTC) <= datetime.now(UTC):
                result = {"status": "FAILED", "error_code": "rdp_request_expired"}
            else:
                try:
                    result = await asyncio.to_thread(prepare_rdp_access, request_id,
                        access_expires_at.isoformat(), now=datetime.now(UTC))
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("RDP access preparation failed unexpectedly")
                    result = {"status": "FAILED", "error_code": "rdp_prepare_failed"}
        except (TypeError, ValueError, AttributeError):
            logger.warning("Rejected invalid RDP access request payload")
            return
        try:
            result_payload = {"request_id": request_id, "status": result["status"],
                              "error_code": result.get("error_code")}
            username = await asyncio.to_thread(active_windows_username)
            if username is not None and result["status"] == "READY":
                result_payload["username"] = username
            ack = await self._send_session_event(ws, "client.rdp.access.result",
                result_payload, pending, send_lock)
            if not ack.get("accepted"):
                logger.warning("RDP access result was rejected by server (%s)", ack.get("reason", "unknown"))
        except Exception as exc:
            logger.warning("Could not report RDP access result (%s)", type(exc).__name__)

    async def _run_process_request(self, payload: dict, ws, pending, send_lock):
        logger = logging.getLogger("labguard_client")
        expected = {"request_id", "operation", "target_pid", "target_created_at_us", "expires_at"}
        if not isinstance(payload, dict) or set(payload) != expected:
            logger.warning("Rejected malformed process request")
            return
        try:
            request_id = str(UUID(payload["request_id"]))
            operation = payload["operation"]
            expires = datetime.fromisoformat(payload["expires_at"].replace("Z", "+00:00"))
            if operation not in {"LIST", "TERMINATE", "KILL"}:
                raise ValueError("unsupported operation")
            if expires.tzinfo is None:
                raise ValueError("request expiry must include a timezone")
            now = datetime.now(UTC)
            if (operation != "LIST"
                    and expires.astimezone(UTC) > now + timedelta(minutes=2)):
                raise ValueError("request expiry exceeds the supported window")
            expired_by_local_clock = expires.astimezone(UTC) <= now
            if operation == "LIST":
                if payload["target_pid"] is not None or payload["target_created_at_us"] is not None:
                    raise ValueError("list request has an unexpected target")
                if (expired_by_local_clock
                        or expires.astimezone(UTC) > now + timedelta(minutes=2)):
                    logger.warning(
                        "Process list expiry is outside the local clock window; relying on server expiry")
                result_code = None
                try:
                    processes = await asyncio.to_thread(list_processes, limit=MAX_PROCESSES + 1)
                except Exception:
                    processes = []
                    result_code = "process_list_failed"
                if result_code is None and len(processes) > MAX_PROCESSES:
                    result_code = "process_list_truncated"
                    processes = processes[:MAX_PROCESSES]
                batch_size = 8
                batches = [processes[index:index + batch_size]
                           for index in range(0, len(processes), batch_size)] or [[]]
                batch_count = len(batches)
            elif expired_by_local_clock:
                result_code = "request_expired"
                processes = []
                batch_count = 1
            else:
                pid, created_at_us = payload["target_pid"], payload["target_created_at_us"]
                if (not isinstance(pid, int) or isinstance(pid, bool) or not 1 <= pid <= 2_147_483_647
                        or not isinstance(created_at_us, int) or isinstance(created_at_us, bool)
                        or created_at_us <= 0):
                    raise ValueError("invalid process identity")
                result_code = await asyncio.to_thread(terminate_process, pid, created_at_us,
                                                     force=operation == "KILL")
                processes = []
                batch_count = 1
        except (TypeError, ValueError, AttributeError, OverflowError):
            logger.warning("Rejected invalid process request payload")
            return

        try:
            for batch_index in range(batch_count):
                result_payload = {
                    "request_id": request_id,
                    "batch_index": batch_index,
                    "batch_count": batch_count,
                    "processes": batches[batch_index] if operation == "LIST"
                        and result_code not in {"process_list_failed", "request_expired"} else [],
                    "result_code": result_code,
                }
                ack = await self._send_session_event(ws, "client.process.result",
                                                     result_payload, pending, send_lock)
                if not ack.get("accepted"):
                    logger.warning("Process result was rejected by server (%s)", ack.get("reason", "unknown"))
                    break
        except Exception as exc:
            logger.warning("Could not report process result (%s)", type(exc).__name__)

    async def _run_storage_download(self, payload: dict, request_id: str, expires,
                                   ws, pending, send_lock) -> None:
        logger = logging.getLogger("labguard_client")
        allowed_errors = {
            "file_too_large", "file_changed", "path_not_allowed", "path_not_found",
            "not_a_regular_file_or_directory", "request_expired",
            "storage_access_denied", "storage_file_busy", "storage_operation_failed",
        }
        try:
            expected_size = payload.get("size_bytes")
            if type(expected_size) is not int or expected_size < 0:
                raise StorageOperationError("storage_operation_failed")
            if expected_size > MAX_STORAGE_DOWNLOAD_BYTES:
                raise StorageOperationError("file_too_large")
            stream, initial_metadata = await asyncio.to_thread(
                open_storage_file, payload.get("path"), expected_size)
            try:
                chunk_count = (
                    expected_size + STORAGE_DOWNLOAD_CHUNK_BYTES - 1
                ) // STORAGE_DOWNLOAD_CHUNK_BYTES
                digest = hashlib.sha256()
                bytes_read = 0
                for chunk_index in range(chunk_count):
                    chunk = await asyncio.to_thread(
                        read_storage_file_chunk, stream,
                        STORAGE_DOWNLOAD_CHUNK_BYTES)
                    expected_chunk_size = min(
                        STORAGE_DOWNLOAD_CHUNK_BYTES,
                        expected_size - bytes_read,
                    )
                    if len(chunk) != expected_chunk_size:
                        raise StorageOperationError("file_changed")
                    digest.update(chunk)
                    bytes_read += len(chunk)
                    ack = await self._send_session_event(
                        ws, "client.storage.download.chunk", {
                            "request_id": request_id,
                            "chunk_index": chunk_index,
                            "chunk_count": chunk_count,
                            "data": base64.b64encode(chunk).decode("ascii"),
                        }, pending, send_lock,
                        timeout=STORAGE_DOWNLOAD_TIMEOUT_SECONDS,
                    )
                    if not ack.get("accepted"):
                        logger.warning("Storage download chunk rejected (%s)",
                                       ack.get("reason", "unknown"))
                        return
                await asyncio.to_thread(
                    verify_storage_file_unchanged, stream, expected_size,
                    bytes_read, initial_metadata)
                ack = await self._send_session_event(
                    ws, "client.storage.download.complete", {
                        "request_id": request_id,
                        "chunk_count": chunk_count,
                        "size_bytes": bytes_read,
                        "sha256": digest.hexdigest(),
                    }, pending, send_lock,
                    timeout=STORAGE_DOWNLOAD_TIMEOUT_SECONDS,
                )
                if not ack.get("accepted"):
                    logger.warning("Storage download completion rejected (%s)",
                                   ack.get("reason", "unknown"))
            finally:
                await asyncio.to_thread(stream.close)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            candidate = getattr(exc, "code", None)
            error_code = candidate if candidate in allowed_errors else "storage_operation_failed"
            diagnostic = exc
            while diagnostic.__cause__ is not None:
                diagnostic = diagnostic.__cause__
            logger.warning(
                "Storage file download failed request_id=%s code=%s reason=%s exception=%s cause=%s errno=%s winerror=%s",
                request_id, error_code, getattr(exc, "diagnostic", None),
                type(exc).__name__, type(diagnostic).__name__,
                getattr(diagnostic, "errno", None), getattr(diagnostic, "winerror", None),
            )
            try:
                await self._send_session_event(
                    ws, "client.storage.download.failed", {
                        "request_id": request_id,
                        "error_code": error_code,
                    }, pending, send_lock,
                    timeout=STORAGE_DOWNLOAD_TIMEOUT_SECONDS,
                )
            except Exception:
                logger.warning("Could not report storage download failure (%s)", error_code)

    async def _run_storage_folder_download(self, payload: dict, request_id: str,
                                           expires, ws, pending, send_lock) -> None:
        logger = logging.getLogger("labguard_client")
        allowed_errors = {
            "folder_too_large", "folder_too_many_files", "file_changed",
            "path_not_allowed", "path_not_found", "not_a_regular_file_or_directory",
            "request_expired", "storage_access_denied", "storage_file_busy",
            "storage_operation_failed",
        }
        try:
            _root, volume_root, entries, uncompressed_size = await asyncio.to_thread(
                prepare_storage_folder_zip, payload.get("path"))
            file_count = sum(not is_directory
                             for _path, _name, is_directory, _size, _mtime in entries)
            with tempfile.TemporaryFile(mode="w+b") as archive_file:
                await asyncio.to_thread(
                    write_storage_folder_zip, volume_root, entries, archive_file)
                archive_file.flush()
                archive_file.seek(0)
                started = await self._send_session_event(
                    ws, "client.storage.folder_download.started", {
                        "request_id": request_id,
                        "uncompressed_size": uncompressed_size,
                        "file_count": file_count,
                    }, pending, send_lock,
                )
                if not started.get("accepted"):
                    return

                digest = hashlib.sha256()
                total_bytes = 0
                chunk_count = 0
                while True:
                    chunk = await asyncio.to_thread(
                        archive_file.read, STORAGE_FOLDER_DOWNLOAD_CHUNK_BYTES)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    chunk_count += 1
                    digest.update(chunk)
                    ack = await self._send_session_event(
                        ws, "client.storage.folder_download.chunk", {
                            "request_id": request_id,
                            "chunk_index": chunk_count - 1,
                            "data": base64.b64encode(chunk).decode("ascii"),
                        }, pending, send_lock,
                        timeout=STORAGE_FOLDER_DOWNLOAD_TIMEOUT_SECONDS,
                    )
                    if not ack.get("accepted"):
                        logger.info("Storage folder download cancelled (%s)",
                                    ack.get("reason", "server rejected transfer"))
                        return
                ack = await self._send_session_event(
                    ws, "client.storage.folder_download.complete", {
                        "request_id": request_id,
                        "chunk_count": chunk_count,
                        "size_bytes": total_bytes,
                        "sha256": digest.hexdigest(),
                    }, pending, send_lock,
                    timeout=STORAGE_FOLDER_DOWNLOAD_TIMEOUT_SECONDS,
                )
                if not ack.get("accepted"):
                    logger.warning("Storage folder completion rejected (%s)",
                                   ack.get("reason", "unknown"))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            candidate = getattr(exc, "code", None)
            error_code = candidate if candidate in allowed_errors else "storage_operation_failed"
            diagnostic = exc
            while diagnostic.__cause__ is not None:
                diagnostic = diagnostic.__cause__
            logger.warning(
                "Storage folder download failed request_id=%s code=%s reason=%s exception=%s cause=%s errno=%s winerror=%s",
                request_id, error_code, getattr(exc, "diagnostic", None),
                type(exc).__name__, type(diagnostic).__name__,
                getattr(diagnostic, "errno", None), getattr(diagnostic, "winerror", None),
            )
            try:
                await self._send_session_event(
                    ws, "client.storage.folder_download.failed", {
                        "request_id": request_id,
                        "error_code": error_code,
                    }, pending, send_lock,
                    timeout=STORAGE_FOLDER_DOWNLOAD_TIMEOUT_SECONDS,
                )
            except Exception:
                logger.warning("Could not report storage folder download failure (%s)",
                               error_code)
    async def _run_storage_request(self, payload: dict, ws, pending, send_lock):
        logger = logging.getLogger("labguard_client")
        server_expiry_is_authoritative = {
            "SCAN", "SCAN_FOLDER", "LIST_QUARANTINE", "DOWNLOAD", "DOWNLOAD_FOLDER",
        }
        if not isinstance(payload, dict):
            logger.warning("Rejected malformed storage request")
            return
        action = payload.get("action")
        expected_fields = {
            "SCAN": {"request_id", "action", "expires_at"},
            "SCAN_FOLDER": {"request_id", "action", "expires_at", "path"},
            "QUARANTINE": {"request_id", "action", "expires_at", "path", "size_bytes", "kind"},
            "LIST_QUARANTINE": {"request_id", "action", "expires_at"},
            "RESTORE": {"request_id", "action", "expires_at", "quarantine_id"},
            "PURGE": {"request_id", "action", "expires_at", "quarantine_ids"},
            "DOWNLOAD": {"request_id", "action", "expires_at", "path", "size_bytes"},
            "DOWNLOAD_FOLDER": {"request_id", "action", "expires_at", "path"},
        }
        valid_fields = [expected_fields[action]] if action in expected_fields else []
        if action == "SCAN":
            scan_fields = expected_fields["SCAN"]
            valid_fields.extend([
                scan_fields | {"path"},
                scan_fields | {"scan_approach"},
                scan_fields | {"path", "scan_approach"},
                scan_fields | {"load_cache"},
                scan_fields | {"scan_approach", "load_cache"},
            ])
        elif action == "SCAN_FOLDER":
            valid_fields.append(expected_fields["SCAN_FOLDER"] | {"scan_approach"})
        if not valid_fields or set(payload) not in valid_fields:
            logger.warning("Rejected malformed storage request")
            return
        if "load_cache" in payload and (
                action != "SCAN" or payload["load_cache"] is not True
                or "path" in payload):
            logger.warning("Rejected invalid storage cache request")
            return
        requested_scan_approach = payload.get("scan_approach", "OPTIMIZED")
        if requested_scan_approach not in {"CURRENT", "OPTIMIZED"}:
            logger.warning("Rejected unknown storage scan approach")
            return
        # Legacy requests from older servers may still name CURRENT. All active
        # storage scans now use the optimized implementation.
        scan_approach = "OPTIMIZED"
        try:
            request_id = str(UUID(payload["request_id"]))
            expires = datetime.fromisoformat(payload["expires_at"].replace("Z", "+00:00"))
            if expires.tzinfo is None:
                raise ValueError("request expiry must include a timezone")
            is_long_scan = (
                action == "SCAN_FOLDER"
                or action == "SCAN" and "path" in payload
            )
            maximum_expiry = (
                timedelta(hours=2, minutes=1) if action in {"DOWNLOAD", "DOWNLOAD_FOLDER"}
                else timedelta(minutes=11) if action == "PURGE"
                else timedelta(hours=1, minutes=1) if is_long_scan
                else timedelta(minutes=3)
            )
            now = datetime.now(UTC)
            expiry_utc = expires.astimezone(UTC)
            if (action not in server_expiry_is_authoritative
                    and expiry_utc > now + maximum_expiry):
                raise ValueError("invalid expiry")
            if (action in server_expiry_is_authoritative
                    and (expiry_utc <= now or expiry_utc > now + maximum_expiry)):
                logger.warning(
                    "Read-only storage request expiry is outside the local clock window; "
                    "relying on server expiry")
        except (TypeError, ValueError, AttributeError):
            logger.warning("Rejected invalid storage request identity or expiry")
            return

        if action == "DOWNLOAD":
            await self._run_storage_download(
                payload, request_id, expires, ws, pending, send_lock)
            return
        if action == "DOWNLOAD_FOLDER":
            await self._run_storage_folder_download(
                payload, request_id, expires, ws, pending, send_lock)
            return

        result = {
            "request_id": request_id,
            "action": action,
            "status": "COMPLETE",
            "result_code": None,
            "collected_at": datetime.now(UTC).isoformat(),
            "volumes": [],
            "entries": [],
            "quarantine_items": [],
            "purge_results": [],
            "quarantine_id": None,
            "original_path": None,
            "size_bytes": None,
            "kind": None,
            "quarantined_at": None,
            "truncated": False,
            "partial": False,
            "scanned_paths": [],
            "scan_approach": scan_approach,
            "duration_ms": None,
        }
        try:
            if (action not in server_expiry_is_authoritative
                    and expires.astimezone(UTC) <= datetime.now(UTC)):
                result["status"] = "FAILED"
                result["result_code"] = "request_expired"
            else:
                state_file = self.identity.state_file
                state_dir = Path(state_file).parent if state_file else None
                if action in {"SCAN", "SCAN_FOLDER"}:
                    path = None
                    if "path" in payload:
                        if not isinstance(payload["path"], str):
                            raise StorageOperationError("invalid_request")
                        path = payload["path"]
                    scan_started_at = asyncio.get_running_loop().time()
                    try:
                        if payload.get("load_cache"):
                            if state_dir is None:
                                raise StorageOperationError("storage_state_unavailable")
                            scan = await asyncio.to_thread(
                                load_storage_scan_cache, state_dir)
                            result.update(scan)
                        elif path is None:
                            scan = await asyncio.to_thread(scan_storage_optimized)
                            result.update(scan)
                        else:
                            scan = await asyncio.to_thread(scan_storage_optimized, path)
                            result.update(scan)
                    finally:
                        if not payload.get("load_cache"):
                            result["duration_ms"] = int(
                                (asyncio.get_running_loop().time() - scan_started_at) * 1000)
                    if not payload.get("load_cache"):
                        if state_dir is None:
                            raise StorageOperationError("storage_state_unavailable")
                        snapshot = await asyncio.to_thread(
                            save_storage_scan_cache,
                            state_dir,
                            result,
                            folder_path=path if action == "SCAN_FOLDER" else None,
                        )
                        result["scanned_paths"] = snapshot["scanned_paths"]
                elif state_dir is None:
                    raise StorageOperationError("storage_state_unavailable")
                elif action == "QUARANTINE":
                    if (not isinstance(payload["path"], str)
                            or not isinstance(payload["size_bytes"], int)
                            or isinstance(payload["size_bytes"], bool)
                            or payload["size_bytes"] < 0
                            or not isinstance(payload["kind"], str)
                            or payload["kind"] not in {"DIRECTORY", "FILE"}):
                        raise StorageOperationError("invalid_request")
                    item = await asyncio.to_thread(
                        quarantine_path, payload["path"], request_id,
                        payload["size_bytes"], payload["kind"], state_dir)
                    result.update(item)
                elif action == "LIST_QUARANTINE":
                    result["quarantine_items"] = await asyncio.to_thread(
                        list_quarantined, state_dir)
                elif action == "PURGE":
                    if (not isinstance(payload["quarantine_ids"], list)
                            or len(payload["quarantine_ids"]) > 1024
                            or any(not isinstance(item, str)
                                   for item in payload["quarantine_ids"])):
                        raise StorageOperationError("invalid_request")
                    result["purge_results"] = await asyncio.to_thread(
                        purge_quarantined, payload["quarantine_ids"], state_dir, expires)
                else:
                    if not isinstance(payload["quarantine_id"], str):
                        raise StorageOperationError("invalid_request")
                    restored = await asyncio.to_thread(
                        restore_quarantined, payload["quarantine_id"], state_dir)
                    result.update(restored)
        except StorageOperationError as exc:
            result["status"] = "FAILED"
            result["result_code"] = exc.code
        except OSError:
            logger.exception("Storage request failed at the operating-system boundary")
            result["status"] = "FAILED"
            result["result_code"] = "storage_operation_failed"
        except Exception:
            logger.exception("Unexpected storage request failure")
            result["status"] = "FAILED"
            result["result_code"] = "storage_operation_failed"

        item_key = ("entries" if action in {"SCAN", "SCAN_FOLDER"}
                    else "quarantine_items" if action == "LIST_QUARANTINE"
                    else "purge_results" if action == "PURGE" else None)
        chunks: list[list[dict]] = []
        if item_key is None:
            chunks = [[]]
        else:
            remaining = list(result[item_key])
            while remaining:
                candidate = remaining[:20]
                probe = {
                    **result,
                    "batch_index": 999,
                    "batch_count": 1000,
                    item_key: candidate,
                    "volumes": result["volumes"] if not chunks else [],
                    "scanned_paths": result["scanned_paths"] if not chunks else [],
                }
                while (len(candidate) > 1
                       and len(json.dumps(probe, separators=(",", ":")).encode("utf-8")) > 48 * 1024):
                    candidate = candidate[:-1]
                    probe[item_key] = candidate
                if len(json.dumps(probe, separators=(",", ":")).encode("utf-8")) > 48 * 1024:
                    logger.error("Storage result contains an item too large for the protocol frame")
                    result["status"] = "FAILED"
                    result["result_code"] = "storage_result_too_large"
                    result[item_key] = []
                    chunks = [[]]
                    break
                chunks.append(candidate)
                remaining = remaining[len(candidate):]
            if not chunks:
                chunks = [[]]

        batch_count = len(chunks)
        if batch_count > 1000 and item_key is not None:
            logger.error("Storage result exceeds the maximum number of protocol batches")
            result["status"] = "FAILED"
            result["result_code"] = "storage_result_too_large"
            result[item_key] = []
            chunks = [[]]
            batch_count = 1
        for batch_index, chunk in enumerate(chunks):
            batch_payload = {
                **result,
                "batch_index": batch_index,
                "batch_count": batch_count,
                "volumes": result["volumes"] if batch_index == 0 else [],
                "entries": chunk if item_key == "entries" else [],
                "quarantine_items": chunk if item_key == "quarantine_items" else [],
                "purge_results": chunk if item_key == "purge_results" else [],
            }
            if action in {"SCAN", "SCAN_FOLDER"}:
                batch_payload["scanned_paths"] = (
                    result["scanned_paths"] if batch_index == 0 else [])
            else:
                batch_payload.pop("scanned_paths", None)
            ack = await self._send_session_event(
                ws, "client.storage.result", batch_payload, pending, send_lock)
            if not ack.get("accepted"):
                logger.warning("Storage result was rejected by server (%s)",
                               ack.get("reason", "unknown"))
                return

    async def _run_screenshot_request(self, payload: dict, ws, pending, send_lock):
        logger = logging.getLogger("labguard_client")
        capture_id = None
        try:
            if not isinstance(payload, dict) or set(payload) != {"capture_id", "expires_at"}:
                raise ValueError("invalid_request")
            capture_id = UUID(payload["capture_id"])
            expires = datetime.fromisoformat(payload["expires_at"].replace("Z", "+00:00"))
            if expires.tzinfo is None or expires.astimezone(UTC) <= datetime.now(UTC):
                raise ValueError("request_expired")
            if expires.astimezone(UTC) > datetime.now(UTC) + timedelta(minutes=3):
                raise ValueError("request_expiry_invalid")
            content = await asyncio.to_thread(capture_screenshot, capture_id)
            chunk_size = 32 * 1024
            chunks = [content[index:index + chunk_size] for index in range(0, len(content), chunk_size)]
            for index, chunk in enumerate(chunks):
                result = await self._send_session_event(ws, "client.screenshot.chunk", {
                    "capture_id": str(capture_id), "chunk_index": index,
                    "chunk_count": len(chunks), "data": base64.b64encode(chunk).decode("ascii")},
                    pending, send_lock)
                if not result.get("accepted"):
                    logger.warning("Screenshot chunk rejected (%s)", result.get("reason", "unknown"))
                    return
            logger.info("Screenshot capture %s uploaded", capture_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            candidate = str(exc)
            code = candidate if re.fullmatch(r"[a-z0-9_:-]{1,64}", candidate) else "capture_internal_error"
            # Keep the dashboard error code generic, while retaining a traceback in
            # the protected local service log so unexpected Windows API failures
            # can be diagnosed without exposing exception text to the UI.
            logger.exception("Screenshot capture failed (%s; exception=%s)", code, type(exc).__name__)
            if capture_id is not None:
                try:
                    await self._send_session_event(ws, "client.screenshot.failed",
                        {"capture_id": str(capture_id), "error_code": code}, pending, send_lock)
                except Exception:
                    pass

    async def _rdp_lease_cleanup_loop(self, stop: asyncio.Event):
        logger = logging.getLogger("labguard_client")
        while not stop.is_set():
            try:
                await asyncio.to_thread(cleanup_expired_rdp_access)
            except Exception as exc:
                logger.warning("Temporary RDP access cleanup failed (%s)", type(exc).__name__)
            if await self._wait_or_stop(stop, 30):
                break

    async def _wait_or_stop(self, stop: asyncio.Event, delay: float) -> bool:
        try:
            await asyncio.wait_for(stop.wait(), timeout=max(0.0, delay))
            return True
        except TimeoutError:
            return stop.is_set()

    async def _operation_or_stop(self, operation, stop: asyncio.Event):
        task = asyncio.create_task(operation)
        stopped = asyncio.create_task(stop.wait())
        done, _ = await asyncio.wait((task, stopped), return_when=asyncio.FIRST_COMPLETED)
        if stopped in done:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            return None
        stopped.cancel()
        await asyncio.gather(stopped, return_exceptions=True)
        return await task

    async def run_forever(self, stop: asyncio.Event | None = None):
        stop = stop or asyncio.Event()
        process_lock = IdentityProcessLock.for_state_file(self.identity.state_file)
        if process_lock:
            process_lock.acquire()
        logger = logging.getLogger("labguard_client")
        logger.info("Agent starting")
        attempt = 0
        rdp_cleanup_task = asyncio.create_task(self._rdp_lease_cleanup_loop(stop))
        try:
            while not stop.is_set():
                try:
                    ws = await self._operation_or_stop(self.connect_once(), stop)
                    if ws is None:
                        break
                    async with ws:
                        logger.info("Authenticated server connection established")
                        attempt = 0
                        await self._run_connected_session(ws, stop)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if stop.is_set():
                        break
                    category = "Authentication/connection failure" if isinstance(exc, RuntimeError) else "Unexpected agent exception"
                    logger.warning("%s (%s); reconnecting", category, type(exc).__name__)
                    cap = min(60.0, 1.0 * (2 ** min(attempt, 6)))
                    delay = random.uniform(0.0, cap)
                    logger.info("Reconnect attempt %d scheduled in %.1f seconds", attempt + 1, delay)
                    attempt += 1
                    if await self._wait_or_stop(stop, delay):
                        break
        finally:
            rdp_cleanup_task.cancel()
            await asyncio.gather(rdp_cleanup_task, return_exceptions=True)
            try:
                await asyncio.to_thread(cleanup_expired_rdp_access, force=True)
            except Exception as exc:
                logger.warning("Temporary RDP access shutdown cleanup failed (%s)", type(exc).__name__)
            if process_lock:
                process_lock.release()
            logger.info("Agent stopped")

