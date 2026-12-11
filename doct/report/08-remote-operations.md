# Remote Operations: RDP, Process Control and Terminal

## Overview

LabGuard exposes a time-limited Windows Remote Desktop preparation lease, PID-bound process inspection/termination, and a separately gated interactive terminal for manual repair. RDP and process operations use durable records; terminal sessions are bounded in-memory sessions over the authenticated endpoint WebSocket. The browser communicates only with same-origin REST endpoints.

## Device diagnostics

The device detail Diagnostics tab provides fixed, read-only checks for system summary, reported disk usage, live network interfaces and process listing. System and storage details are sourced from the latest telemetry snapshot and show its receipt time and stale state. Network and process checks reuse the existing authenticated typed APIs; process diagnostics issue LIST only and expose no termination controls.

The available read-only checks remain a dashboard allowlist. SUPER_ADMIN also sees a separate Remote terminal option for unrestricted CMD or PowerShell when typed diagnostics are insufficient. It requires a reason, confirmation, CSRF-protected REST mutations, and a fresh physical enablement signal checked by the server. The server fails closed when no trusted provider is configured; the default app has no provider, so terminal access is disabled until the site's physical control is integrated. Elevated mode verifies the existing agent token and does not invoke UAC or switch accounts. Sessions expire within 20 minutes, show the actual process-token identity, and keep bounded output in memory without storing a transcript. Terminal input never uses software jobs or other generic job APIs.

The server factory integration point is `create_app(terminal_physical_gate_provider=...)`, which accepts a trusted provider returning `TerminalGateReading(enabled, observed_at, source)`. The provider's physical trust boundary and hardware failure behavior must be established by the deployment before enabling the feature.

## Storage explorer

The device detail Storage tab scans fixed volumes for directory sizes and displays a proportional folder chart with a path-and-size list. Each listed directory can be rescanned to show its bounded subfolders and files. Scans are read-only, skip reparse points, and are bounded by a 30-second deadline and depth 10. Full-volume scans report up to 1,500 directories; folder scans report up to 1,500 files and directories. Inaccessible or omitted content is reported as partial/truncated.

Only SUPER_ADMIN can request scans or quarantine/restore/purge items. The server binds folder scans and quarantine requests to recent scan results and audits them. The agent permits quarantine moves only beneath discovered user-profile Desktop, Documents, Downloads and per-profile Temp roots; file and folder contents are stored in a same-volume `.labguard-quarantine` directory with an agent-state index. Purge accepts only indexed quarantine IDs, never arbitrary paths. Per-item and bulk purge require dashboard confirmation, are audited, and permanently delete the quarantined contents to reclaim disk space.

## RDP preparation pipeline

1. A LAB_ADMIN submits a CSRF-protected request for an enabled, approved, online device with an acceptable hostname.
2. The server persists and audits an `RdpAccessRequest`, with a short acceptance deadline and a bounded access lease (60 minutes after acceptance).
3. The server offers `server.rdp.access.request` to the active authenticated socket. If delivery fails, the request becomes failed rather than silently queued.
4. The agent validates request ID/expiry and evaluates Windows edition, elevation/service context and firewall prerequisites. Unsupported Home editions, policy denial, non-elevated execution and firewall failure fail closed.
5. On success, the agent applies a reversible configuration lease: it records original relevant registry/policy values, enables the listener, applies the narrowly required local-account setting, and adds request-specific TCP/3389 firewall rules. The result is returned with request identity and sequence context.
6. Server binds the result to the device/request, persists terminal status and makes it queryable. Lease expiry triggers restoration of saved values and firewall state.

The endpoint configuration is not a permanently open RDP toggle: it is bounded by the lease and restoration path. Access still depends on Windows credentials, network reachability and firewall policy. The server does not relay an RDP desktop session.

## Process operation pipeline

1. LAB_ADMIN submits a typed LIST, TERMINATE or KILL request; termination includes a selected PID and process creation timestamp.
2. Server rejects offline devices, creates an expiring durable request (90-second validity), audits it, and sends a typed WebSocket message.
3. Agent lists process metadata or resolves the target PID. Before termination it compares the process creation time against the requested timestamp, preventing PID reuse from selecting a different process.
4. The endpoint enforces its local restrictions and reports a bounded typed result. Server binds the result to the authenticated device and request ID and persists it.
5. Dashboard polls/refetches the persisted request result and shows the actual state.

## Safety and failure model

Requests are short-lived, specific to a device, authenticated, audited and schema-validated. No free-form command, executable path, process name wildcard or shell is accepted. Offline requests fail rather than accumulating into a surprise future action. Elevated permissions and Windows edition are checked locally. Errors are explicit, and server success is based on an endpoint result rather than message delivery alone.

## Source map and constraints

Server request state is in `rdp_access.py` and `process_management.py`; route delivery is in `api.py`; socket event helpers are in `websocket.py`. Client adapters are in `rdp_access.py` and `process_control.py`. These operations are separate from screenshot capture and do not provide general desktop control. Live Windows lease restoration and real process tests remain deployment checks.
