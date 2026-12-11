"""Authenticated remote terminal sessions backed by Windows pseudoterminals."""
from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Awaitable, Callable
from uuid import UUID

MAX_TERMINAL_SESSIONS = 4
MAX_SESSION_SECONDS = 20 * 60
MAX_INPUT_BYTES = 8 * 1024
MAX_OUTPUT_CHUNK_BYTES = 6 * 1024


class TerminalError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _execution_identity() -> tuple[str, bool]:
    import getpass

    try:
        from labguard_client.features.software.management import (
            is_administrator,
            running_as_local_system,
        )

        is_system = running_as_local_system()
        is_elevated = is_system or is_administrator()
    except Exception:
        is_system = False
        is_elevated = False
    if is_system:
        return "NT AUTHORITY\\SYSTEM (LocalSystem; elevated)", True
    name = getpass.getuser()[:96]
    suffix = "elevated administrator" if is_elevated else "standard user"
    return f"{name} ({suffix})", is_elevated


def _shell_command(shell: str) -> tuple[str, str]:
    if os.name != "nt":
        raise TerminalError("terminal_windows_required")
    windows = os.environ.get("WINDIR", r"C:\Windows")
    system_dir = os.path.join(windows, "System32")
    if os.environ.get("PROCESSOR_ARCHITEW6432"):
        native_system_dir = os.path.join(windows, "Sysnative")
        if os.path.isdir(native_system_dir):
            system_dir = native_system_dir
    if shell == "CMD":
        executable = os.path.join(system_dir, "cmd.exe")
        command_line = "/D"
    elif shell == "POWERSHELL":
        executable = os.path.join(system_dir, "WindowsPowerShell", "v1.0", "powershell.exe")
        command_line = "-NoLogo -NoProfile"
    else:
        raise TerminalError("terminal_shell_unsupported")
    if not os.path.isfile(executable):
        raise TerminalError("terminal_shell_unavailable")
    return executable, command_line


def _create_pty(shell: str, cols: int, rows: int):
    if os.name != "nt":
        raise TerminalError("terminal_windows_required")
    try:
        from winpty import PTY
    except ImportError as exc:
        raise TerminalError("terminal_pty_dependency_missing") from exc

    executable, command_line = _shell_command(shell)
    try:
        pty = PTY(cols, rows)
        pty.spawn(executable, cmdline=command_line or None)
    except Exception as exc:
        raise TerminalError("terminal_process_start_failed") from exc

    job = process = None
    stage = "windows_api_import"
    try:
        import win32api
        import win32con
        import win32job

        stage = "process_handle_open"
        process = win32api.OpenProcess(
            win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE
            | getattr(win32con, "PROCESS_QUERY_LIMITED_INFORMATION", win32con.PROCESS_QUERY_INFORMATION),
            False,
            int(pty.pid),
        )
        stage = "job_object_create"
        job = win32job.CreateJobObject(None, None)
        stage = "job_object_configure"
        limits = win32job.QueryInformationJobObject(
            job, win32job.JobObjectExtendedLimitInformation)
        limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(
            job, win32job.JobObjectExtendedLimitInformation, limits)
        stage = "process_job_assignment"
        win32job.AssignProcessToJobObject(job, process)
        return pty, job, process
    except Exception as exc:
        winerror = getattr(exc, "winerror", None)
        if not isinstance(winerror, int) and exc.args and isinstance(exc.args[0], int):
            winerror = exc.args[0]
        logging.getLogger("labguard_client").warning(
            "Terminal process-tree protection failed at stage=%s winerror=%s exception=%s",
            stage,
            winerror,
            type(exc).__name__,
        )
        if process is not None:
            try:
                import win32api
                win32api.TerminateProcess(process, 1)
            except Exception:
                pass
            try:
                process.Close()
            except Exception:
                pass
        if job is not None:
            try:
                job.Close()
            except Exception:
                pass
        try:
            close = getattr(pty, "close", None)
            if callable(close):
                close()
            else:
                del pty
        except Exception:
            pass
        raise TerminalError(f"terminal_{stage}_failed") from exc


def _close_pty(pty, job, process) -> None:
    if job is not None:
        try:
            job.Close()
        except Exception:
            pass
    if process is not None:
        try:
            process.Close()
        except Exception:
            pass
    if pty is not None:
        try:
            close = getattr(pty, "close", None)
            if callable(close):
                close()
        except Exception:
            pass


def _split_output(data: str) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    for char in data:
        char_size = len(char.encode("utf-8"))
        if current and size + char_size > MAX_OUTPUT_CHUNK_BYTES:
            chunks.append("".join(current))
            current, size = [], 0
        current.append(char)
        size += char_size
    if current:
        chunks.append("".join(current))
    return chunks


@dataclass
class _TerminalProcess:
    session_id: UUID
    shell: str
    execution_mode: str
    identity: str
    pty: object
    job: object
    process_handle: object
    expires_at: float
    closed: bool = False
    output_task: asyncio.Task | None = None
    expiry_task: asyncio.Task | None = None


class TerminalManager:
    def __init__(self, send_event: Callable[[dict], Awaitable[dict]]):
        self._send_event = send_event
        self._sessions: dict[UUID, _TerminalProcess] = {}
        self._lock = asyncio.Lock()

    async def handle_command(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        operation = payload.get("operation")
        try:
            session_id = UUID(payload.get("session_id", ""))
        except (TypeError, ValueError, AttributeError):
            return
        if operation == "start":
            await self._start(session_id, payload)
        elif operation == "input":
            await self._input(session_id, payload)
        elif operation == "resize":
            await self._resize(session_id, payload)
        elif operation == "close":
            await self._close(session_id, notify=True)

    async def _send(self, payload: dict) -> bool:
        try:
            result = await self._send_event(payload)
            return bool(result.get("accepted"))
        except Exception:
            return False

    async def _start(self, session_id: UUID, payload: dict) -> None:
        expected = {
            "operation", "session_id", "shell", "execution_mode", "cols", "rows",
            "expires_at",
        }
        if set(payload) != expected:
            return
        if payload.get("shell") not in {"CMD", "POWERSHELL"}:
            await self._failed(session_id, "terminal_shell_unsupported")
            return
        if payload.get("execution_mode") not in {"CURRENT", "ELEVATED"}:
            await self._failed(session_id, "terminal_execution_mode_unsupported")
            return
        if (type(payload.get("cols")) is not int or not 20 <= payload["cols"] <= 240
                or type(payload.get("rows")) is not int or not 5 <= payload["rows"] <= 100):
            await self._failed(session_id, "terminal_dimensions_invalid")
            return
        try:
            expires_at = datetime.fromisoformat(payload["expires_at"])
            if expires_at.tzinfo is None:
                raise ValueError("terminal expiry must include a timezone")
            remaining = (expires_at.astimezone(UTC) - datetime.now(UTC)).total_seconds()
            if not 0 < remaining <= MAX_SESSION_SECONDS:
                raise ValueError("terminal expiry is outside the permitted lifetime")
        except (TypeError, ValueError, OverflowError):
            await self._failed(session_id, "terminal_expiry_invalid")
            return

        async with self._lock:
            if session_id in self._sessions:
                return
            if len(self._sessions) >= MAX_TERMINAL_SESSIONS:
                await self._failed(session_id, "terminal_session_limit")
                return
            identity, elevated = _execution_identity()
            if payload["execution_mode"] == "ELEVATED" and not elevated:
                await self._failed(session_id, "terminal_elevation_required")
                return
            try:
                pty, job, process_handle = await asyncio.to_thread(
                    _create_pty, payload["shell"], payload["cols"], payload["rows"])
            except TerminalError as exc:
                await self._failed(session_id, exc.code)
                return
            except Exception:
                await self._failed(session_id, "terminal_process_start_failed")
                return

            process = _TerminalProcess(
                session_id=session_id,
                shell=payload["shell"],
                execution_mode=payload["execution_mode"],
                identity=identity,
                pty=pty,
                job=job,
                process_handle=process_handle,
                expires_at=time.monotonic() + remaining,
            )
            self._sessions[session_id] = process
            if not await self._send({
                "session_id": str(session_id),
                "event": "started",
                "identity": identity,
                "execution_mode": payload["execution_mode"],
            }):
                await self._close(session_id, notify=False)
                return
            process.output_task = asyncio.create_task(self._read_output(process))
            process.expiry_task = asyncio.create_task(self._expire(process))

    async def _failed(self, session_id: UUID, code: str) -> None:
        await self._send({"session_id": str(session_id), "event": "failed", "error_code": code})

    async def _input(self, session_id: UUID, payload: dict) -> None:
        process = self._sessions.get(session_id)
        data = payload.get("data")
        if (process is None or process.closed or set(payload) != {"operation", "session_id", "data"}
                or not isinstance(data, str) or not data
                or len(data.encode("utf-8")) > MAX_INPUT_BYTES):
            return
        try:
            await asyncio.to_thread(process.pty.write, data)
        except Exception:
            await self._close(session_id, notify=True)

    async def _resize(self, session_id: UUID, payload: dict) -> None:
        process = self._sessions.get(session_id)
        cols, rows = payload.get("cols"), payload.get("rows")
        if (process is None or process.closed
                or set(payload) != {"operation", "session_id", "cols", "rows"}
                or type(cols) is not int or not 20 <= cols <= 240
                or type(rows) is not int or not 5 <= rows <= 100):
            return
        try:
            await asyncio.to_thread(process.pty.set_size, cols, rows)
        except Exception:
            await self._close(session_id, notify=True)

    async def _read_output(self, process: _TerminalProcess) -> None:
        try:
            while not process.closed:
                if time.monotonic() >= process.expires_at:
                    await self._close(process.session_id, notify=True)
                    return
                try:
                    data = await asyncio.to_thread(process.pty.read, False)
                except Exception:
                    data = ""
                if data:
                    if isinstance(data, bytes):
                        data = data.decode("utf-8", "replace")
                    for chunk in _split_output(str(data)):
                        accepted = await self._send({
                            "session_id": str(process.session_id),
                            "event": "output",
                            "data": chunk,
                        })
                        if not accepted:
                            await self._close(process.session_id, notify=False)
                            return
                else:
                    alive = await asyncio.to_thread(process.pty.isalive)
                    if not alive:
                        exit_code = None
                        try:
                            exit_code = await asyncio.to_thread(process.pty.get_exitstatus)
                        except Exception:
                            pass
                        await self._close(process.session_id, notify=False)
                        await self._send({
                            "session_id": str(process.session_id),
                            "event": "closed",
                            "exit_code": exit_code if isinstance(exit_code, int) else 0,
                        })
                        return
                    await asyncio.sleep(0.02)
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.getLogger("labguard_client").warning("Terminal output reader stopped")
            await self._close(process.session_id, notify=True)

    async def _expire(self, process: _TerminalProcess) -> None:
        try:
            delay = max(0.0, process.expires_at - time.monotonic())
            await asyncio.sleep(delay)
            await self._close(process.session_id, notify=True)
        except asyncio.CancelledError:
            raise

    async def _close(self, session_id: UUID, *, notify: bool) -> None:
        process = self._sessions.pop(session_id, None)
        if process is None or process.closed:
            return
        process.closed = True
        current = asyncio.current_task()
        for task in (process.output_task, process.expiry_task):
            if task is not None and task is not current and not task.done():
                task.cancel()
        await asyncio.to_thread(_close_pty, process.pty, process.job, process.process_handle)
        process.pty = None
        process.job = None
        process.process_handle = None
        if notify:
            await self._send({"session_id": str(session_id), "event": "closed", "exit_code": 0})

    async def close_all(self) -> None:
        for session_id in tuple(self._sessions):
            await self._close(session_id, notify=False)
