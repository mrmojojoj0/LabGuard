# LabGuard Server

## Source layout

- `src/labguard_server/core/` contains shared configuration, database models, schemas, authentication/security, and common services.
- `src/labguard_server/features/<feature>/` groups domain services for software, files, network, telemetry, peripherals, remote access, processes, screenshots, exams, and cameras.
- `src/labguard_server/api/` contains the REST router and authenticated WebSocket transport; `labguard_server.api.router` remains the app import.
- `main.py` and `cli.py` are stable application entry points. Database migrations remain under `migrations/`.
- `tests/core/`, `tests/api/`, and `tests/features/` mirror the server areas; shared fixtures remain in `tests/conftest.py`.
- `../deprecated/server/deprecated/llm/` archives the disabled LLM and GUI decision code outside the active package.

FastAPI management server for the LabGuard Windows lab fleet. This project is independent from labguard-client.

## Requirements

- Python 3.12 or newer (use the institution's approved supported runtime)
- PostgreSQL 14 or newer
- A unique random session secret of at least 32 characters

## Local setup (PowerShell)

~~~powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[test]"
Copy-Item .env.example .env
~~~

Edit .env with the PostgreSQL connection URL, a generated SESSION_SECRET, and SESSION_COOKIE_SECURE=false for local HTTP development only. In production, keep secure cookies enabled and terminate TLS in the trusted deployment layer. Do not commit .env.

After updating server dependencies in an existing environment, run `python -m pip install -e .` from `labguard-server` and restart the server. The server launcher checks that the H.264 WebRTC dependency is importable before starting.

Device liveness defaults to a 10-second application heartbeat, DELAYED after 30 seconds, and OFFLINE after 60 seconds. Adjust HEARTBEAT_INTERVAL_SECONDS, DEVICE_DELAYED_AFTER_SECONDS, and DEVICE_OFFLINE_AFTER_SECONDS together; startup validates their ordering. Device proof challenges and one-use WebSocket tickets default to 30 seconds each.
System telemetry is collected every 10 seconds by default over the existing authenticated WSS session as a typed `client.telemetry` event. The latest values and up to 120 resource reports per device live in server memory only while the authenticated agent session is connected. They are cleared on disconnect or server restart and are not stored in the database. The dashboard shows system resource data only while the device is online. `TELEMETRY_STALE_AFTER_SECONDS` controls when the latest snapshot is marked stale (120 seconds by default); this does not affect the 120-report history. The final baseline omits the old telemetry, peripheral, and software inventory tables.

The Network Monitoring page separates historical Windows Filtering Platform (WFP) events from periodic psutil socket snapshots. `GET /api/v1/network/events` supports device/event-kind filters, bounded offset pagination, collection state, and `show_full_info`; public remote IPs are shown by default. IPinfo Lite enrichment is server-side, public-IP-only, and optional via `IPINFO_TOKEN`. WFP event history is retained for 30 days. WFP auditing reports connection metadata, not packet contents; UDP/ICMP event coverage depends on Windows auditing behavior, and cleared/rolled Security logs produce a monitoring gap. Run `alembic upgrade head` to create the event and state tables.

Software inventory uses the same authenticated WSS session with typed, bounded `client.software_inventory` batches. The server assembles inventory in memory for the active session; it clears the entries on disconnect or restart and does not store installed software in the database. Complete scans reconcile absent entries; partial scans preserve the last complete view. An item missing from a complete scan is evidence of “not observed,” not proof of an uninstall. Inventory older than seven days is stale by default. Configure `SOFTWARE_INVENTORY_STALE_AFTER_SECONDS` and manual refresh cooldown with `SOFTWARE_INVENTORY_REFRESH_COOLDOWN_SECONDS` (300 seconds).

Create the database and a least-privilege PostgreSQL user using your site's PostgreSQL administration process. Then apply migrations:

~~~powershell
alembic upgrade head
~~~

On Windows, run `scripts\Setup-LabGuard-PostgreSQL.bat` from the repository root to create a local LabGuard database and non-superuser PostgreSQL role, update `labguard-server\.env`, apply migrations, and optionally create a LabGuard administrator. PostgreSQL must already be installed and running locally, and the server virtual environment must be set up first. The script prompts for the PostgreSQL administrator and application-role passwords; it does not install PostgreSQL or remove existing databases.

Create the first administrator interactively (password is prompted and hashed with Argon2id):

~~~powershell
python -m labguard_server.cli create-admin --username lab-admin --role SUPER_ADMIN
~~~

Start the server locally with `scripts/Start-LabGuard-Server.bat` from the repository root. It defaults to `127.0.0.1:8000`. Set `LABGUARD_HOST=0.0.0.0` and `LABGUARD_PORT=8000` in the launching shell for LAN testing. See `../docs/LabGuard_LAN_Deployment.md` for client, dashboard, firewall and TLS setup.

The API is versioned under /api/v1. Liveness and readiness are /api/v1/health/live and /api/v1/health/ready. Interactive API docs should be disabled or access-restricted at the production ingress; this initial foundation does not yet implement an authenticated OpenAPI UI policy.

LAB_ADMIN and SUPER_ADMIN may permanently remove a device with `DELETE /api/v1/devices/{device_id}` using the administrator session cookie and `X-CSRF-Token`. The server revokes its credential and writes a `device.delete` audit snapshot in the deletion transaction, cascades device-owned records and room assignments, closes the active agent socket, and publishes a `device.deleted` SSE invalidation. Audit events remain queryable after device removal. A deleted device must enroll and be approved again to reconnect.

After admin approval, each device has an active Ed25519 public-key credential. The client obtains POST /api/v1/agent/challenge, signs the canonical UTF-8 message `labguard.device.auth.v1\\n{device_uuid}\\n{challenge_uuid}\\n{sha256_hex(nonce)}`, and exchanges it at POST /api/v1/agent/ticket. The returned random ticket is short lived and single use, sent in the WSS Authorization header (never in the URL). The connection requires client.hello first, then accepts client.heartbeat and client.telemetry with correlated acknowledgements. Telemetry is associated with the device authenticated by its ticket and does not update heartbeat status or administrative device fields. Viewer-authenticated reads are GET /api/v1/devices/{id}/telemetry, GET /api/v1/devices/{id}/telemetry/history, and GET /api/v1/telemetry/summary. Device status and last seen are server receipt time; a dropped connection becomes OFFLINE only after the configured heartbeat timeout. A Super Admin can revoke a device credential at POST /api/v1/devices/{id}/credential/revoke.

Software inventory adds `client.software_inventory` to that same WSS envelope; the payload carries protocol inventory version 1, collection UUID/time, batch index/count, status, digest, bounded error codes, and at most 100 normalized entries. The server derives device identity only from the authenticated ticket. Each batch receives an acknowledgement; the dashboard receives a metrics-free `software.inventory` SSE invalidation after a complete collection. Manual refresh uses `server.software_inventory.refresh` with a server-generated request UUID matched to its pending server-side request. Viewer+ roles can read GET `/api/v1/devices/{id}/software`, `/api/v1/software`, `/api/v1/software/summary`, and `/api/v1/software/{software_key}/installations`; LAB_ADMIN+ with CSRF can POST `/api/v1/devices/{id}/software/refresh`.

Individual software jobs are persisted and delivered over the authenticated WSS session using `server.software_job.offer` and client lifecycle events; the dashboard receives `software.job` invalidations. LAB_ADMIN+ WinGet searches execute on an online Windows client over the authenticated WSS session, not on the server. A single-device search runs on that device; a search without a device target (including bulk deployment) uses a randomly selected online client. Search results are cached in server memory for 15 minutes and are required for direct exact-ID installs and catalog imports. Installation jobs still execute locally on each selected endpoint; a bulk search client is only the search source. The server therefore does not need WinGet installed, but WinGet search requires an online Windows client with WinGet available. Direct installs persist and audit the job without creating a catalog row. This remains one device per job; offline devices remain pending until delivery or expiry. Installed software inventory is held in process memory only while each authenticated agent session is connected and is cleared on disconnect or server restart. Its live entries expose only the safe `uninstaller_type` capability (`MSI` or `EXE`); executable paths and raw registry commands remain on the endpoint. `SOFTWARE_JOB_MAX_RUNTIME_SECONDS` defaults to 1800 and is bounded from 60 to 7200. Uninstall requires an item from the current live inventory with an exact supported identity/scope and no longer requires catalog approval. Per-device GUI installs use explicitly uploaded EXE/MSI/MSIX files. GUI uninstalls use an exact selected registry identity and carry no executable path or raw registry command in the job payload; the endpoint resolves MSI or EXE launch data locally. Both use active-session UI automation and administrator-reviewed decisions. Fleet-wide GUI deployment remains unsupported. LLM assistance remains disabled; the archived implementation is in `../deprecated/server/deprecated/llm/`. The agent never accepts arbitrary executable paths, download URLs, shell commands, or raw registry uninstall strings. See `../docs/LabGuard_Development_State.md` for execution restrictions and manual verification.

LAB_ADMIN+ can request managed RDP preparation for an online, enabled, approved endpoint. Migration 0008 stores and audits the request; migration 0009 stores the automatically detected active-console username reported over the typed WSS result. The same detected `COMPUTER\\user` is included in system telemetry and shown with the hostname in device information. No username setting is needed. The dashboard prefills the detected account in the downloaded `.rdp` file when available. The client prepares a 60-minute listener/firewall lease or reports a bounded failure. RDP traffic goes directly from the admin PC to the endpoint and is not proxied through the server. Windows passwords are not handled by LabGuard. The endpoint restores previous listener and blank-password policy values and removes its own local-subnet Domain/Private firewall rules when the lease expires.

Remote Screen remains view-only and rejects WebRTC offers containing an input data channel. Interactive Remote Desktop uses a separate in-memory session, signaling command, and `labguard-input` data channel, while reusing H.264 video capture and transport. Starting requires an explicit LAB_ADMIN+ confirmation and is audit logged; signaling is tied to the initiating administrator and sessions stop independently or expire after 60 minutes. The original managed Windows RDP handoff remains available as a separate alternative. Input messages are bounded and validated at the server and client; input contents are not written to audit logs. Optional STUN/TURN settings support NAT traversal for Remote Desktop; without them, host candidates require directly routable paths. See `../docs/LabGuard_Remote_Desktop_Networking.md` for setup.

## Migrations

The squashed Alembic baseline is `migrations/versions/0026_live_system_inventory.py`; revisions `0027` through `0029` extend it, including OTA client delivery metadata. Apply the current bundle with `alembic upgrade head`; the app never creates schema automatically at startup. This supports fresh databases and databases already stamped at revision `0026_live_system_inventory`. Databases on an older revision must be upgraded using the prior release before switching to this bundle.

## Tests

~~~powershell
python -m pytest
~~~

The integration fixture uses SQLite and applies all Alembic migrations through head. PostgreSQL verification is environment-specific; use a disposable database before applying new migrations to any shared environment. Client tests are in `../labguard-client/tests`; use its test extra to run them.

The WSS integration test launches a local Uvicorn server and two real AgentClient instances. For local plaintext HTTP only, the client requires the explicit `allow_insecure_dev=True` option or CLI `--insecure-dev` flag.

## MVP notes

Administrator sessions are opaque, stored as hashes, expiring and revocable. Mutating browser requests require X-CSRF-Token. Roles are VIEWER, OPERATOR, LAB_ADMIN, SUPER_ADMIN. Enrollment requests consume one-use admin-created codes and stay pending until approval. Approved Ed25519 credentials authenticate one-use WSS tickets; revocation closes active sessions and quarantines the device. Grid coordinates are zero-based, unique per room, bounded by configured dimensions, and readable/editable through the room layout API. Administrative changes are written to audit_events in the same transaction.

## Process management

LAB_ADMIN+ can request a bounded process snapshot or PID-and-creation-time-bound `TERMINATE`/`KILL` for an online endpoint. Migration 0010 stores process requests/results and admin audits. Typed WSS events carry commands and bounded responses. Process username/executable details are exposed only through LAB_ADMIN+ routes. No free-form commands are accepted. On Windows psutil `terminate()` uses `TerminateProcess`, so it does not guarantee an application save/close prompt.

The Windows agent reports attached peripheral snapshots over the authenticated WSS session. Current presence and recent connection changes are held in process memory for the active session and cleared when it disconnects or the server restarts. The final baseline omits the former peripheral tables and their stored history. The device detail Peripheral activity tab shows the current online snapshot. The client hashes PnP identifiers and does not inspect drive contents.
