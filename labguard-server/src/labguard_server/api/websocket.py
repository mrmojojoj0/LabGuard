import asyncio
import json
import logging
import random
import time
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from labguard_server.core.models import DeviceProcessRequest, now_utc
from labguard_server.core.services import audit, claim_device_ticket, record_agent_event
from labguard_server.core.schemas import (TelemetrySnapshotIn, LiveNetworkInterfacesResultIn,
                                     DeviceShutdownResultIn, DeviceRestartResultIn,
                                     DeviceLockResultIn,
                                     DeviceUnlockResultIn,
                                     StorageOperationResultIn, StorageDownloadChunkIn,
                                     StorageDownloadCompleteIn, StorageDownloadFailedIn,
                                     StorageFolderDownloadStartIn, StorageFolderDownloadChunkIn,
                                     StorageFolderDownloadCompleteIn)
from labguard_server.features.telemetry.service import (clear_live_telemetry, consume_rejected_telemetry_sequence,
    consume_live_report_sequence, record_telemetry)
from labguard_server.core.schemas import SoftwareInventoryBatchIn
from labguard_server.core.schemas import SoftwareDiscoveryResultIn
from labguard_server.features.software.live_inventory import accept_batch, clear_device as clear_live_software
from labguard_server.features.software.discovery import WingetDiscoveryError
from labguard_server.core.schemas import SoftwareJobEventIn
from labguard_server.core.schemas import GuiObservationIn, GuiActionResultIn
from labguard_server.features.software.jobs import (dispatch_pending_software_jobs, record_software_job_event,
                                           software_job_allows_inventory)
from labguard_server.features.software.gui_interactions import (
    gui_log_json,
    handle_observation as handle_gui_observation,
    record_action_result as record_gui_action_result,
)
from labguard_server.features.remote_access.access import record_rdp_access_result
from labguard_server.core.schemas import RdpAccessResultIn
from labguard_server.features.processes.management import record_process_result
from labguard_server.core.schemas import ProcessResultIn
from labguard_server.core.schemas import PeripheralSnapshotIn
from labguard_server.features.peripherals.activity import (clear_live_peripherals,
    record_peripheral_snapshot)
from labguard_server.core.schemas import ScreenshotChunkIn, ScreenshotCaptureFailedIn
from labguard_server.core.schemas import FileDeliveryResultIn
from labguard_server.features.files.deliveries import dispatch_pending_deliveries, record_delivery_result
from labguard_server.core.schemas import ExamBrowserScanIn
from labguard_server.features.screenshots.service import receive_chunk, fail_capture
from labguard_server.features.screenshots.streaming import (
    MAX_SCREEN_FRAME_BYTES,
    SCREEN_STREAM_HEADER_BYTES,
    accept_device_offer,
    audit_screen_stream_end,
    close_screen_stream_connections,
    end_screen_stream,
    publish_screen_frame,
)
from labguard_server.features.remote_desktop.sessions import (
    RemoteDesktopSession,
    _clipboard_rate_allowed,
    _cursor_update_rate_allowed,
    _valid_clipboard_update,
    _valid_cursor_update,
    accept_remote_desktop_device_offer,
    close_remote_desktop_connections,
    publish_remote_desktop_frame,
)
from labguard_server.features.storage.downloads import (
    complete_storage_download,
    disconnect_storage_downloads,
    fail_storage_download,
    receive_storage_download_chunk,
    complete_storage_folder_download,
    fail_storage_folder_download,
    receive_storage_folder_download_chunk,
    start_storage_folder_download,
)
from labguard_server.core.schemas import WfpEventBatchIn
from labguard_server.features.network.wfp import record_wfp_batch
from labguard_server.features.exams.management import record_browser_scan, dispatch_exam_capture
from labguard_server.features.terminal.schemas import TerminalClientEvent
from labguard_server.features.terminal.sessions import (
    active_sessions as terminal_sessions,
    mark_device_sessions_disconnected,
    record_agent_event as record_terminal_agent_event,
)

router = APIRouter(prefix="/api/v1")
gui_interaction_logger = logging.getLogger("labguard_server.gui_interactions")
MAX_FRAME_BYTES = 768 * 1024
TRANSIENT_GUI_DECISION_TTL = 300
SOFTWARE_DISCOVERY_TIMEOUT_SECONDS = 70


def store_transient_gui_decision(application, request_id: UUID, decision: dict) -> None:
    now = time.monotonic()
    entries = application.state.transient_gui_decisions
    for key, (expires_at, _) in list(entries.items()):
        if expires_at <= now:
            entries.pop(key, None)
    entries[str(request_id)] = (now + TRANSIENT_GUI_DECISION_TTL, decision)


def get_transient_gui_decision(application, request_id: str) -> dict | None:
    entry = application.state.transient_gui_decisions.get(request_id)
    if entry is None:
        return None
    expires_at, decision = entry
    if expires_at <= time.monotonic():
        application.state.transient_gui_decisions.pop(request_id, None)
        return None
    return decision


def clear_transient_gui_decision(application, request_id: UUID | str) -> None:
    application.state.transient_gui_decisions.pop(str(request_id), None)


async def transient_gui_decision_monitor(application) -> None:
    while True:
        await asyncio.sleep(30)
        now = time.monotonic()
        entries = application.state.transient_gui_decisions
        for key, (expires_at, _) in list(entries.items()):
            if expires_at <= now:
                entries.pop(key, None)


class ClientEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    protocol: str = Field(pattern=r"^labguard\.agent$")
    schema_version: int = Field(ge=1, le=1)
    event_id: UUID
    device_id: UUID
    sequence: int = Field(ge=1)
    sent_at: str = Field(min_length=20, max_length=40)
    type: str = Field(max_length=40)
    payload: dict


def _claim_ticket(websocket: WebSocket, token: str) -> UUID | None:
    factory = websocket.app.state.session_factory
    with factory() as db:
        return claim_device_ticket(db, token)


def _record(device_id: UUID, sequence: int, event_type: str, websocket: WebSocket, agent_version: str | None = None):
    with websocket.app.state.session_factory() as db:
        from labguard_server.core.models import DeviceStatus
        previous = db.get(DeviceStatus, device_id)
        previous_state = previous.agent_state if previous else None
        received_at = record_agent_event(db, device_id, sequence, event_type, agent_version)
        current = db.get(DeviceStatus, device_id)
        if current is not None and current.agent_state != previous_state:
            websocket.app.state.admin_events.publish({"type": "device.status", "device_id": str(device_id),
                "agent_state": current.agent_state, "changed_at": current.changed_at.isoformat()})
        return received_at


def _software_job_allows_inventory(factory, device_id, job_id):
    with factory() as db:
        return software_job_allows_inventory(db, device_id, job_id)


def _persist_software_job_event(factory, device_id, sequence, event_type, payload):
    with factory() as db:
        return record_software_job_event(db, device_id, sequence, event_type, payload)


def _persist_rdp_result(factory, device_id, sequence, payload):
    with factory() as db:
        return record_rdp_access_result(db, device_id, sequence, payload)


def _audit_remote_desktop_end(factory, session: RemoteDesktopSession, reason: str) -> None:
    with factory() as db:
        audit(
            db,
            session.administrator_id,
            "device.remote_desktop.stopped",
            "device",
            str(session.device_id),
            {"session_id": str(session.id), "reason": reason},
        )
        db.commit()


async def _close_remote_desktop_for_disconnect(application, device_id, reason: str) -> None:
    session = application.state.remote_desktop_sessions.pop(device_id, None)
    if session is None:
        return
    await close_remote_desktop_connections(session)
    await asyncio.to_thread(
        _audit_remote_desktop_end,
        application.state.session_factory,
        session,
        reason,
    )


def _persist_process_result(factory, device_id, sequence, payload):
    with factory() as db:
        return record_process_result(db, device_id, sequence, payload)


def _persist_exam_browser_scan(factory, device_id, sequence, payload):
    with factory() as db:
        record_agent_event(db, device_id, sequence, "client.exam.browser_scan")
        return record_browser_scan(db, device_id, payload)


def _persist_wfp_batch(factory, device_id, sequence, payload):
    with factory() as db:
        return record_wfp_batch(db, device_id, sequence, payload)


def _persist_screenshot_event(factory, settings, device_id, sequence, event_type, payload):
    with factory() as db:
        record_agent_event(db, device_id, sequence, event_type)
        if event_type == "client.screenshot.chunk":
            return receive_chunk(db, settings, device_id, payload)
        return fail_capture(db, device_id, payload.capture_id, payload.error_code)


def _consume_invalid_telemetry(factory, device_id, sequence):
    with factory() as db:
        consume_rejected_telemetry_sequence(db, device_id, sequence)


def _consume_live_report_sequence(factory, device_id, sequence):
    with factory() as db:
        consume_live_report_sequence(db, device_id, sequence)


def _parse(text: str) -> ClientEnvelope:
    if len(text.encode("utf-8")) > MAX_FRAME_BYTES:
        raise ValueError("frame_too_large")
    try:
        value = json.loads(text)
        return ClientEnvelope.model_validate(value)
    except (json.JSONDecodeError, ValidationError) as exc:
        raise ValueError("invalid_frame") from exc


async def _receive(websocket: WebSocket) -> ClientEnvelope:
    raw = await websocket.receive_text()
    return _parse(raw)


async def _send(websocket: WebSocket, device_id: UUID, event_type: str, payload: dict):
    message = {"protocol": "labguard.agent", "schema_version": 1, "event_id": str(uuid4()),
               "device_id": str(device_id), "sequence": 0, "sent_at": now_utc().isoformat(),
               "type": event_type, "payload": payload}
    lock = websocket.app.state.active_device_send_locks.get(device_id)
    if lock is None:
        await websocket.send_json(message)
    else:
        async with lock:
            await websocket.send_json(message)


async def request_software_inventory_refresh(application, device_id: UUID, request_id: UUID) -> bool:
    websocket = application.state.active_devices.get(device_id)
    if websocket is None:
        return False
    try:
        await _send(websocket, device_id, "server.software_inventory.refresh", {"request_id": str(request_id)})
        return True
    except (RuntimeError, WebSocketDisconnect):
        return False


async def _request_software_discovery_from_device(application, selected_device_id: UUID,
                                                  operation: str, params: dict) -> dict:
    active = application.state.active_devices
    websocket = active.get(selected_device_id)
    if websocket is None:
        raise WingetDiscoveryError(
            "winget_client_offline", "The selected Windows client is no longer online")

    request_id = uuid4()
    future = asyncio.get_running_loop().create_future()
    pending = application.state.software_discovery_requests
    pending[str(request_id)] = {"device_id": selected_device_id, "future": future}
    try:
        await _send(websocket, selected_device_id, "server.software.discovery.request", {
            "request_id": str(request_id), "operation": operation, **params,
        })
        result = await asyncio.wait_for(future, timeout=SOFTWARE_DISCOVERY_TIMEOUT_SECONDS)
    except asyncio.TimeoutError as exc:
        raise WingetDiscoveryError(
            "winget_timeout", "The Windows client did not finish WinGet discovery in time") from exc
    except (RuntimeError, WebSocketDisconnect) as exc:
        raise WingetDiscoveryError(
            "winget_client_unavailable", "The Windows client disconnected before WinGet discovery completed") from exc
    finally:
        pending.pop(str(request_id), None)
        if not future.done():
            future.cancel()

    if result.get("error_code"):
        code = result["error_code"]
        messages = {
            "winget_unavailable": "WinGet is not available to the selected Windows client.",
            "winget_timeout": "WinGet did not respond before the discovery timeout.",
            "winget_execution_failed": "WinGet could not be started by the selected Windows client.",
            "winget_output_too_large": "WinGet returned output that exceeded the safe response limit.",
            "winget_command_failed": "WinGet reported a discovery command failure.",
        }
        diagnostic = " ".join(result.get("output", "").split())[:512]
        message = messages[code]
        if code == "winget_command_failed":
            diagnostic = diagnostic or (
                "No diagnostic output was received from the client; update and restart the client agent."
            )
            message = f"{message} Details: {diagnostic}"
        raise WingetDiscoveryError(code, message)
    return result


async def request_software_discovery(application, operation: str, params: dict,
                                     device_id: UUID | None = None) -> tuple[UUID, dict]:
    active = application.state.active_devices
    if device_id is not None:
        if device_id not in active:
            raise WingetDiscoveryError(
                "winget_client_offline", "The selected Windows client is not online")
        candidates = [device_id]
    else:
        online_devices = list(active)
        if not online_devices:
            raise WingetDiscoveryError(
                "winget_client_unavailable", "No online Windows client is available for WinGet discovery")
        candidates = random.sample(online_devices, len(online_devices))

    last_unavailable: WingetDiscoveryError | None = None
    for selected_device_id in candidates:
        try:
            result = await _request_software_discovery_from_device(
                application, selected_device_id, operation, params)
        except WingetDiscoveryError as exc:
            if device_id is not None or exc.code not in {
                    "winget_unavailable", "winget_client_offline", "winget_client_unavailable"}:
                raise
            last_unavailable = exc
            continue
        return selected_device_id, result
    if last_unavailable is not None:
        raise last_unavailable
    raise WingetDiscoveryError(
        "winget_client_unavailable", "No online Windows client can run WinGet discovery")


async def send_software_job_offer(application, device_id: UUID, payload: dict) -> bool:
    websocket = application.state.active_devices.get(device_id)
    if websocket is None:
        return False
    try:
        await _send(websocket, device_id, "server.software_job.offer", payload)
        return True
    except (RuntimeError, WebSocketDisconnect):
        return False


async def send_software_job_cancel(application, device_id: UUID, job_id: UUID) -> bool:
    websocket = application.state.active_devices.get(device_id)
    if websocket is None:
        return False
    try:
        await _send(websocket, device_id, "server.software_job.cancel", {
            "job_id": str(job_id),
        })
        return True
    except (RuntimeError, WebSocketDisconnect):
        return False


async def send_gui_action(application, device_id: UUID, payload: dict) -> bool:
    websocket = application.state.active_devices.get(device_id)
    if websocket is None:
        return False
    try:
        await _send(websocket, device_id, "server.gui.action", payload)
        gui_interaction_logger.info(
            "GUI action sent device_id=%s content=%s",
            device_id, gui_log_json(payload),
        )
        return True
    except (RuntimeError, WebSocketDisconnect):
        return False


async def dispatch_pending_gui_actions(application, device_id: UUID) -> None:
    from labguard_server.features.software.gui_interactions import pending_actions_for_device

    with application.state.session_factory() as db:
        actions = pending_actions_for_device(db, device_id)
    for action in actions:
        if not await send_gui_action(application, device_id, action):
            return


async def send_rdp_access_request(application, device_id: UUID, payload: dict) -> bool:
    websocket = application.state.active_devices.get(device_id)
    if websocket is None:
        return False
    try:
        await _send(websocket, device_id, "server.rdp.access.request", payload)
        return True
    except (RuntimeError, WebSocketDisconnect):
        return False


async def send_process_request(application, device_id: UUID, payload: dict) -> bool:
    websocket = application.state.active_devices.get(device_id)
    if websocket is None:
        return False
    try:
        await _send(websocket, device_id, "server.process.request", payload)
        return True
    except (RuntimeError, WebSocketDisconnect):
        return False


async def send_live_network_interfaces_request(application, device_id: UUID, request_id: UUID) -> bool:
    websocket = application.state.active_devices.get(device_id)
    if websocket is None:
        return False
    try:
        await _send(websocket, device_id, "server.network.interfaces.request", {"request_id": str(request_id)})
        return True
    except (RuntimeError, WebSocketDisconnect):
        return False


async def send_storage_request(application, device_id: UUID, payload: dict) -> bool:
    websocket = application.state.active_devices.get(device_id)
    if websocket is None:
        return False
    try:
        await _send(websocket, device_id, "server.storage.request", payload)
        return True
    except (RuntimeError, WebSocketDisconnect):
        return False


def resolve_storage_request(application, device_id: UUID,
                            result: StorageOperationResultIn) -> bool:
    pending = application.state.storage_requests.get(str(result.request_id))
    if (pending is None or pending["device_id"] != str(device_id)
            or pending["action"] != result.action):
        return False
    if pending["batch_count"] is not None and pending["batch_count"] != result.batch_count:
        return False
    if result.batch_index != 0 and (result.volumes or result.scanned_paths):
        return False
    pending["batch_count"] = result.batch_count
    index = result.batch_index
    batch_value = result.model_dump(mode="json")
    previous = pending["batches"].get(index)
    if previous is not None and previous != batch_value:
        return False
    pending["batches"][index] = batch_value
    if len(pending["batches"]) == result.batch_count and not pending["future"].done():
        batches = [pending["batches"].get(batch_index) for batch_index in range(result.batch_count)]
        if any(batch is None for batch in batches):
            return False
        combined = dict(batches[0])
        invariant_fields = (
            "request_id", "action", "status", "result_code", "collected_at",
            "quarantine_id", "original_path", "size_bytes", "kind", "quarantined_at",
            "truncated", "partial", "scan_approach", "duration_ms",
        )
        if any(any(batch[field] != combined[field] for field in invariant_fields)
               for batch in batches[1:]):
            return False
        combined["entries"] = [
            item for batch in batches for item in (batch or {}).get("entries", [])
        ]
        combined["quarantine_items"] = [
            item for batch in batches for item in (batch or {}).get("quarantine_items", [])
        ]
        combined["purge_results"] = [
            item for batch in batches for item in (batch or {}).get("purge_results", [])
        ]
        if (len(combined["entries"]) > 20_000
                or len(combined["quarantine_items"]) > 1024
                or len(combined["purge_results"]) > 1024):
            return False
        if len({item["path"] for item in combined["entries"]}) != len(combined["entries"]):
            return False
        if len({item["quarantine_id"] for item in combined["quarantine_items"]}) != len(
                combined["quarantine_items"]):
            return False
        if len({item["quarantine_id"] for item in combined["purge_results"]}) != len(
                combined["purge_results"]):
            return False
        pending["future"].set_result(combined)
    return True


async def send_device_shutdown_request(application, device_id: UUID, request_id: UUID) -> bool:
    websocket = application.state.active_devices.get(device_id)
    if websocket is None:
        return False
    try:
        await _send(websocket, device_id, "server.device.shutdown.request", {
            "request_id": str(request_id), "delay_seconds": 60,
        })
        return True
    except (RuntimeError, WebSocketDisconnect):
        return False


def resolve_device_shutdown_request(application, device_id: UUID,
                                    result: DeviceShutdownResultIn) -> bool:
    pending = application.state.device_shutdown_requests.get(str(result.request_id))
    if pending is None or pending["device_id"] != str(device_id):
        return False
    future = pending["future"]
    if not future.done():
        future.set_result({
            "request_id": str(result.request_id),
            "device_id": str(device_id),
            "status": result.status,
            "scheduled_for": (pending["scheduled_for"].isoformat()
                              if result.status == "ACCEPTED" else None),
            "error_code": result.error_code,
        })
    return True


async def send_device_restart_request(application, device_id: UUID, request_id: UUID) -> bool:
    websocket = application.state.active_devices.get(device_id)
    if websocket is None:
        return False
    try:
        await _send(websocket, device_id, "server.device.restart.request", {
            "request_id": str(request_id), "delay_seconds": 60,
        })
        return True
    except (RuntimeError, WebSocketDisconnect):
        return False


def resolve_device_restart_request(application, device_id: UUID,
                                   result: DeviceRestartResultIn) -> bool:
    pending = application.state.device_restart_requests.get(str(result.request_id))
    if pending is None or pending["device_id"] != str(device_id):
        return False
    future = pending["future"]
    if not future.done():
        future.set_result({
            "request_id": str(result.request_id),
            "device_id": str(device_id),
            "status": result.status,
            "scheduled_for": (pending["scheduled_for"].isoformat()
                              if result.status == "ACCEPTED" else None),
            "error_code": result.error_code,
        })
    return True


async def send_device_lock_request(application, device_id: UUID, request_id: UUID) -> bool:
    websocket = application.state.active_devices.get(device_id)
    if websocket is None:
        return False
    try:
        await _send(websocket, device_id, "server.device.lock.request", {
            "request_id": str(request_id),
        })
        return True
    except (RuntimeError, WebSocketDisconnect):
        return False


def resolve_device_lock_request(application, device_id: UUID,
                                result: DeviceLockResultIn) -> bool:
    pending = application.state.device_lock_requests.get(str(result.request_id))
    if pending is None or pending["device_id"] != str(device_id):
        return False
    future = pending["future"]
    if not future.done():
        future.set_result({
            "request_id": str(result.request_id),
            "device_id": str(device_id),
            "status": result.status,
            "error_code": result.error_code,
        })
    return True


async def send_device_unlock_request(application, device_id: UUID, request_id: UUID) -> bool:
    websocket = application.state.active_devices.get(device_id)
    if websocket is None:
        return False
    try:
        await _send(websocket, device_id, "server.device.unlock.request", {
            "request_id": str(request_id),
        })
        return True
    except (RuntimeError, WebSocketDisconnect):
        return False


def resolve_device_unlock_request(application, device_id: UUID,
                                  result: DeviceUnlockResultIn) -> bool:
    pending = application.state.device_unlock_requests.get(str(result.request_id))
    if pending is None or pending["device_id"] != str(device_id):
        return False
    future = pending["future"]
    if not future.done():
        future.set_result({
            "request_id": str(result.request_id),
            "device_id": str(device_id),
            "status": result.status,
            "error_code": result.error_code,
        })
    return True


def resolve_live_network_interfaces_request(application, device_id: UUID,
                                            result: LiveNetworkInterfacesResultIn) -> bool:
    pending = application.state.live_network_interface_requests.get(str(result.request_id))
    if pending is None or pending["device_id"] != str(device_id):
        return False
    future = pending["future"]
    if not future.done():
        future.set_result({
            "device_id": str(device_id),
            "collected_at": result.collected_at.isoformat(),
            "interfaces": [item.model_dump(mode="json") for item in result.interfaces],
            "error_code": result.error_code,
        })
    return True


async def send_exam_browser_scan(application, device_id: UUID, payload: dict) -> bool:
    websocket = application.state.active_devices.get(device_id)
    if websocket is None:
        return False
    try:
        await _send(websocket, device_id, "server.exam.browser_scan", payload)
        return True
    except (RuntimeError, WebSocketDisconnect):
        return False


async def dispatch_pending_process_requests(application, device_id: UUID) -> None:
    with application.state.session_factory() as db:
        now = now_utc()
        pending = db.query(DeviceProcessRequest).filter(
            DeviceProcessRequest.device_id == device_id,
            DeviceProcessRequest.status == "PENDING",
            DeviceProcessRequest.expires_at > now,
        ).order_by(DeviceProcessRequest.created_at).all()
        items = [{"request_id": str(row.id), "operation": row.operation,
                  "target_pid": row.target_pid,
                  "target_created_at_us": row.target_created_at_us,
                  "expires_at": row.expires_at.isoformat()} for row in pending]
    for payload in items:
        if not await send_process_request(application, device_id, payload):
            break


async def send_screenshot_request(application, device_id: UUID, payload: dict) -> bool:
    websocket = application.state.active_devices.get(device_id)
    if websocket is None:
        return False
    try:
        await _send(websocket, device_id, "server.screenshot.request", payload)
        return True
    except (RuntimeError, WebSocketDisconnect):
        return False


async def send_screen_stream_command(application, device_id: UUID, payload: dict) -> bool:
    websocket = application.state.active_devices.get(device_id)
    if websocket is None:
        return False
    try:
        await _send(websocket, device_id, "server.screen_stream.command", payload)
        return True
    except (RuntimeError, WebSocketDisconnect):
        return False


async def send_remote_desktop_command(application, device_id: UUID, payload: dict) -> bool:
    websocket = application.state.active_devices.get(device_id)
    if websocket is None:
        return False
    try:
        await _send(websocket, device_id, "server.remote_desktop.command", payload)
        return True
    except (RuntimeError, WebSocketDisconnect):
        return False


async def send_terminal_command(application, device_id: UUID, payload: dict) -> bool:
    websocket = application.state.active_devices.get(device_id)
    if websocket is None:
        return False
    try:
        await _send(websocket, device_id, "server.terminal.command", payload)
        return True
    except (RuntimeError, WebSocketDisconnect):
        return False


def _audit_terminal_session_event(application, administrator_id: UUID, session_id: UUID,
                                  device_id: UUID, shell: str, execution_mode: str,
                                  event: str, status: str, identity: str | None,
                                  error_code: str | None, exit_code: int | None) -> None:
    with application.state.session_factory() as db:
        audit(db, administrator_id, f"terminal.session.{event}", "terminal_session",
              str(session_id), {
                  "device_id": str(device_id),
                  "shell": shell,
                  "execution_mode": execution_mode,
                  "status": status,
                  "identity": identity,
                  "error_code": error_code,
                  "exit_code": exit_code,
              })
        db.commit()


@router.websocket("/agent/session")
async def agent_session(websocket: WebSocket):
    authorization = websocket.headers.get("authorization", "")
    token = authorization.removeprefix("Bearer ") if authorization.startswith("Bearer ") else ""
    device_id = _claim_ticket(websocket, token) if token else None
    if device_id is None:
        await websocket.close(code=4401, reason="invalid_or_expired_ticket")
        return
    await websocket.accept()
    active = websocket.app.state.active_devices
    previous = active.get(device_id)
    if previous is not None:
        await _close_remote_desktop_for_disconnect(
            websocket.app,
            device_id,
            "agent_connection_replaced",
        )
        old_stream = end_screen_stream(
            websocket.app,
            device_id,
            reason="agent_connection_replaced",
        )
        if old_stream is not None:
            await close_screen_stream_connections(old_stream)
            await asyncio.to_thread(
                audit_screen_stream_end,
                websocket.app,
                old_stream,
                "agent_connection_replaced",
            )
        try:
            await previous.close(code=4001, reason="connection_replaced")
        except RuntimeError:
            pass
    clear_live_telemetry(websocket.app.state.live_telemetry, device_id)
    clear_live_peripherals(websocket.app.state.live_peripherals, device_id)
    clear_live_software(websocket.app.state.live_software_inventory, device_id)
    active[device_id] = websocket
    websocket.app.state.active_device_send_locks[device_id] = asyncio.Lock()
    websocket.app.state.admin_events.publish({"type": "device.connection", "device_id": str(device_id), "connected": True})
    try:
        try:
            hello = await asyncio.wait_for(_receive(websocket), timeout=10)
        except (asyncio.TimeoutError, ValueError):
            await websocket.close(code=4400, reason="hello_required")
            return
        if hello.device_id != device_id or hello.type != "client.hello":
            await websocket.close(code=4401, reason="invalid_hello")
            return
        if not isinstance(hello.payload.get("agent_version"), str) or not isinstance(hello.payload.get("boot_id"), str):
            await websocket.close(code=4400, reason="invalid_hello_payload")
            return
        try:
            _record(device_id, hello.sequence, "client.hello", websocket, hello.payload["agent_version"])
        except HTTPException:
            await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
            return
        except Exception:
            logging.getLogger("labguard_server.api.websocket").exception("Failed recording device hello")
            await websocket.close(code=1011, reason="server_error")
            return
        settings = websocket.app.state.settings
        await _send(websocket, device_id, "server.welcome", {"server_time": now_utc().isoformat(),
                    "heartbeat_interval_seconds": settings.heartbeat_interval_seconds,
                    "delayed_after_seconds": settings.delayed_after_seconds,
                    "offline_after_seconds": settings.offline_after_seconds, "protocol_version": 1})
        await _send(websocket, device_id, "server.ack", {"event_type": "client.hello", "accepted": True, "server_time": now_utc().isoformat()})
        await dispatch_pending_software_jobs(websocket.app, device_id)
        await dispatch_pending_gui_actions(websocket.app, device_id)
        await dispatch_pending_process_requests(websocket.app, device_id)
        await dispatch_pending_deliveries(websocket.app, device_id)

        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return
            if active.get(device_id) is not websocket:
                await websocket.close(code=4001, reason="connection_replaced")
                return
            binary = message.get("bytes")
            if binary is not None:
                if len(binary) > SCREEN_STREAM_HEADER_BYTES + MAX_SCREEN_FRAME_BYTES:
                    await websocket.close(code=4400, reason="screen_frame_too_large")
                    return
                if not publish_screen_frame(websocket.app, device_id, binary):
                    publish_remote_desktop_frame(websocket.app, device_id, binary)
                continue
            raw = message.get("text")
            if not isinstance(raw, str):
                await websocket.close(code=4400, reason="invalid_agent_frame")
                return
            try:
                event = _parse(raw)
            except ValueError:
                await websocket.close(code=4400, reason="invalid_or_oversized_frame")
                return
            if event.device_id != device_id:
                await websocket.close(code=4401, reason="authenticated_device_mismatch")
                return
            if active.get(device_id) is not websocket:
                await websocket.close(code=4001, reason="connection_replaced")
                return
            if event.type not in {"client.heartbeat", "client.telemetry", "client.software_inventory",
                                  "client.software.discovery.result",
                                  "client.job.accepted", "client.job.started", "client.job.progress",
                                  "client.job.completed", "client.job.failed", "client.rdp.access.result",
                                  "client.process.result", "client.network.interfaces.result", "client.peripheral.snapshot",
                                  "client.device.shutdown.result",
                                  "client.device.restart.result",
                                  "client.device.lock.result",
                                  "client.device.unlock.result",
                                  "client.exam.browser_scan",
                                  "client.gui.observation", "client.gui.action_result",
                                  "client.network.wfp", "client.screenshot.chunk", "client.screenshot.failed",
                                  "client.file.delivery.result", "client.terminal.event",
                                  "client.storage.result",
                                  "client.storage.download.chunk",
                                  "client.storage.download.complete",
                                  "client.storage.download.failed",
                                  "client.storage.folder_download.started",
                                  "client.storage.folder_download.chunk",
                                  "client.storage.folder_download.complete",
                                  "client.storage.folder_download.failed",
                                  "client.screen_stream.offer",
                                  "client.remote_desktop.offer",
                                  "client.remote_desktop.ready",
                                  "client.remote_desktop.cursor",
                                  "client.remote_desktop.clipboard",
                                  "client.remote_desktop.desktop_state",
                                  "client.remote_desktop.input.result",
                                  "client.remote_desktop.start.failed"}:
                logging.getLogger("labguard_server.api.websocket").warning(
                    "Rejected unsupported device event type=%s device_id=%s",
                    event.type, device_id,
                )
                await websocket.close(code=4400, reason="unsupported_event")
                return
            if event.type == "client.screen_stream.offer":
                payload = event.payload
                stream_id = payload.get("stream_id")
                sdp = payload.get("sdp")
                description_type = payload.get("type")
                if (
                    set(payload) != {"stream_id", "sdp", "type"}
                    or not isinstance(stream_id, str)
                    or not isinstance(sdp, str)
                    or len(sdp) > 64 * 1024
                    or description_type != "offer"
                ):
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id),
                        "accepted": False,
                        "reason": "invalid_screen_stream_offer",
                    })
                    continue
                try:
                    stream_uuid = UUID(stream_id)
                except ValueError:
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id),
                        "accepted": False,
                        "reason": "invalid_screen_stream_offer",
                    })
                    continue
                stream = websocket.app.state.screen_streams.get(device_id)
                if stream is None or stream.id != stream_uuid:
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id),
                        "accepted": False,
                        "reason": "screen_stream_not_active",
                    })
                    continue
                try:
                    await asyncio.to_thread(
                        _record, device_id, event.sequence, event.type, websocket,
                    )
                    answer = await accept_device_offer(
                        stream, sdp, description_type,
                    )
                except HTTPException:
                    await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                    return
                except Exception:
                    logging.getLogger("labguard_server.api.websocket").exception(
                        "Screen stream WebRTC negotiation failed",
                    )
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id),
                        "accepted": False,
                        "reason": "screen_stream_negotiation_failed",
                    })
                    continue
                await _send(websocket, device_id, "server.ack", {
                    "event_id": str(event.event_id),
                    "accepted": True,
                    "answer": answer,
                })
                continue
            if event.type == "client.remote_desktop.offer":
                payload = event.payload
                session_id = payload.get("session_id")
                sdp = payload.get("sdp")
                description_type = payload.get("type")
                if (
                    set(payload) != {"session_id", "sdp", "type"}
                    or not isinstance(session_id, str)
                    or not isinstance(sdp, str)
                    or len(sdp) > 64 * 1024
                    or description_type != "offer"
                ):
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id),
                        "accepted": False,
                        "reason": "invalid_remote_desktop_offer",
                    })
                    continue
                try:
                    session_uuid = UUID(session_id)
                except ValueError:
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id),
                        "accepted": False,
                        "reason": "invalid_remote_desktop_offer",
                    })
                    continue
                session = websocket.app.state.remote_desktop_sessions.get(device_id)
                if session is None or session.id != session_uuid:
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id),
                        "accepted": False,
                        "reason": "remote_desktop_not_active",
                    })
                    continue
                try:
                    await asyncio.to_thread(
                        _record, device_id, event.sequence, event.type, websocket,
                    )
                    answer = await accept_remote_desktop_device_offer(
                        session, sdp, description_type,
                    )
                except HTTPException:
                    await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                    return
                except Exception:
                    logging.getLogger("labguard_server.api.websocket").exception(
                        "Remote Desktop WebRTC negotiation failed",
                    )
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id),
                        "accepted": False,
                        "reason": "remote_desktop_negotiation_failed",
                    })
                    continue
                await _send(websocket, device_id, "server.ack", {
                    "event_id": str(event.event_id),
                    "accepted": True,
                    "answer": answer,
                })
                continue
            if event.type == "client.remote_desktop.start.failed":
                payload = event.payload
                session_id = payload.get("session_id")
                code = payload.get("code")
                allowed_codes = {
                    "remote_desktop_start_failed",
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
                if (
                    set(payload) != {"session_id", "code"}
                    or not isinstance(session_id, str)
                    or not isinstance(code, str)
                    or (
                        code not in allowed_codes
                        and not code.startswith("remote_desktop_elevation_failed_windows_")
                    )
                ):
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id),
                        "accepted": False,
                        "reason": "invalid_remote_desktop_start_failure",
                    })
                    continue
                try:
                    session_uuid = UUID(session_id)
                except ValueError:
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id),
                        "accepted": False,
                        "reason": "invalid_remote_desktop_start_failure",
                    })
                    continue
                session = websocket.app.state.remote_desktop_sessions.get(device_id)
                if session is None or session.id != session_uuid:
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id),
                        "accepted": False,
                        "reason": "remote_desktop_not_active",
                    })
                    continue
                try:
                    await asyncio.to_thread(
                        _record, device_id, event.sequence, event.type, websocket,
                    )
                except HTTPException:
                    await websocket.close(
                        code=4401,
                        reason="device_not_authorized_or_replayed",
                    )
                    return
                except Exception:
                    logging.getLogger("labguard_server.api.websocket").exception(
                        "Could not record Remote Desktop startup failure",
                    )
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id),
                        "accepted": False,
                        "reason": "remote_desktop_start_failure_record_failed",
                    })
                    continue
                session.device_offer_error = code
                session.device_offer_ready.set()
                await _send(websocket, device_id, "server.ack", {
                    "event_id": str(event.event_id),
                    "accepted": True,
                })
                continue
            if event.type in {
                "client.remote_desktop.ready",
                "client.remote_desktop.cursor",
                "client.remote_desktop.clipboard",
                "client.remote_desktop.desktop_state",
            }:
                payload = event.payload
                session_id = payload.get("session_id")
                expected_fields = {
                    "client.remote_desktop.ready": {"session_id"},
                    "client.remote_desktop.cursor": {"session_id", "state"},
                    "client.remote_desktop.clipboard": {
                        "session_id", "text_base64",
                    },
                    "client.remote_desktop.desktop_state": {
                        "session_id", "name", "error",
                    },
                }[event.type]
                if set(payload) != expected_fields or not isinstance(session_id, str):
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id),
                        "accepted": False,
                        "reason": "invalid_remote_desktop_state",
                    })
                    continue
                try:
                    session_uuid = UUID(session_id)
                except ValueError:
                    session_uuid = None
                session = websocket.app.state.remote_desktop_sessions.get(device_id)
                if (
                    session is None
                    or session.id != session_uuid
                    or session.video_transport != "mjpeg"
                ):
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id),
                        "accepted": False,
                        "reason": "remote_desktop_not_active",
                    })
                    continue

                cursor_update = None
                if event.type == "client.remote_desktop.cursor":
                    state = payload.get("state")
                    cursor_update = (
                        {"kind": "cursor", **state}
                        if isinstance(state, dict)
                        else None
                    )
                    if (
                        cursor_update is None
                        or not _valid_cursor_update(cursor_update)
                        or not _cursor_update_rate_allowed(session)
                    ):
                        await _send(websocket, device_id, "server.ack", {
                            "event_id": str(event.event_id),
                            "accepted": False,
                            "reason": "invalid_or_rate_limited_cursor_state",
                        })
                        continue
                clipboard_update = None
                if event.type == "client.remote_desktop.clipboard":
                    clipboard_update = {
                        "kind": "clipboard.changed",
                        "text_base64": payload.get("text_base64"),
                    }
                    if (
                        not session.clipboard_enabled
                        or not _valid_clipboard_update(clipboard_update)
                        or not _clipboard_rate_allowed(session)
                    ):
                        await _send(websocket, device_id, "server.ack", {
                            "event_id": str(event.event_id),
                            "accepted": False,
                            "reason": "clipboard_state_unavailable",
                        })
                        continue
                desktop_update = None
                if event.type == "client.remote_desktop.desktop_state":
                    name = payload.get("name")
                    error = payload.get("error")
                    if (
                        not isinstance(name, str)
                        or not name
                        or len(name) > 64
                        or (
                            error is not None
                            and (not isinstance(error, str) or len(error) > 64)
                        )
                    ):
                        await _send(websocket, device_id, "server.ack", {
                            "event_id": str(event.event_id),
                            "accepted": False,
                            "reason": "invalid_remote_desktop_state",
                        })
                        continue
                    desktop_update = (name, error)
                try:
                    await asyncio.to_thread(
                        _record, device_id, event.sequence, event.type, websocket,
                    )
                except HTTPException:
                    await websocket.close(
                        code=4401,
                        reason="device_not_authorized_or_replayed",
                    )
                    return
                if event.type == "client.remote_desktop.ready":
                    session.device_offer_ready.set()
                elif cursor_update is not None:
                    session.cursor_state = cursor_update
                elif clipboard_update is not None:
                    session.clipboard_payload = clipboard_update["text_base64"]
                elif desktop_update is not None:
                    (
                        session.input_desktop_name,
                        session.input_desktop_error,
                    ) = desktop_update
                await _send(websocket, device_id, "server.ack", {
                    "event_id": str(event.event_id),
                    "accepted": True,
                })
                continue
            if event.type == "client.remote_desktop.input.result":
                payload = event.payload
                session_id = payload.get("session_id")
                results = payload.get("results")
                valid_results = isinstance(results, list) and 1 <= len(results) <= 32
                if valid_results:
                    for result in results:
                        if (
                            not isinstance(result, dict)
                            or set(result) not in (
                                {"event_id", "accepted"},
                                {"event_id", "accepted", "code"},
                            )
                            or not isinstance(result.get("event_id"), str)
                            or result.get("accepted") is not False
                            or (
                                "code" in result
                                and (
                                    not isinstance(result["code"], str)
                                    or len(result["code"]) > 64
                                )
                            )
                        ):
                            valid_results = False
                            break
                        try:
                            UUID(result["event_id"])
                        except ValueError:
                            valid_results = False
                            break
                try:
                    session_uuid = UUID(session_id)
                except (TypeError, ValueError):
                    session_uuid = None
                session = websocket.app.state.remote_desktop_sessions.get(device_id)
                if (
                    set(payload) != {"session_id", "results"}
                    or not valid_results
                    or session is None
                    or session.id != session_uuid
                    or session.video_transport != "mjpeg"
                ):
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id),
                        "accepted": False,
                        "reason": "invalid_remote_desktop_input_result",
                    })
                    continue
                try:
                    await asyncio.to_thread(
                        _record, device_id, event.sequence, event.type, websocket,
                    )
                except HTTPException:
                    await websocket.close(
                        code=4401,
                        reason="device_not_authorized_or_replayed",
                    )
                    return
                session.input_results.extend(results)
                while len(session.input_results) > 256:
                    session.input_results.popleft()
                await _send(websocket, device_id, "server.ack", {
                    "event_id": str(event.event_id),
                    "accepted": True,
                })
                continue
            if event.type == "client.terminal.event":
                try:
                    terminal_event = TerminalClientEvent.model_validate(event.payload)
                except ValidationError:
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": "invalid_terminal_event",
                    })
                    continue
                try:
                    await asyncio.to_thread(_record, device_id, event.sequence, event.type, websocket)
                    accepted = await record_terminal_agent_event(
                        websocket.app, device_id, terminal_event.model_dump(mode="python"))
                except HTTPException:
                    await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                    return
                except Exception:
                    logging.getLogger("labguard_server.api.websocket").exception(
                        "Failed processing terminal event")
                    accepted = False
                if accepted and terminal_event.event in {"started", "closed", "failed"}:
                    session = terminal_sessions(websocket.app).get(terminal_event.session_id)
                    if session is not None:
                        try:
                            await asyncio.to_thread(
                                _audit_terminal_session_event,
                                websocket.app,
                                session.administrator_id,
                                session.id,
                                session.device_id,
                                session.shell,
                                session.execution_mode,
                                terminal_event.event,
                                session.status,
                                session.identity,
                                session.error_code,
                                session.exit_code,
                            )
                        except Exception:
                            logging.getLogger("labguard_server.api.websocket").exception(
                                "Failed auditing terminal session outcome")
                            if terminal_event.event == "started":
                                await session.set_status(
                                    "FAILED", error_code="terminal_audit_failed")
                                await send_terminal_command(websocket.app, device_id, {
                                    "operation": "close",
                                    "session_id": str(session.id),
                                })
                                accepted = False
                await _send(websocket, device_id, "server.ack", {
                    "event_id": str(event.event_id), "accepted": accepted,
                    "reason": None if accepted else "terminal_session_not_found_or_closed",
                })
                continue
            if event.type == "client.storage.result":
                try:
                    storage_result = StorageOperationResultIn.model_validate(event.payload)
                except ValidationError:
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": "invalid_storage_result",
                    })
                    continue
                try:
                    await asyncio.to_thread(_record, device_id, event.sequence, event.type, websocket)
                    accepted = resolve_storage_request(
                        websocket.app, device_id, storage_result)
                except HTTPException:
                    await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                    return
                except Exception:
                    logging.getLogger("labguard_server.api.websocket").exception(
                        "Failed processing storage result")
                    accepted = False
                await _send(websocket, device_id, "server.ack", {
                    "event_id": str(event.event_id), "accepted": accepted,
                    "reason": None if accepted else "storage_request_not_found_or_invalid",
                })
                continue
            if event.type in {
                    "client.storage.download.chunk",
                    "client.storage.download.complete",
                    "client.storage.download.failed"}:
                try:
                    download_payload = (
                        StorageDownloadChunkIn.model_validate(event.payload)
                        if event.type == "client.storage.download.chunk"
                        else StorageDownloadCompleteIn.model_validate(event.payload)
                        if event.type == "client.storage.download.complete"
                        else StorageDownloadFailedIn.model_validate(event.payload)
                    )
                except ValidationError:
                    try:
                        await asyncio.to_thread(_consume_invalid_telemetry,
                            websocket.app.state.session_factory, device_id, event.sequence)
                    except HTTPException:
                        await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                        return
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": "invalid_storage_download_event",
                    })
                    continue
                try:
                    await asyncio.to_thread(_record, device_id, event.sequence,
                                            event.type, websocket)
                    if event.type == "client.storage.download.chunk":
                        result = receive_storage_download_chunk(
                            websocket.app, device_id, download_payload)
                    elif event.type == "client.storage.download.complete":
                        result = complete_storage_download(
                            websocket.app, device_id, download_payload)
                    else:
                        result = fail_storage_download(
                            websocket.app, device_id, download_payload)
                except HTTPException:
                    await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                    return
                except Exception:
                    logging.getLogger("labguard_server.api.websocket").exception(
                        "Failed processing storage download event")
                    result = {"accepted": False, "reason": "storage_download_error"}
                await _send(websocket, device_id, "server.ack", {
                    "event_id": str(event.event_id), **result,
                })
                continue
            if event.type in {
                    "client.storage.folder_download.started",
                    "client.storage.folder_download.chunk",
                    "client.storage.folder_download.complete",
                    "client.storage.folder_download.failed"}:
                try:
                    folder_payload = (
                        StorageFolderDownloadStartIn.model_validate(event.payload)
                        if event.type == "client.storage.folder_download.started"
                        else StorageFolderDownloadChunkIn.model_validate(event.payload)
                        if event.type == "client.storage.folder_download.chunk"
                        else StorageFolderDownloadCompleteIn.model_validate(event.payload)
                        if event.type == "client.storage.folder_download.complete"
                        else StorageDownloadFailedIn.model_validate(event.payload)
                    )
                except ValidationError:
                    try:
                        await asyncio.to_thread(_consume_invalid_telemetry,
                            websocket.app.state.session_factory, device_id, event.sequence)
                    except HTTPException:
                        await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                        return
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": "invalid_storage_folder_download_event",
                    })
                    continue
                try:
                    await asyncio.to_thread(_record, device_id, event.sequence,
                                            event.type, websocket)
                    if event.type == "client.storage.folder_download.started":
                        result = start_storage_folder_download(
                            websocket.app, device_id, folder_payload)
                    elif event.type == "client.storage.folder_download.chunk":
                        result = await receive_storage_folder_download_chunk(
                            websocket.app, device_id, folder_payload)
                    elif event.type == "client.storage.folder_download.complete":
                        result = await complete_storage_folder_download(
                            websocket.app, device_id, folder_payload)
                    else:
                        result = fail_storage_folder_download(
                            websocket.app, device_id, folder_payload.request_id,
                            folder_payload.error_code)
                except HTTPException:
                    await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                    return
                except Exception:
                    logging.getLogger("labguard_server.api.websocket").exception(
                        "Failed processing storage folder download event")
                    result = {"accepted": False, "reason": "storage_download_error"}
                await _send(websocket, device_id, "server.ack", {
                    "event_id": str(event.event_id), **result,
                })
                continue
            if event.type == "client.file.delivery.result":
                try:
                    delivery_result = FileDeliveryResultIn.model_validate(event.payload)
                except ValidationError:
                    try:
                        await asyncio.to_thread(_consume_invalid_telemetry,
                            websocket.app.state.session_factory, device_id, event.sequence)
                    except HTTPException:
                        await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                        return
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": "invalid_file_delivery_result"})
                    continue
                try:
                    await asyncio.to_thread(_record, device_id, event.sequence, event.type, websocket)
                    with websocket.app.state.session_factory() as db:
                        accepted = record_delivery_result(db, device_id,
                                                          delivery_result.model_dump(mode="json"))
                except HTTPException:
                    await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                    return
                except Exception:
                    logging.getLogger("labguard_server.api.websocket").exception(
                        "Failed recording file delivery result")
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": "file_delivery_result_error"})
                    continue
                await _send(websocket, device_id, "server.ack", {
                    "event_id": str(event.event_id), "accepted": accepted,
                    "reason": None if accepted else "file_delivery_not_found"})
                if accepted:
                    await dispatch_pending_deliveries(websocket.app, device_id)
                    await dispatch_pending_software_jobs(websocket.app, device_id)
                continue
            if event.type == "client.telemetry":
                try:
                    payload = TelemetrySnapshotIn.model_validate(event.payload)
                except ValidationError:
                    try:
                        await asyncio.to_thread(_consume_invalid_telemetry, websocket.app.state.session_factory,
                                                device_id, event.sequence)
                    except HTTPException:
                        await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                        return
                    await _send(websocket, device_id, "server.ack", {"event_id": str(event.event_id),
                        "accepted": False, "reason": "invalid_telemetry"})
                    continue
                try:
                    await asyncio.to_thread(_consume_live_report_sequence,
                        websocket.app.state.session_factory, device_id, event.sequence)
                    received_at = record_telemetry(websocket.app.state.live_telemetry, device_id, payload)
                    reason = None
                except HTTPException:
                    await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                    return
                except Exception:
                    logging.getLogger("labguard_server.api.websocket").exception("Failed processing live device telemetry")
                    await _send(websocket, device_id, "server.ack", {"event_id": str(event.event_id),
                        "accepted": False, "reason": "telemetry_report_error"})
                    continue
                accepted = received_at is not None
                if accepted:
                    websocket.app.state.admin_events.publish({"type": "device.telemetry",
                        "device_id": str(device_id), "received_at": received_at.isoformat()})
                await _send(websocket, device_id, "server.ack", {"event_id": str(event.event_id),
                    "accepted": accepted, "server_received_at": received_at.isoformat() if accepted else None,
                    "reason": reason})
                continue
            if event.type == "client.peripheral.snapshot":
                try:
                    snapshot = PeripheralSnapshotIn.model_validate(event.payload)
                except ValidationError:
                    try:
                        await asyncio.to_thread(_consume_invalid_telemetry, websocket.app.state.session_factory,
                                                device_id, event.sequence)
                    except HTTPException:
                        await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                        return
                    await _send(websocket, device_id, "server.ack", {"event_id": str(event.event_id),
                        "accepted": False, "reason": "invalid_peripheral_snapshot"})
                    continue
                try:
                    await asyncio.to_thread(_consume_live_report_sequence,
                        websocket.app.state.session_factory, device_id, event.sequence)
                    received_at, changed = record_peripheral_snapshot(
                        websocket.app.state.live_peripherals, device_id, snapshot)
                    reason = None
                except HTTPException:
                    await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                    return
                except Exception:
                    logging.getLogger("labguard_server.api.websocket").exception(
                        "Failed processing live peripheral snapshot")
                    received_at, changed, reason = None, 0, "peripheral_report_error"
                accepted = received_at is not None
                if accepted:
                    websocket.app.state.admin_events.publish({"type": "device.peripherals",
                        "device_id": str(device_id), "changed": changed,
                        "received_at": received_at.isoformat()})
                await _send(websocket, device_id, "server.ack", {"event_id": str(event.event_id),
                    "accepted": accepted, "changed": changed,
                    "server_received_at": received_at.isoformat() if accepted else None,
                    "reason": reason})
                continue
            if event.type == "client.network.wfp":
                try:
                    batch = WfpEventBatchIn.model_validate(event.payload)
                except ValidationError:
                    try:
                        await asyncio.to_thread(_consume_invalid_telemetry, websocket.app.state.session_factory,
                                                device_id, event.sequence)
                    except HTTPException:
                        await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                        return
                    await _send(websocket, device_id, "server.ack", {"event_id": str(event.event_id),
                        "accepted": False, "reason": "invalid_wfp_batch"})
                    continue
                try:
                    accepted, result = await asyncio.to_thread(_persist_wfp_batch,
                        websocket.app.state.session_factory, device_id, event.sequence, batch)
                except HTTPException:
                    await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                    return
                except Exception:
                    logging.getLogger("labguard_server.api.websocket").exception("Failed storing WFP events")
                    accepted, result = False, "wfp_storage_error"
                if accepted:
                    websocket.app.state.admin_events.publish({"type": "device.network", "device_id": str(device_id)})
                await _send(websocket, device_id, "server.ack", {"event_id": str(event.event_id),
                    "accepted": accepted, "result": result if accepted else None,
                    "reason": None if accepted else result})
                continue
            if event.type == "client.software.discovery.result":
                try:
                    await asyncio.to_thread(_record, device_id, event.sequence,
                                            event.type, websocket)
                except HTTPException:
                    await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                    return
                try:
                    result = SoftwareDiscoveryResultIn.model_validate(event.payload)
                except ValidationError:
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": "invalid_software_discovery_result",
                    })
                    continue
                pending = websocket.app.state.software_discovery_requests.get(
                    str(result.request_id))
                accepted = bool(pending and pending["device_id"] == device_id
                                and not pending["future"].done())
                if accepted:
                    pending["future"].set_result(result.model_dump())
                await _send(websocket, device_id, "server.ack", {
                    "event_id": str(event.event_id), "accepted": accepted,
                    "reason": None if accepted else "discovery_request_not_found",
                })
                continue
            if event.type == "client.software_inventory":
                try:
                    inventory = SoftwareInventoryBatchIn.model_validate(event.payload)
                except ValidationError:
                    await _send(websocket, device_id, "server.ack", {"event_id": str(event.event_id),
                        "accepted": False, "reason": "invalid_software_inventory"})
                    continue
                manual_refresh_authorized = False
                if inventory.request_id is not None:
                    pending_refresh = websocket.app.state.software_refresh_requests.get(device_id)
                    if (pending_refresh is None
                            or pending_refresh["request_id"] != str(inventory.request_id)):
                        await _send(websocket, device_id, "server.ack", {
                            "event_id": str(event.event_id), "accepted": False,
                            "reason": "invalid_refresh_request"})
                        continue
                    manual_refresh_authorized = True
                job_refresh_authorized = False
                if inventory.job_id is not None:
                    job_refresh_authorized = await asyncio.to_thread(
                        _software_job_allows_inventory, websocket.app.state.session_factory,
                        device_id, inventory.job_id)
                    if not job_refresh_authorized:
                        await _send(websocket, device_id, "server.ack", {
                            "event_id": str(event.event_id), "accepted": False,
                            "reason": "invalid_job_inventory_request"})
                        continue
                try:
                    await asyncio.to_thread(_record, device_id, event.sequence,
                                            "client.software_inventory", websocket)
                    result, completed = await asyncio.to_thread(accept_batch,
                        websocket.app.state.live_software_inventory, device_id, inventory)
                except HTTPException:
                    await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                    return
                except Exception:
                    logging.getLogger("labguard_server.api.websocket").exception("Failed processing live software inventory")
                    result, completed = {"accepted": False, "reason": "inventory_processing_error"}, False
                if completed:
                    if inventory.request_id is not None:
                        pending_refresh = websocket.app.state.software_refresh_requests.get(device_id)
                        if pending_refresh and pending_refresh["request_id"] == str(inventory.request_id):
                            websocket.app.state.software_refresh_requests.pop(device_id, None)
                    websocket.app.state.admin_events.publish({"type": "software.inventory",
                        "device_id": str(device_id), "status": result.get("status"),
                        "completed_at": now_utc().isoformat()})
                await _send(websocket, device_id, "server.ack", {"event_id": str(event.event_id), **result})
                continue
            if event.type == "client.gui.observation":
                try:
                    observation = GuiObservationIn.model_validate(event.payload)
                except ValidationError:
                    try:
                        await asyncio.to_thread(_consume_invalid_telemetry,
                            websocket.app.state.session_factory, device_id, event.sequence)
                    except HTTPException:
                        await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                        return
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": "invalid_gui_observation"})
                    continue
                try:
                    await asyncio.to_thread(_record, device_id, event.sequence, event.type, websocket)
                except HTTPException:
                    await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                    return
                except Exception:
                    logging.getLogger("labguard_server.api.websocket").exception(
                        "Failed recording GUI interaction observation")
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": "gui_observation_storage_error"})
                    continue
                try:
                    def resolve_observation():
                        with websocket.app.state.session_factory() as db:
                            return handle_gui_observation(db, device_id, observation)
                    gui_action = await asyncio.to_thread(resolve_observation)
                    interaction = gui_action.get("interaction")
                    if (gui_action.get("kind") == "DECISION"
                            and isinstance(interaction, dict)
                            and interaction.get("transient_input") is True):
                        request_id = gui_action.get("request_id")
                        transient_decision = (
                            get_transient_gui_decision(websocket.app, request_id)
                            if isinstance(request_id, str) else None
                        )
                        if transient_decision is not None:
                            gui_action["interaction"] = transient_decision
                        else:
                            from labguard_server.features.software.gui_interactions import reset_transient_decision
                            if isinstance(request_id, str):
                                with websocket.app.state.session_factory() as db:
                                    reset_transient_decision(db, UUID(request_id))
                            gui_action = {"kind": "MANUAL", "request_id": request_id,
                                          "fingerprint": gui_action.get("fingerprint")}
                    if gui_action.get("kind") == "MANUAL":
                        websocket.app.state.admin_events.publish({
                            "type": "gui.interaction.request",
                            "device_id": str(device_id),
                            "job_id": str(observation.job_id),
                            "request_id": gui_action.get("request_id"),
                        })
                    response_payload = {
                        "event_id": str(event.event_id), "accepted": True,
                        "gui_action": gui_action}
                    await _send(websocket, device_id, "server.ack", response_payload)
                    gui_interaction_logger.info(
                        "GUI observation response sent device_id=%s job_id=%s capture_id=%s content=%s",
                        device_id, observation.job_id, observation.capture_id,
                        gui_log_json(response_payload),
                    )
                except HTTPException as exc:
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": exc.detail.get("code", "gui_observation_rejected")
                        if isinstance(exc.detail, dict) else "gui_observation_rejected"})
                except Exception:
                    logging.getLogger("labguard_server.api.websocket").exception(
                        "Failed processing GUI interaction observation")
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": "gui_observation_processing_error"})
                continue
            if event.type == "client.gui.action_result":
                try:
                    action_result = GuiActionResultIn.model_validate(event.payload)
                except ValidationError:
                    try:
                        await asyncio.to_thread(_consume_invalid_telemetry,
                            websocket.app.state.session_factory, device_id, event.sequence)
                    except HTTPException:
                        await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                        return
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": "invalid_gui_action_result"})
                    continue
                try:
                    await asyncio.to_thread(_record, device_id, event.sequence, event.type, websocket)
                except HTTPException:
                    await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                    return
                try:
                    def resolve_action_result():
                        with websocket.app.state.session_factory() as db:
                            return record_gui_action_result(db, device_id, action_result)
                    result = await asyncio.to_thread(resolve_action_result)
                    if result.get("accepted") and action_result.request_id is not None:
                        clear_transient_gui_decision(websocket.app, action_result.request_id)
                    if result.get("accepted") and result.get("validated"):
                        websocket.app.state.admin_events.publish({
                            "type": "gui.interaction.validated",
                            "device_id": str(device_id),
                            "job_id": str(action_result.job_id),
                            "fingerprint": action_result.fingerprint,
                        })
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), **result})
                except Exception:
                    logging.getLogger("labguard_server.api.websocket").exception(
                        "Failed processing GUI interaction result")
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": "gui_action_result_processing_error"})
                continue
            if event.type.startswith("client.job."):
                try:
                    job_event = SoftwareJobEventIn.model_validate(event.payload)
                except ValidationError:
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False, "reason": "invalid_job_event"})
                    continue
                try:
                    result, terminal = await asyncio.to_thread(
                        _persist_software_job_event, websocket.app.state.session_factory,
                        device_id, event.sequence, event.type, job_event)
                except HTTPException:
                    await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                    return
                except Exception:
                    logging.getLogger("labguard_server.api.websocket").exception("Failed storing software job event")
                    result, terminal = {"accepted": False, "reason": "job_storage_error"}, False
                if result.get("accepted"):
                    websocket.app.state.admin_events.publish({"type": "software.job",
                        "job_id": str(job_event.job_id), "device_id": str(device_id),
                        "status": result.get("status")})
                await _send(websocket, device_id, "server.ack", {
                    "event_id": str(event.event_id), **result})
                continue
            if event.type == "client.rdp.access.result":
                try:
                    rdp_result = RdpAccessResultIn.model_validate(event.payload)
                except ValidationError:
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": "invalid_rdp_access_result"})
                    continue
                try:
                    result = await asyncio.to_thread(_persist_rdp_result,
                        websocket.app.state.session_factory, device_id, event.sequence, rdp_result)
                except HTTPException:
                    await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                    return
                except Exception:
                    logging.getLogger("labguard_server.api.websocket").exception("Failed storing RDP access result")
                    result = {"accepted": False, "reason": "rdp_access_storage_error"}
                if result.get("accepted"):
                    websocket.app.state.admin_events.publish({"type": "rdp.access",
                        "request_id": result["request_id"], "device_id": str(device_id),
                        "status": result["status"]})
                await _send(websocket, device_id, "server.ack", {
                    "event_id": str(event.event_id), **result})
                continue
            if event.type == "client.process.result":
                try:
                    process_result = ProcessResultIn.model_validate(event.payload)
                except ValidationError:
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": "invalid_process_result"})
                    continue
                try:
                    result = await asyncio.to_thread(_persist_process_result,
                        websocket.app.state.session_factory, device_id, event.sequence, process_result)
                except HTTPException:
                    await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                    return
                except Exception:
                    logging.getLogger("labguard_server.api.websocket").exception("Failed storing process operation result")
                    result = {"accepted": False, "reason": "process_result_storage_error"}
                if result.get("accepted"):
                    websocket.app.state.admin_events.publish({"type": "device.process", "device_id": str(device_id),
                        "request_id": str(process_result.request_id), "status": result.get("status")})
                await _send(websocket, device_id, "server.ack", {
                    "event_id": str(event.event_id), **result})
                continue
            if event.type == "client.network.interfaces.result":
                try:
                    interface_result = LiveNetworkInterfacesResultIn.model_validate(event.payload)
                except ValidationError:
                    try:
                        await asyncio.to_thread(_consume_invalid_telemetry, websocket.app.state.session_factory,
                                                device_id, event.sequence)
                    except HTTPException:
                        await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                        return
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": "invalid_live_network_interfaces"})
                    continue
                try:
                    await asyncio.to_thread(_record, device_id, event.sequence, event.type, websocket)
                except HTTPException:
                    await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                    return
                except Exception:
                    logging.getLogger("labguard_server.api.websocket").exception(
                        "Failed recording live network interface result")
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": "live_network_interfaces_record_error"})
                    continue
                accepted = resolve_live_network_interfaces_request(
                    websocket.app, device_id, interface_result)
                await _send(websocket, device_id, "server.ack", {
                    "event_id": str(event.event_id), "accepted": accepted,
                    "reason": None if accepted else "live_network_interfaces_request_not_found"})
                continue
            if event.type == "client.device.shutdown.result":
                try:
                    shutdown_result = DeviceShutdownResultIn.model_validate(event.payload)
                except ValidationError:
                    try:
                        await asyncio.to_thread(_consume_invalid_telemetry, websocket.app.state.session_factory,
                                                device_id, event.sequence)
                    except HTTPException:
                        await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                        return
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": "invalid_shutdown_result"})
                    continue
                try:
                    await asyncio.to_thread(_record, device_id, event.sequence, event.type, websocket)
                except HTTPException:
                    await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                    return
                except Exception:
                    logging.getLogger("labguard_server.api.websocket").exception(
                        "Failed recording device shutdown result")
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": "shutdown_result_record_error"})
                    continue
                accepted = resolve_device_shutdown_request(websocket.app, device_id, shutdown_result)
                await _send(websocket, device_id, "server.ack", {
                    "event_id": str(event.event_id), "accepted": accepted,
                    "reason": None if accepted else "shutdown_request_not_found"})
                continue
            if event.type == "client.device.restart.result":
                try:
                    restart_result = DeviceRestartResultIn.model_validate(event.payload)
                except ValidationError:
                    try:
                        await asyncio.to_thread(_consume_invalid_telemetry, websocket.app.state.session_factory,
                                                device_id, event.sequence)
                    except HTTPException:
                        await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                        return
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": "invalid_restart_result"})
                    continue
                try:
                    await asyncio.to_thread(_record, device_id, event.sequence, event.type, websocket)
                except HTTPException:
                    await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                    return
                except Exception:
                    logging.getLogger("labguard_server.api.websocket").exception(
                        "Failed recording device restart result")
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": "restart_result_record_error"})
                    continue
                accepted = resolve_device_restart_request(websocket.app, device_id, restart_result)
                await _send(websocket, device_id, "server.ack", {
                    "event_id": str(event.event_id), "accepted": accepted,
                    "reason": None if accepted else "restart_request_not_found"})
                continue
            if event.type == "client.device.lock.result":
                try:
                    lock_result = DeviceLockResultIn.model_validate(event.payload)
                except ValidationError:
                    try:
                        await asyncio.to_thread(_consume_invalid_telemetry, websocket.app.state.session_factory,
                                                device_id, event.sequence)
                    except HTTPException:
                        await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                        return
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": "invalid_lock_result"})
                    continue
                try:
                    await asyncio.to_thread(_record, device_id, event.sequence, event.type, websocket)
                except HTTPException:
                    await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                    return
                except Exception:
                    logging.getLogger("labguard_server.api.websocket").exception(
                        "Failed recording device lock result")
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": "lock_result_record_error"})
                    continue
                accepted = resolve_device_lock_request(websocket.app, device_id, lock_result)
                await _send(websocket, device_id, "server.ack", {
                    "event_id": str(event.event_id), "accepted": accepted,
                    "reason": None if accepted else "lock_request_not_found"})
                continue
            if event.type == "client.device.unlock.result":
                try:
                    unlock_result = DeviceUnlockResultIn.model_validate(event.payload)
                except ValidationError:
                    try:
                        await asyncio.to_thread(_consume_invalid_telemetry, websocket.app.state.session_factory,
                                                device_id, event.sequence)
                    except HTTPException:
                        await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                        return
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": "invalid_unlock_result"})
                    continue
                try:
                    await asyncio.to_thread(_record, device_id, event.sequence, event.type, websocket)
                except HTTPException:
                    await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                    return
                except Exception:
                    logging.getLogger("labguard_server.api.websocket").exception(
                        "Failed recording device unlock result")
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": "unlock_result_record_error"})
                    continue
                accepted = resolve_device_unlock_request(websocket.app, device_id, unlock_result)
                await _send(websocket, device_id, "server.ack", {
                    "event_id": str(event.event_id), "accepted": accepted,
                    "reason": None if accepted else "unlock_request_not_found"})
                continue
            if event.type == "client.exam.browser_scan":
                try:
                    scan = ExamBrowserScanIn.model_validate(event.payload)
                except ValidationError:
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": "invalid_exam_browser_scan"})
                    continue
                try:
                    exam_ids, captures = await asyncio.to_thread(_persist_exam_browser_scan,
                        websocket.app.state.session_factory, device_id, event.sequence, scan)
                except HTTPException:
                    await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                    return
                except Exception:
                    logging.getLogger("labguard_server.api.websocket").exception(
                        "Failed storing exam browser scan")
                    exam_ids, captures = [], []
                    accepted = False
                else:
                    accepted = True
                if accepted:
                    for exam_id in exam_ids:
                        websocket.app.state.admin_events.publish({"type": "exam.violation",
                            "exam_id": str(exam_id), "device_id": str(device_id)})
                await _send(websocket, device_id, "server.ack", {"event_id": str(event.event_id),
                    "accepted": accepted, "violations": len(exam_ids) if accepted else 0})
                if accepted and captures:
                    for capture in captures:
                        if capture["scheduled_at"] <= now_utc():
                            await dispatch_exam_capture(websocket.app, capture)
                continue
            if event.type in {"client.screenshot.chunk", "client.screenshot.failed"}:
                try:
                    screenshot_payload = (ScreenshotChunkIn.model_validate(event.payload)
                        if event.type == "client.screenshot.chunk"
                        else ScreenshotCaptureFailedIn.model_validate(event.payload))
                except ValidationError:
                    await _send(websocket, device_id, "server.ack", {
                        "event_id": str(event.event_id), "accepted": False,
                        "reason": "invalid_screenshot_event"})
                    continue
                try:
                    result = await asyncio.to_thread(_persist_screenshot_event,
                        websocket.app.state.session_factory, websocket.app.state.settings,
                        device_id, event.sequence, event.type, screenshot_payload)
                except HTTPException:
                    await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                    return
                except Exception:
                    logging.getLogger("labguard_server.api.websocket").exception("Failed storing screenshot capture")
                    result = {"accepted": False, "reason": "screenshot_storage_error"}
                if result.get("accepted") and result.get("status") in {"READY", "FAILED"}:
                    websocket.app.state.admin_events.publish({"type": "device.screenshot",
                        "capture_id": str(screenshot_payload.capture_id), "device_id": str(device_id),
                        "status": result["status"]})
                await _send(websocket, device_id, "server.ack", {"event_id": str(event.event_id), **result})
                continue
            try:
                received_at = _record(device_id, event.sequence, "client.heartbeat", websocket)
            except HTTPException:
                await websocket.close(code=4401, reason="device_not_authorized_or_replayed")
                return
            except Exception:
                logging.getLogger("labguard_server.api.websocket").exception("Failed recording device heartbeat")
                await websocket.close(code=1011, reason="server_error")
                return
            await _send(websocket, device_id, "server.ack", {"event_id": str(event.event_id), "accepted": True,
                        "server_received_at": received_at.isoformat()})
    except WebSocketDisconnect:
        return
    finally:
        if active.get(device_id) is websocket:
            await _close_remote_desktop_for_disconnect(
                websocket.app,
                device_id,
                "device_disconnected",
            )
            stream = end_screen_stream(
                websocket.app,
                device_id,
                reason="device_disconnected",
            )
            if stream is not None:
                await close_screen_stream_connections(stream)
                await asyncio.to_thread(
                    audit_screen_stream_end,
                    websocket.app,
                    stream,
                    "device_disconnected",
                )
            active.pop(device_id, None)
            websocket.app.state.active_device_send_locks.pop(device_id, None)
            disconnect_storage_downloads(websocket.app, device_id)
            await mark_device_sessions_disconnected(websocket.app, device_id)
            clear_live_telemetry(websocket.app.state.live_telemetry, device_id)
            clear_live_peripherals(websocket.app.state.live_peripherals, device_id)
            clear_live_software(websocket.app.state.live_software_inventory, device_id)
            websocket.app.state.admin_events.publish({"type": "device.connection", "device_id": str(device_id), "connected": False})


async def status_monitor(application):
    settings = application.state.settings
    period = min(max(settings.heartbeat_interval_seconds / 2, 0.1), 1.0)
    while True:
        await asyncio.sleep(period)
        with application.state.session_factory() as db:  # type: Session
            db.expire_all()
            from labguard_server.core.services import refresh_device_states
            def emit_change(device_id, previous, desired, changed_at):
                application.state.admin_events.publish({"type": "device.status", "device_id": str(device_id),
                    "previous_state": previous, "agent_state": desired, "changed_at": changed_at.isoformat()})
            refresh_device_states(db, settings.delayed_after_seconds, settings.offline_after_seconds, emit_change)
