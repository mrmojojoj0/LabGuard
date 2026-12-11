from __future__ import annotations

import json
import math
import platform
import socket
import subprocess
import time
from datetime import UTC, datetime

import psutil


def _windows_adapter_statuses() -> dict[str, str] | None:
    """Read adapter administrative/operational status from Windows NetAdapter."""
    if platform.system() != "Windows":
        return None
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
             "Get-NetAdapter -IncludeHidden | Select-Object -Property Name, Status | ConvertTo-Json -Compress"],
            capture_output=True, text=True, timeout=5, check=False, shell=False,
        )
        if result.returncode != 0 or not result.stdout.strip():
            return {}
        rows = json.loads(result.stdout)
        if isinstance(rows, dict):
            rows = [rows]
        if not isinstance(rows, list):
            return {}
        return {
            str(row["Name"]).strip().casefold(): str(row["Status"]).strip().casefold()
            for row in rows
            if isinstance(row, dict) and row.get("Name") is not None and row.get("Status") is not None
        }
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        return {}


def _windows_gpu_metrics() -> dict:
    unavailable = {
        "adapters": [],
        "utilization_percent": None,
        "dedicated_memory_used_bytes": None,
    }
    if platform.system() != "Windows":
        return unavailable

    script = r"""
$ErrorActionPreference = 'Stop'
$adapters = @()
try {
    $adapters = @(Get-CimInstance -ClassName Win32_VideoController -ErrorAction Stop |
        Select-Object -First 16 | ForEach-Object {
            $driver = if ($_.DriverVersion) { [string]$_.DriverVersion } else { $null }
            [pscustomobject]@{
                name = ([string]$_.Name).Trim()
                driver_version = $driver
            }
        })
} catch {
    $adapters = @()
}

$gpuUtilization = $null
try {
    $engineInstances = @(Get-CimInstance -ClassName Win32_PerfFormattedData_GPUPerformanceCounters_GPUEngine -ErrorAction Stop)
    if ($engineInstances.Count -gt 0) {
        $engineLoads = @($engineInstances |
            Group-Object -Property { $_.Name -replace '^pid_\d+_', '' } |
            ForEach-Object {
                [double](($_.Group | Measure-Object -Property UtilizationPercentage -Sum).Sum)
            })
        if ($engineLoads.Count -gt 0) {
            $gpuUtilization = [math]::Min(100, [math]::Max(0, [double](($engineLoads | Measure-Object -Maximum).Maximum)))
        }
    }
} catch {
    $gpuUtilization = $null
}

$dedicatedMemoryUsed = $null
try {
    $memoryInstances = @(Get-CimInstance -ClassName Win32_PerfFormattedData_GPUPerformanceCounters_GPUAdapterMemory -ErrorAction Stop |
        Where-Object { $null -ne $_.DedicatedUsage } |
        Group-Object -Property Name | ForEach-Object { $_.Group[0] })
    if ($memoryInstances.Count -gt 0) {
        $dedicatedMemoryUsed = [long](($memoryInstances | Measure-Object -Property DedicatedUsage -Sum).Sum)
    }
} catch {
    $dedicatedMemoryUsed = $null
}

[pscustomobject]@{
    adapters = $adapters
    utilization_percent = $gpuUtilization
    dedicated_memory_used_bytes = $dedicatedMemoryUsed
} | ConvertTo-Json -Compress -Depth 3
"""
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=5, check=False, shell=False,
        )
    except (OSError, subprocess.SubprocessError):
        return unavailable
    if result.returncode != 0 or not result.stdout.strip():
        return unavailable
    try:
        payload = json.loads(result.stdout)
    except (ValueError, TypeError):
        return unavailable
    if not isinstance(payload, dict):
        return unavailable

    adapters_value = payload.get("adapters")
    if isinstance(adapters_value, dict):
        adapters_value = [adapters_value]
    adapters = []
    if isinstance(adapters_value, list):
        for item in adapters_value[:16]:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            if not isinstance(name, str) or not name.strip():
                continue
            driver_version = item.get("driver_version")
            adapters.append({
                "name": name.strip()[:256],
                "driver_version": (
                    driver_version[:128]
                    if isinstance(driver_version, str) and driver_version.strip()
                    else None
                ),
            })

    utilization = payload.get("utilization_percent")
    if isinstance(utilization, bool) or not isinstance(utilization, (int, float)):
        utilization = None
    else:
        utilization = float(utilization)
        if not math.isfinite(utilization) or not 0 <= utilization <= 100:
            utilization = None

    memory_used = payload.get("dedicated_memory_used_bytes")
    if (isinstance(memory_used, bool) or not isinstance(memory_used, int)
            or not 0 <= memory_used <= 2**53):
        memory_used = None

    return {
        "adapters": adapters,
        "utilization_percent": utilization,
        "dedicated_memory_used_bytes": memory_used,
    }


def agent_account_name() -> str | None:
    """Return the account running the endpoint agent using the fixed whoami command."""
    if platform.system() != "Windows":
        return None
    try:
        result = subprocess.run(
            ["whoami"], capture_output=True, text=True, timeout=5,
            check=True, shell=False,
        )
        value = result.stdout.strip()
        if not value or len(value) > 256 or any(ord(char) < 32 or ord(char) == 127 for char in value):
            return None
        return value
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None


def collect_network_interfaces() -> list[dict]:
    try:
        addresses = psutil.net_if_addrs()
        stats = psutil.net_if_stats()
    except (OSError, psutil.Error):
        addresses, stats = {}, {}
    adapter_statuses = _windows_adapter_statuses()
    interfaces = []
    link_family = getattr(psutil, "AF_LINK", getattr(socket, "AF_PACKET", -1))
    for name, entries in list(addresses.items())[:64]:
        state = stats.get(name)
        ipv4, ipv6, mac = [], [], None
        for address in entries:
            if address.family == socket.AF_INET and len(ipv4) < 32:
                ipv4.append(address.address.split("%", 1)[0])
            elif address.family == socket.AF_INET6 and len(ipv6) < 32:
                ipv6.append(address.address.split("%", 1)[0])
            elif address.family == link_family and address.address:
                mac = address.address[:32]
        if adapter_statuses is not None:
            adapter_status = adapter_statuses.get(name.strip().casefold())
            interface_status = "UP" if adapter_status == "up" else "DOWN" if adapter_status else "UNKNOWN"
        else:
            interface_status = "UP" if state and state.isup else "DOWN" if state else "UNKNOWN"
        interfaces.append({
            "name": str(name)[:128], "status": interface_status,
            "mac_address": mac, "ipv4_addresses": ipv4, "ipv6_addresses": ipv6,
            "speed_mbps": float(state.speed) if state and state.speed > 0 else None,
        })
    return interfaces


def _windows_edition() -> str | None:
    if platform.system() != "Windows":
        return None
    try:
        import winreg
        key_path = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as key:
            return str(winreg.QueryValueEx(key, "ProductName")[0])[:128]
    except (OSError, ImportError):
        return None


def _processor_name() -> str | None:
    name = platform.processor().strip()
    if name:
        return name[:256]
    if platform.system() == "Windows":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()[:256] or None
        except (OSError, ImportError):
            return None
    return None


def active_windows_username() -> str | None:
    """Return the active console account as DOMAIN\\user, including in Session 0."""
    if platform.system() != "Windows":
        return None
    try:
        import ctypes

        wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.WTSGetActiveConsoleSessionId.restype = ctypes.c_ulong
        session_id = int(kernel32.WTSGetActiveConsoleSessionId())
        if session_id == 0xFFFFFFFF:
            return None
        values: dict[int, str] = {}
        for info_class in (5, 7):  # WTSUserName, WTSDomainName
            buffer = ctypes.c_void_p()
            byte_count = ctypes.c_ulong()
            if not wts.WTSQuerySessionInformationW(
                    None, session_id, info_class, ctypes.byref(buffer), ctypes.byref(byte_count)):
                return None
            try:
                values[info_class] = ctypes.wstring_at(buffer.value) if buffer.value else ""
            finally:
                wts.WTSFreeMemory(buffer)
        username = values.get(5, "").strip()
        domain = values.get(7, "").strip()
        if (not username or len(username) > 128 or len(domain) > 128
                or any(ord(char) < 32 or ord(char) == 127 for char in username + domain)):
            return None
        if not domain or domain == ".":
            domain = socket.gethostname()
        qualified = f"{domain}\\{username}"
        return qualified[:256] if len(qualified) <= 256 else None
    except (AttributeError, OSError, ValueError, TypeError):
        return None


def collect_system_telemetry() -> dict:
    """Collect bounded host metrics and metadata; does not inspect user files."""
    cpu_percent = float(psutil.cpu_percent(interval=0.1))
    memory = psutil.virtual_memory()
    boot_time = float(psutil.boot_time())

    partitions = []
    try:
        for part in psutil.disk_partitions(all=False)[:64]:
            try:
                usage = psutil.disk_usage(part.mountpoint)
            except (OSError, psutil.Error):
                continue
            partitions.append({
                "device": part.device[:256], "mountpoint": part.mountpoint[:1024],
                "filesystem": (part.fstype or "")[:64] or None, "total_bytes": int(usage.total),
                "used_bytes": int(usage.used), "free_bytes": int(usage.free),
                "utilization_percent": float(usage.percent),
            })
    except (OSError, psutil.Error):
        pass

    interfaces = collect_network_interfaces()
    gpu = _windows_gpu_metrics()

    try:
        windows = platform.win32_ver()
        windows_version = windows[1] or platform.version()
        build = str(__import__("sys").getwindowsversion().build) if platform.system() == "Windows" else platform.version()
    except (AttributeError, OSError):
        windows_version, build = platform.version(), None
    logical = psutil.cpu_count(logical=True) or 1
    physical = psutil.cpu_count(logical=False)
    now = time.time()
    collected_at = datetime.now(UTC).isoformat()
    # Keep periodic psutil socket state separate from historical WFP events.
    network_connections = _collect_network_connections(interfaces, collected_at) or []
    return {
        "collected_at": collected_at,
        "cpu": {"processor_name": _processor_name(), "logical_processors": int(logical),
                "physical_cores": int(physical) if physical else None, "utilization_percent": cpu_percent},
        "memory": {"total_bytes": int(memory.total), "used_bytes": int(memory.used),
                   "available_bytes": int(memory.available), "utilization_percent": float(memory.percent)},
        "gpu": gpu,
        "storage_partitions": partitions,
        "operating_system": {"edition": _windows_edition(), "version": windows_version or None,
                             "build_number": build or None, "architecture": platform.machine() or "unknown",
                             "hostname": socket.gethostname()[:255],
                             "username": active_windows_username(),
                             "agent_account": agent_account_name()},
        "boot_time": datetime.fromtimestamp(boot_time, UTC).isoformat(),
        "uptime_seconds": max(0.0, now - boot_time),
        "network_interfaces": interfaces,
        "network_connections": network_connections,
    }


def _collect_network_connections(interfaces: list[dict], observed_at: str) -> list[dict] | None:
    """Return a bounded snapshot of active IP sockets without process or payload data."""
    interface_by_ip = {
        address: interface["name"]
        for interface in interfaces
        for address in interface["ipv4_addresses"] + interface["ipv6_addresses"]
    }
    try:
        connections = psutil.net_connections(kind="inet")
    except (OSError, psutil.Error):
        return None

    result = []
    for connection in connections[:1000]:
        local = connection.laddr
        remote = connection.raddr
        if not local:
            continue
        protocol = "TCP" if connection.type == socket.SOCK_STREAM else "UDP" if connection.type == socket.SOCK_DGRAM else None
        if protocol is None:
            continue
        local_ip = str(local.ip).split("%", 1)[0]
        local_port = int(local.port)
        remote_ip = str(remote.ip).split("%", 1)[0] if remote else None
        remote_port = int(remote.port) if remote else None
        state = str(connection.status or "UNKNOWN")[:32]
        if state.casefold() == "listen":
            direction = "INCOMING"
        elif remote_port is None:
            direction = "UNKNOWN"
        elif local_port >= 49152 > remote_port:
            direction = "OUTGOING"
        elif remote_port >= 49152 > local_port:
            direction = "INCOMING"
        else:
            direction = "UNKNOWN"
        result.append({
            "observed_at": observed_at,
            "direction": direction,
            "protocol": protocol,
            "local_ip": local_ip,
            "local_port": local_port,
            "remote_ip": remote_ip,
            "remote_port": remote_port,
            "interface": interface_by_ip.get(local_ip, "All interfaces" if local_ip in {"0.0.0.0", "::"} else "Unknown"),
            "state": state,
        })
    return result
