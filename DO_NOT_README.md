# LabGuard Client

Windows endpoint agent for authenticated device enrollment, heartbeat, telemetry, software inventory, individual WinGet jobs, LAB_ADMIN-requested temporary RDP access, bounded process inspection/termination, on-demand screenshots, view-only Remote Screen, and authorized interactive Remote Desktop.

## Source layout

- `src/labguard_client/agent.py` coordinates the authenticated client session; `cli.py` remains the command-line entry point.
- `core/` contains client identity and single-instance state.
- `platform/windows/` contains Windows Service, configuration, and security adapters.
- `features/<feature>/` groups software, telemetry, network, peripherals, remote access, processes, files, and screenshots.
- `tests/core/` and `tests/features/` mirror the client source areas.
- `deprecated/client/` holds the disabled legacy GUI installer worker and previous storage scanner outside the client package. Active storage scans use `features/storage/optimized.py`.

LAB_ADMIN on-demand screenshot requests run a temporary hidden helper as LocalSystem in the active console session; it shows no window or notification and does not impersonate the logged-in user. The helper saves a downscaled JPEG to the system temporary directory, and the service uploads it in bounded chunks over the authenticated WebSocket. An active console session is required. Install updated client dependencies (including Pillow) on each endpoint. Server captures are automatically deleted after 24 hours and can be manually deleted in the dashboard.

Remote Screen remains an explicitly started, view-only live preview. Administrators choose 720p or 1080p and source image quality from 20–80 (default 40). The service launches a hidden read-only helper in the active console session; aiortc encodes its frames as H.264 and sends video to the server over WebRTC. Its WebRTC negotiation does not accept a data channel, and the feature has no mouse or keyboard input path. Local JPEG frames larger than about 2 MiB fall back to 960x540 before encoding. The server relays the live stream to the dashboard, which also uses WebRTC and negotiates H.264. The target is up to 24 FPS, with actual rate dependent on device and network performance. Stream frames are not recorded. Administrators stop the preview manually or by leaving the device page; no time limit is imposed.

Interactive Remote Desktop is a separate, explicitly authorized 60-minute session. The administrator confirms each start; the server audits the actor and session lifecycle. The active-console capture helper provides H.264 video and cursor/clipboard monitoring. Mouse and keyboard events arrive over the distinct `labguard-input` WebRTC data channel, are validated, then pass through a short-lived loopback broker authenticated with a per-session random secret before reaching a narrowly scoped elevated input worker. Windows should display a local UAC prompt for each session; the endpoint allows up to five minutes for approval and fails closed if declined, timed out, or no interactive user is available. There is no standard-user input fallback. The elevated worker accepts only validated pointer and keyboard events and releases held inputs on shutdown; it does not bypass UAC or expose a shell/process launcher. No input channel is negotiated for Remote Screen. Install updated client dependencies (including aiortc and the Windows extras) on each endpoint. Both WebRTC features require directly routable network paths; STUN/TURN is not configured and the current setup is intended for reachable LAN endpoints. Actual UAC, input injection, and LocalSystem session behavior still require controlled Windows endpoint validation.

## Install

Use an institution-approved system-wide Python 3.12 runtime, installed for all users and readable by LocalSystem. Do not install the client into a virtual environment. Install the Windows extra for DPAPI-backed private key storage:

~~~powershell
py -3.12 -m pip install --upgrade pip
py -3.12 -m pip install --upgrade ".[windows]"
~~~

The identity file is stored under `%PROGRAMDATA%\LabGuard\identity.json` by default. Foreground enrollment protects its Ed25519 private key with current-user DPAPI. Service preparation migrates that same key to machine-scope DPAPI so LocalSystem can decrypt it after reboot without an interactive logon. The service preparation command must run as the Windows account that enrolled the device; it never creates a missing identity. The state directory and its files are given a protected ACL for that account, LocalSystem, and Administrators. Do not copy identity state to another PC.

## Enrollment and run

An administrator must first create an eight-character, one-use enrollment code in the server. Submit a pending request:

~~~powershell
labguard-agent enroll --server https://labguard.example.edu --code <one-time-code>
~~~

For the repository launcher, set `LABGUARD_SERVER_URL` to the server base URL, then run `Start-LabGuard-Client.bat enroll`. After approval, run the launcher without arguments. HTTP requires explicit development opt-in by setting `LABGUARD_ALLOW_INSECURE_DEV=1`; keep certificate verification enabled for HTTPS/WSS. See `../docs/LabGuard_LAN_Deployment.md` for LAN guidance.

After an administrator approves the pending UUID and assigns a name, start the agent:

~~~powershell
labguard-agent run --server https://labguard.example.edu
~~~

The agent verifies TLS using the operating system trust store for HTTPS connections, proves possession of its Ed25519 private key, obtains a short-lived one-use WebSocket ticket, sends hello, and sends application heartbeats at the server-provided interval. It collects CPU, memory, storage, Windows/OS, uptime, interfaces, and periodic psutil TCP/UDP socket snapshots every 30 seconds by default. Separately, the Windows service reads Security channel events 5152, 5156, and 5157 by event record ID, stores an acknowledged cursor in the protected service state directory, and sends bounded batches on the authenticated WebSocket. Service installation enables both success and failure auditing for `Filtering Platform Connection`; administrator rights are required, and Group Policy may override local audit policy. Event metadata includes timestamp, addresses, ports, direction, protocol, PID, and application path. It does not collect packet contents, URLs, decrypted HTTPS content, or credentials. Connection auditing is not packet-level capture: UDP and ICMP visibility depends on Windows emitting the applicable events and is not guaranteed to represent every datagram or packet. The audit category can be high volume; Security log rollover creates a visible monitoring gap and the cursor cannot recover records already overwritten or cleared. 5154/5155 listener events are not stored as remote connection events because they describe local listen authorization rather than a specific peer. Configure the foreground telemetry interval with `--telemetry-interval-seconds` or `LABGUARD_TELEMETRY_INTERVAL_SECONDS` (10–3600 seconds); for a service, supply the value to `service prepare`. WFP polling and transmission run independently of heartbeats. Both HTTP and HTTPS server URLs are accepted; HTTPS remains certificate-verified.

## Windows Service

Install Python 3.12 for all users in a location readable by LocalSystem. Install the client as a normal package (not editable) so the service does not depend on a user profile or OneDrive working tree. Enroll this device and wait for an administrator to approve it. Open an elevated PowerShell session as the same Windows account that enrolled the device:

~~~powershell
$Client = (Resolve-Path .\labguard-client).Path
py -3.12 -m pip install "$($Client)[windows]"
py -3.12 -m labguard_client.cli service prepare --server https://labguard.example.edu
py -3.12 -m labguard_client.cli service install
py -3.12 -m labguard_client.cli service start
py -3.12 -m labguard_client.cli service status
~~~

`prepare` requires the existing `%PROGRAMDATA%\LabGuard\identity.json`; it migrates DPAPI protection from current-user scope to machine scope while retaining the UUID, key, and sequence. It writes the server URL, state path, and transport policy to `service.json`. The protected ACL grants file/directory full access only to the enrolling account, LocalSystem, and Administrators, with file and directory inheritance retained. HTTPS certificate verification remains enabled. The service runs as LocalSystem, starts automatically with Windows, logs to `%PROGRAMDATA%\LabGuard\labguard-agent.log`, retries disconnected sessions, and stops by cancelling active async operations and closing the WebSocket. A cross-process lock beside the identity prevents a foreground process and service from using the same identity together.

`service prepare` accepts HTTP or HTTPS URLs. Existing `--insecure-dev` flags remain accepted for compatibility but do not affect URL validation. HTTPS uses the operating system certificate trust store. Example local development setup:

~~~powershell
py -3.12 -m labguard_client.cli service prepare --server http://127.0.0.1:8000
py -3.12 -m labguard_client.cli service install
~~~

Manage it with `py -3.12 -m labguard_client.cli service start|stop|restart|status|uninstall`. Uninstall retains the identity and configuration. Installation is idempotent. Service management requires an elevated prompt. Do not run the foreground agent while the service is active.

Windows Service runtime behavior, actual DPAPI machine-scope migration, ACL enforcement, and automatic startup require verification on Windows. On startup the pywin32 framework reports `SERVICE_RUNNING` before calling LabGuard's `SvcDoRun`; heavyweight agent imports and network initialization happen after that report. For system-wide installs, service installation uses the installed base Python runtime and matching pywin32 host without staging a virtual-environment prefix. Existing stopped services are updated without changing their account or startup mode. The service initializes `%PROGRAMDATA%\LabGuard\labguard-agent.log` before reading configuration or decrypting identity and records Python executable/DLL/import paths plus startup exceptions.

On Krypton, rebuild and update the service from elevated PowerShell. This uses the existing configuration and identity; HTTP installations still require the persisted development opt-in and the explicit install flag:

~~~powershell
$ClientRoot = (Resolve-Path .\labguard-client).Path
$AgentPython = py -3.12 -c "import sys; print(sys.executable)"
if ((& $AgentPython -c "import sys; print(sys.prefix == sys.base_prefix)").Trim() -ne 'True') {
    throw 'LabGuard requires system-wide Python 3.12, not a virtual environment'
}
sc.exe stop LabGuardAgent
Start-Sleep -Seconds 3
Push-Location $ClientRoot
& $AgentPython -m pip install --upgrade ".[windows]"
& $AgentPython -m pip wheel --no-deps --no-build-isolation --wheel-dir .\dist .
$Wheel = Get-ChildItem -LiteralPath (Join-Path $ClientRoot 'dist') -Filter 'labguard_client-*.whl' |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
& $AgentPython -m pip install --no-deps --force-reinstall $Wheel.FullName
Pop-Location
& $AgentPython -m labguard_client.cli service install --insecure-dev
sc.exe qc LabGuardAgent
sc.exe queryex LabGuardAgent
reg.exe query HKLM\SYSTEM\CurrentControlSet\Services\LabGuardAgent /v ImagePath
reg.exe query HKLM\SYSTEM\CurrentControlSet\Services\LabGuardAgent\PythonClass
sc.exe start LabGuardAgent
Start-Sleep -Seconds 5
sc.exe queryex LabGuardAgent
Get-Content C:\ProgramData\LabGuard\labguard-agent.log -Tail 100
~~~

The service now registers the active base Python runtime directory with `os.add_dll_directory()` before importing `DeviceIdentity` and cryptography. The directory handle is retained for the process lifetime. This supplies `python3.dll`, which `_rust.pyd` imports, when LocalSystem does not have the interactive user's Python directory on PATH. The service also creates and installs an `asyncio.SelectorEventLoop` in the pywin32 service thread; the foreground client keeps its existing event-loop behavior. This avoids the default Windows Proactor loop's main-thread-only signal wakeup setup. Service stop/shutdown signal the loop thread-safely, after which pending tasks are cancelled and the loop is closed. Startup exceptions continue to include full tracebacks in the protected log. The direct `pythonservice.exe -debug LabGuardAgent` invocation is not an SCM startup test and must not be used as proof of the root cause. Verify that `ImagePath` points to the system Python pywin32 service host, confirm `sc.exe queryex` reports RUNNING and a nonzero PID, and inspect the log for `Registered Python native runtime DLL directory`, runtime paths, and an authenticated connection. Review server job state before starting the service because it resumes the existing authenticated agent and may receive already-authorized pending jobs. Then verify stop/restart behavior and inspect the protected state ACL. Do not perform migration tests on a production identity without a backup and controlled recovery plan.

The client tests are in `tests/`; install them with `py -3.12 -m pip install --upgrade ".[test]"` and run `py -3.12 -m pytest -q` from this project.

## Software inventory

After WSS authentication, the client reads installed application metadata from the Windows uninstall registry in both 64-bit and 32-bit views, and from HKCU plus ordinary user registry hives that are currently loaded and accessible. It reports bounded app name, version, publisher, architecture, install date/location, package identifier, source, and machine/user scope. It does not read uninstall command lines, run installers, or inspect user files. Registry access failures are recorded as bounded error codes and make the scan partial.

If available, the agent also queries WinGet with fixed arguments and no shell. Package-manager absence or failure does not discard registry results. WinGet inventory and job execution share one resolver: it checks the current execution identity's WindowsApps alias and the machine App Installer package directories under `ProgramW6432`, `ProgramFiles`, and `ProgramFiles(x86)`, before accepting PATH results that resolve to one of those known locations. Machine App Installer discovery does not depend on an interactive user's PATH or profile, so it can locate the executable under LocalSystem in Session 0. The agent logs a reason code for missing executable, access denial, timeout, App Installer registration, command failure, or unusable output, along with the account/session and safe environment-presence facts. Per-user applications in unloaded hives are omitted. Foreground collection can read the current user's accessible hive; a service only sees loaded hives accessible to its service token. Do not switch service accounts as a workaround for software management. A live LocalSystem inventory and installation check remains required on Krypton.

Inventory is sent over the existing ticket-authenticated WSS session as typed `client.software_inventory` batches, capped at 48 KiB and 100 entries per batch. A matching `server.ack` acknowledges each batch. The client sends a full initial scan, then reports an unchanged digest without resending entries when nothing changed. It scans every six hours by default. Configure `--software-inventory-interval-seconds` or `LABGUARD_SOFTWARE_INVENTORY_INTERVAL_SECONDS`; allowed values are 300 seconds to 7 days. The same CLI option/environment variable is used by service preparation, and older service configuration files default to six hours. A server-issued `server.software_inventory.refresh` event triggers an immediate full scan. Inventory collection runs in a worker thread and failures do not interrupt heartbeat handling.

Manual Windows inventory verification: install and approve a disposable test device, start the service, and wait for its initial collection to appear in the dashboard. Compare a few entries against Windows Installed Apps or the uninstall registry. While the device is online, request a refresh from its Software tab and confirm the last-success time advances. To inspect per-user behavior, test once with a user hive loaded and once with it unloaded; loaded, accessible hives should be collected, unloaded profiles are omitted, and access-denied keys should appear as partial collection health. These checks require an actual Windows host and are not covered by the platform-independent unit suite.

Inventory reconciliation merges only unambiguous WinGet/Registry pairs using exact package ID or normalized name plus equal publisher/version evidence. Known edition, version, publisher, architecture, scope, or package-ID conflicts keep rows separate. The preferred source is WinGet when it supplied the reliable package ID; `discovery_sources` preserves provenance. Unmatched and ambiguous Registry applications remain visible. This is covered by deterministic reconciliation tests; a live endpoint scan should confirm matches against its installed-app list.

## Peripheral activity

On Windows, the agent polls the local Plug and Play inventory and reports changes for attached USB devices, USB external drives, input devices, Bluetooth devices, cameras/scanners, printers, and modems over the authenticated WSS session. Polling runs every five seconds and sends a full snapshot on change and every 30 seconds. The agent sends a bounded display name, broad device class, and a one-way hash of the PnP identifier; it does not send the raw identifier, serial number, drive contents, or file activity. The server keeps current presence and recent connection changes in memory for the active authenticated session, then clears them on disconnect or server restart. No peripheral snapshots or history are stored in the database.

## Individual software jobs (v0.6)

The agent accepts exact WinGet IDs selected through the server's fixed community-source search, over its existing authenticated WSS session. The server validates direct WinGet identity and selected version before persisting a job. Package manager invocations use fixed argument lists, no shell, bounded runtime/output, and a durable job journal. A fresh complete inventory scan verifies the requested install/uninstall before the agent reports success.

Machine-scope package-manager jobs require elevation. USER-scope WinGet installs remain foreground-only. A LocalSystem service can perform a typed USER-scope WinGet uninstall through the active-console helper, which verifies the package in that user's complete inventory. Registry-backed GUI uninstall is available for MSI product codes and supported local EXE uninstallers. The dashboard sends only the selected live entry identity; the endpoint rereads the registry, confirms a unique match (and active-user SID for USER installs), parses the EXE command, removes quiet switches, and launches with `shell=False`. MSI removal uses `msiexec /x {product-code}`. The raw command and executable path stay on the endpoint. Uninstall UI appears visibly in the active console session and each screen requires administrator review; no reusable action cache is used for uninstalls. After the uninstaller exits, the client retries incomplete inventory scans and scans that still show the selected app for up to 120 seconds; it never relaunches the uninstaller. Success still requires a complete scan confirming absence. A separate local rotating JSON-lines diagnostic log, `state_dir/labguard-software-uninstall.log` (the service defaults to `%ProgramData%\LabGuard`), records uninstall state transitions, redacted command details, UI capture availability, process exit, inventory scan outcomes, and final status; it is not uploaded and excludes screenshots and text-field contents. Unsupported command forms, ambiguous registry matches, missing sessions, and incomplete scans at the verification deadline fail safely. See `../docs/LabGuard_Development_State.md` for remaining checks.

## Human-approved GUI installer jobs

Administrators can upload `.exe`, `.msi`, or `.msix` files for GUI installs. Registry-backed GUI uninstall uses the same visible active-console UI worker after the endpoint resolves the selected registry entry to one supported EXE command or MSI product code. The endpoint never accepts a free-form executable path or registry command from the server. Uninstaller screens appear in **GUI Component Preview** for administrator review; each uninstall screen requires a fresh decision and is not added to reusable action knowledge. Success requires process completion and a complete inventory scan confirming removal. GUI installs retain their hash-verified upload and existing interaction-cache flow. A failed or ambiguous action stops automation rather than retrying.

Waiting-page keywords and activity thresholds are defined at the top of `src/labguard_client/features/software/gui_automation.py` and can be changed without editing the automation loop:

| Setting | Default | Purpose |
| --- | ---: | --- |
| `WAIT_KEYWORDS` | `wait`, `installing`, `downloading` | Detect possible installer waiting pages |
| `INITIAL_LAUNCH_DELAY` | 5 seconds | Delay before the first UI capture |
| `SERVER_DATA_REQUEST_INTERVAL` | 5 seconds | Minimum interval between fresh human-decision requests |
| `CLICK_ACTION_DELAY` | 5 seconds | Delay after a UI-changing action before inspecting again |
| `PROCESS_MONITOR_INTERVAL` | 2 seconds | Process CPU and disk activity sampling interval |
| `IDLE_WARNING_SECONDS` | 120 seconds | Mark a waiting page as potentially idle |
| `USER_INTERACTION_TIMEOUT` | 300 seconds | Escalate an idle waiting page and bound human-response waits |
| `CPU_ACTIVITY_THRESHOLD_SECONDS` | 0.1 seconds | Minimum CPU-time delta treated as activity |
| `DISK_ACTIVITY_THRESHOLD_BYTES` | 1 byte | Minimum read or write delta treated as activity |

CPU and disk values are measured as changes across samples; progress-bar movement is additional evidence, not a requirement. A waiting keyword alone does not mean work is progressing. Review pending requests promptly in the dashboard. The report remains a UI snapshot, not an installer screenshot, and retains accessible control state for review.

## Storage explorer

The SUPER_ADMIN storage explorer lists mounted volumes regardless of drive type, including removable, remote, and read-only volumes; capacity is shown as unavailable when the endpoint cannot read it. Files and folders anywhere beneath a mounted volume can be moved to recoverable quarantine, subject to the agent account's permissions; volume roots and reparse/link paths are excluded. New quarantine items are stored under a per-volume `.labguard-quarantine` directory. Existing quarantine entries from the older user-data-only layout remain restorable and purgeable. The volume overview is bounded; opening or refreshing a volume/folder exhaustively walks its contents to calculate aggregate sizes, without scan depth, item, or elapsed-time limits. Storage scans use the optimized scanner and report the measured client scan duration. The previous scanner is archived at `deprecated/client/src/labguard_client/deprecated/storage_scanner.py` and is not used by active workflows. The optimized scanner reuses one `DirEntry.stat()` result per entry, skips directory sorting for exhaustive scans, and uses a lexical quarantine-eligibility hint; the actual quarantine operation retains strict path and reparse-point validation. These scans can take a long time, and inaccessible paths or links can still make sizes partial. Selected-path requests have a one-hour response timeout. The endpoint does not return descendant file names until their parent folder is opened.

## Temporary RDP access

An authenticated LAB_ADMIN request arrives over the existing device-ticket WSS connection. The client automatically reports the active console account as `COMPUTER\user` in telemetry and the RDP result; no username configuration is needed. The device information panel displays the hostname and detected username, and the downloaded `.rdp` file uses that username. Windows still prompts for its password. If no active console account can be detected, the username is shown as unavailable and the RDP file omits it. The agent requires an elevated or LocalSystem token, rejects Windows Home and policy-disabled RDP, preserves the current `fDenyTSConnections` and `LimitBlankPasswordUse` values, and creates fixed TCP/3389 firewall rules for the local subnet on Domain/Private profiles only. Network Level Authentication is unchanged. A machine registry marker stores the previous values and lease expiry so cleanup continues after service restart. After 60 minutes the agent restores both values and removes only its own firewall rules. Repeated requests extend the active lease. Windows passwords are never collected. Actual listener, firewall and timeout behavior requires controlled Windows endpoint validation.

## Process operations

The agent handles only typed `LIST`, `TERMINATE`, and `KILL` requests from the authenticated server WebSocket. Process lists are capped at 1,000 entries and include bounded PID, name, username, CPU, memory, executable path, and creation time. Termination requires both PID and creation time; the agent refuses PID reuse, itself, core Windows PIDs, and core system process names. No shell commands or arbitrary executable paths are accepted. Windows `psutil.terminate()` is implemented with `TerminateProcess`, so it may close an application immediately without a save prompt; the separate Force Kill action uses the same Windows mechanism. Test on disposable processes before using termination on managed lab PCs.
