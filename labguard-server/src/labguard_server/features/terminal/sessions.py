from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID

MAX_SESSION_SECONDS = 20 * 60
MAX_SESSIONS_PER_DEVICE = 4
MAX_SESSIONS_PER_ADMIN = 8
MAX_BUFFER_BYTES = 512 * 1024
MAX_INPUT_BYTES_PER_SECOND = 32 * 1024
MAX_INPUT_MESSAGES_PER_SECOND = 120
ACTIVE_STATUSES = {"STARTING", "RUNNING", "CLOSING"}
TERMINAL_STATUSES = {"CLOSED", "FAILED", "EXPIRED", "DISCONNECTED"}


@dataclass
class TerminalSession:
    id: UUID
    device_id: UUID
    device_label: str
    administrator_id: UUID
    shell: str
    execution_mode: str
    reason: str
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    expires_at: datetime = field(
        default_factory=lambda: datetime.now(UTC) + timedelta(seconds=MAX_SESSION_SECONDS)
    )
    status: str = "STARTING"
    identity: str | None = None
    error_code: str | None = None
    exit_code: int | None = None
    closing_at: datetime | None = None
    closed_at: datetime | None = None
    output_sequence: int = 0
    output_bytes: int = 0
    output_chunks: deque[tuple[int, str, int]] = field(default_factory=deque)
    changed: asyncio.Condition = field(default_factory=asyncio.Condition)
    input_window_started: float = field(default_factory=time.monotonic)
    input_messages: int = 0
    input_bytes: int = 0

    def summary(self) -> dict:
        return {
            "id": str(self.id),
            "device_id": str(self.device_id),
            "device_label": self.device_label,
            "shell": self.shell,
            "execution_mode": self.execution_mode,
            "reason": self.reason,
            "status": self.status,
            "created_at": self.created_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
            "identity": self.identity,
            "error_code": self.error_code,
            "exit_code": self.exit_code,
        }

    async def set_status(self, status: str, *, identity: str | None = None,
                         error_code: str | None = None, exit_code: int | None = None) -> None:
        async with self.changed:
            self.status = status
            if identity is not None:
                self.identity = identity[:128]
            self.error_code = error_code
            self.exit_code = exit_code
            if status == "CLOSING" and self.closing_at is None:
                self.closing_at = datetime.now(UTC)
            if status in TERMINAL_STATUSES:
                self.closed_at = datetime.now(UTC)
            self.changed.notify_all()

    async def append_output(self, data: str) -> None:
        size = len(data.encode("utf-8"))
        async with self.changed:
            self.output_sequence += 1
            self.output_chunks.append((self.output_sequence, data, size))
            self.output_bytes += size
            while self.output_bytes > MAX_BUFFER_BYTES and self.output_chunks:
                _, _, removed_size = self.output_chunks.popleft()
                self.output_bytes -= removed_size
            self.changed.notify_all()

    def accept_input(self, data: str) -> bool:
        now = time.monotonic()
        if now - self.input_window_started >= 1:
            self.input_window_started = now
            self.input_messages = 0
            self.input_bytes = 0
        size = len(data.encode("utf-8"))
        if (self.input_messages + 1 > MAX_INPUT_MESSAGES_PER_SECOND
                or self.input_bytes + size > MAX_INPUT_BYTES_PER_SECOND):
            return False
        self.input_messages += 1
        self.input_bytes += size
        return True

    async def read_output(self, after: int, wait_seconds: float = 0) -> dict:
        async with self.changed:
            after = min(after, self.output_sequence)
            if (after >= self.output_sequence and self.status in {"STARTING", "RUNNING"}
                    and wait_seconds > 0):
                try:
                    await asyncio.wait_for(
                        self.changed.wait_for(
                            lambda: self.output_sequence > after
                            or self.status not in {"STARTING", "RUNNING"}
                        ),
                        timeout=min(wait_seconds, 2.0),
                    )
                except TimeoutError:
                    pass
            oldest = self.output_chunks[0][0] if self.output_chunks else self.output_sequence + 1
            truncated = after < oldest - 1
            chunks = [text for sequence, text, _ in self.output_chunks
                      if sequence > after or truncated]
            cursor = self.output_sequence if chunks else max(after, self.output_sequence)
            return {
                **self.summary(),
                "output": "".join(chunks),
                "cursor": cursor,
                "truncated": truncated,
            }


def active_sessions(application) -> dict[UUID, TerminalSession]:
    return application.state.terminal_sessions


def get_owned_session(application, session_id: UUID, administrator_id: UUID) -> TerminalSession | None:
    session = active_sessions(application).get(session_id)
    if session is None or session.administrator_id != administrator_id:
        return None
    return session


async def record_agent_event(application, device_id: UUID, payload: dict) -> bool:
    session_id = payload["session_id"]
    session = active_sessions(application).get(session_id)
    if session is None or session.device_id != device_id:
        return False

    event = payload["event"]
    if event == "started":
        if session.status != "STARTING":
            return False
        if payload.get("execution_mode") != session.execution_mode:
            return False
        from labguard_server.features.terminal.gate import physical_gate_status

        gate = await physical_gate_status(application, device_id)
        if not gate["enabled"]:
            return False
        await session.set_status("RUNNING", identity=payload.get("identity"))
        return True
    if event == "output":
        if session.status not in {"RUNNING", "CLOSING"}:
            return False
        data = payload.get("data")
        if not isinstance(data, str) or not data or len(data.encode("utf-8")) > 48 * 1024:
            return False
        await session.append_output(data)
        return True
    if event == "closed":
        if session.status not in ACTIVE_STATUSES:
            return False
        await session.set_status("CLOSED", exit_code=payload.get("exit_code"))
        return True
    if event == "failed":
        if session.status not in ACTIVE_STATUSES:
            return False
        await session.set_status("FAILED", error_code=payload.get("error_code", "terminal_failed"))
        return True
    return False


async def mark_device_sessions_disconnected(application, device_id: UUID) -> None:
    for session in active_sessions(application).values():
        if session.device_id == device_id and session.status in ACTIVE_STATUSES:
            await session.set_status("DISCONNECTED", error_code="agent_disconnected")


async def shutdown_terminal_sessions(application) -> None:
    from labguard_server.api.websocket import send_terminal_command

    for session in list(active_sessions(application).values()):
        if session.status not in ACTIVE_STATUSES:
            continue
        await send_terminal_command(application, session.device_id, {
            "operation": "close", "session_id": str(session.id),
        })
        await session.set_status("FAILED", error_code="terminal_server_shutdown")


async def terminal_session_monitor(application) -> None:
    from labguard_server.api.websocket import send_terminal_command
    from labguard_server.features.terminal.gate import physical_gate_status

    while True:
        await asyncio.sleep(1)
        sessions = active_sessions(application)
        now = datetime.now(UTC)
        for session_id, session in list(sessions.items()):
            if session.status in TERMINAL_STATUSES:
                if session.closed_at and now - session.closed_at > timedelta(minutes=5):
                    sessions.pop(session_id, None)
                continue
            if application.state.active_devices.get(session.device_id) is None:
                await session.set_status("DISCONNECTED", error_code="agent_disconnected")
                continue
            if session.status == "CLOSING":
                if session.closing_at and now - session.closing_at > timedelta(seconds=10):
                    final_status = "EXPIRED" if session.error_code == "session_expired" else "FAILED"
                    await session.set_status(final_status,
                                             error_code=session.error_code or "terminal_close_timeout")
                continue
            gate = await physical_gate_status(application, session.device_id)
            if not gate["enabled"]:
                await session.set_status("CLOSING", error_code="terminal_physical_gate_lost")
                sent = await send_terminal_command(application, session.device_id, {
                    "operation": "close", "session_id": str(session.id),
                })
                if not sent:
                    await session.set_status("FAILED", error_code="terminal_physical_gate_lost")
                continue
            if session.status == "STARTING" and now - session.created_at > timedelta(seconds=20):
                await session.set_status("FAILED", error_code="terminal_start_timeout")
                continue
            if now >= session.expires_at and session.status in {"STARTING", "RUNNING"}:
                await session.set_status("CLOSING", error_code="session_expired")
                sent = await send_terminal_command(application, session.device_id, {
                    "operation": "close", "session_id": str(session.id),
                })
                if not sent:
                    await session.set_status("EXPIRED", error_code="session_expired")
