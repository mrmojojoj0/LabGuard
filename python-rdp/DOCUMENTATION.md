# Python Remote Desktop — Documentation

An AnyDesk-style remote-desktop system written in Python. One Windows PC
(the **host**) shares its screen and accepts mouse/keyboard control; another
PC (the **client**) views and controls it. The defining feature of this
design is full **UAC control**: the client can see *and click* Windows UAC
prompts, the lock screen, and other secure-desktop screens, without
weakening UAC.

> **Status:** working prototype for a trusted network (your own LAN or a
> private network such as Tailscale). Screen frames and keystrokes are
> **not encrypted yet**. Do not port-forward it to the internet. See
> [Security model and limitations](#security-model-and-limitations).

---

## Contents

1. [Architecture](#architecture)
2. [Components](#components)
3. [The UAC requirement](#the-uac-requirement)
4. [System requirements](#system-requirements)
5. [Installation](#installation)
6. [Configuration](#configuration)
7. [Protocol](#protocol)
8. [How UAC control works, step by step](#how-uac-control-works-step-by-step)
9. [Security model and limitations](#security-model-and-limitations)
10. [Operations](#operations)
11. [Troubleshooting](#troubleshooting)
12. [Extending the code](#extending-the-code)
13. [Testing checklist](#testing-checklist)
14. [Glossary](#glossary)

---

## Architecture

```
CLIENT PC                                   HOST PC (Windows)
┌──────────────────┐                        ┌────────────────────────────────┐
│ client.py        │   TCP port 8765        │ service.py  (LocalSystem,      │
│  - Tkinter window│ ─────────────────────► │              Session 0)        │
│  - sends mouse/  │   JPEG frames ◄─────── │      │ launches + supervises   │
│    keyboard JSON │   control JSON ──────► │      ▼                         │
└──────────────────┘                        │ host.py agent (LocalSystem,    │
                                            │   inside the logged-in session)│
                                            │  - captures screen (mss)       │
                                            │  - replays input (pynput)      │
                                            │  - follows the input desktop   │
                                            │    (win_desktop.py)            │
                                            └────────────────────────────────┘
```

The split between `service.py` and `host.py` is the heart of the design.
A Windows service runs as LocalSystem but in isolated **Session 0**, where
it cannot see anyone's screen. So the service does not capture anything
itself; it launches `host.py` as LocalSystem *inside the active console
session* and supervises it (restart on crash, follow logoff/logon and
session changes).

## Components

| File | Runs where | Responsibility |
|---|---|---|
| `service.py` | Host, as a Windows service (LocalSystem, Session 0) | Setup (`config.json`), launching/supervising the agent in the active session by duplicating `winlogon.exe`'s token, logging to `service.log` |
| `host.py` | Host, as LocalSystem in the user session (or manually) | Password auth, screen capture to JPEG frames, mouse/keyboard replay, login throttling, logging to `host.log` in service mode |
| `win_desktop.py` | Host | Admin/SYSTEM detection, elevation relaunch, following the input desktop (`OpenInputDesktop` + `SetThreadDesktop`) |
| `client.py` | Client PC | Tkinter viewer window, forwards mouse/keyboard events, warns if the host is not SYSTEM |
| `common.py` | Both | Shared protocol: JSON-line messages, length-prefixed frames, password key derivation and challenge-response |
| `check_uac.py` | Host (diagnostic) | Reports user, elevation, integrity level, secure-desktop setting, and a verdict |
| `config.json` | Host (created by setup) | Derived password key, port, Python path. ACL-restricted to SYSTEM + Administrators |

## The UAC requirement

### The problem

Two separate Windows protections make UAC hard for remote-desktop tools:

1. **The secure desktop.** By default (`PromptOnSecureDesktop = 1`), the
   UAC prompt does not appear on the normal desktop. Windows switches to a
   separate desktop named **Winlogon**. An app attached to the normal
   desktop captures a frozen or black picture, and its synthetic input
   never reaches the prompt. The lock screen and Ctrl+Alt+Del screen work
   the same way.

2. **Integrity levels and UIPI.** Every process runs at an integrity
   level. The UAC prompt (`consent.exe`) runs as **SYSTEM** at *System*
   integrity — above Administrator (*High*), which is above a normal user
   (*Medium*). User Interface Privilege Isolation (UIPI) silently drops
   synthetic mouse/keyboard input sent from a lower level to a higher one.
   There is no error; the clicks simply never arrive. This produces the
   classic symptom: **the prompt is visible but read-only**.

### What does *not* fix it

- **Running the host as Administrator.** That controls already-elevated
  windows, but Administrator (High) is still below `consent.exe`
  (System), so UAC clicks are still dropped.
- **Setting `PromptOnSecureDesktop` to `0`.** This shows the prompt on the
  normal desktop, so a normal or admin host can *see* it — but it stays
  read-only for the integrity reason above, and it weakens UAC (other
  software could spoof or click the prompt). Do not use this as the fix;
  if you set it while experimenting, restore it to `1`.
- **Disabling UAC.** Never necessary for this design, and it removes a
  real protection.

### The three core requirements

UAC control works only when **all three** hold:

1. **The host agent runs as LocalSystem**, matching `consent.exe`'s
   integrity level, so UIPI does not drop its input.
2. **The agent runs inside the interactive (logged-in) session**, not
   Session 0, so it can see and interact with the user's desktop. A
   LocalSystem service achieves this by launching the agent into the
   active console session.
3. **The agent follows the input desktop.** Both the capture thread and
   the input thread must attach to whichever desktop currently has input
   (`OpenInputDesktop` + `SetThreadDesktop`) — the normal desktop
   normally, the Winlogon secure desktop during UAC/lock/Ctrl+Alt+Del.
   Each thread must do this itself; desktop attachment is per-thread.
   After a switch, screen-capture device contexts must be recreated.

Miss any one of the three and UAC becomes invisible or read-only. The
client has **no** special requirements: it only sends coordinates and key
events over the network, and Windows judges the privilege of the host
process that creates the actual input.

A fourth, implementation-level requirement cost real debugging time:
**declare ctypes prototypes for every handle-based Windows API call.**
Without `argtypes`/`restype`, ctypes passes and returns `HANDLE`s as
32-bit integers, truncating them on 64-bit Windows. `GetCurrentProcess()`
returns the pseudo-handle `-1`; truncated, it became an invalid handle
and `OpenProcessToken` failed with a misleading "error 0". Load DLLs with
`ctypes.WinDLL(name, use_last_error=True)` so error codes are real.

## System requirements

### Host PC

- Windows 10/11 (the service/UAC design is Windows-only)
- Python 3.10+ installed **outside a virtual environment** for the
  service. A venv is fine for the client and for manually-run host
  testing, but not for the service: pywin32's post-install step must not
  run in a venv, SYSTEM needs reliable access to the interpreter,
  packages, and DLLs, and a user-writable venv that SYSTEM executes from
  is a privilege-escalation hole. An all-users Python install is ideal; a
  per-user install can work if SYSTEM can read it.
- Packages: `mss`, `Pillow`, `pynput`, `pywin32` (see `requirements.txt`)
- Scripts in a folder only administrators can edit, e.g.
  `C:\Program Files\python-rdp`. The service runs them as SYSTEM, so
  anyone who can edit them gets SYSTEM.
- Firewall: allow the host port (default 8765) on **Private** networks
- UAC left enabled, `PromptOnSecureDesktop = 1` (the default)

### Client PC

- Python 3.10+ with `Pillow` (Tkinter is in the standard library).
  A venv is fine here.
- `client.py` and `common.py` from the **same version** as the host. The
  password protocol changed during development (derived key); mismatched
  versions fail login with "Wrong password" even when the password is
  right.
- No administrator rights, registry changes, or other setup.

## Installation

### Service mode (full UAC control)

Copy the project folder to `C:\Program Files\python-rdp`, open PowerShell
**as Administrator** in that folder, and run each step in order. Each step
depends on the previous one; if a step errors, stop and fix it before
continuing.

```powershell
py -m pip install -r requirements.txt
py -m pywin32_postinstall -install
py service.py setup
py service.py --startup auto install
py service.py start
Get-Service PythonRdpHost
```

- `setup` asks for a remote-access password of **at least 12 characters**
  (the service listens all the time and grants full control), writes
  `config.json`, and restricts it to SYSTEM + Administrators.
- If `pywin32_postinstall` reports "No module named", pywin32 is not
  installed in that Python: run `py -m pip install --upgrade pywin32`
  first, using the same `py` launcher throughout.
- The service starts at boot (`--startup auto`), launches the agent when
  someone is at the console, and follows logoff/logon and lock/unlock.

Then connect from the client PC:

```powershell
python client.py 192.168.1.50
```

using the host's IP address and the setup password.

### Manual mode (no service, no UAC clicking)

For quick testing on a LAN:

```powershell
python host.py            # prompts for a session password (6+ characters)
python host.py --elevate  # relaunch as Administrator (controls elevated
                          # windows, but UAC prompts stay read-only)
python host.py --view-only
```

Manual mode is also how you test changes before reinstalling the service.
Stop any manual host before starting the service, or they will fight over
port 8765.

## Configuration

### `config.json` (service mode, created by `service.py setup`)

```json
{
  "password_hash": "<64 hex chars: derived key, never the password>",
  "port": 8765,
  "python_exe": "C:\\path\\to\\python.exe"
}
```

- `password_hash` is a derived key (`SHA-256("python-rdp-v1:" + password)`).
  It is still **password-equivalent for this protocol**: anyone who reads
  it can log in. Keep the ACL at SYSTEM + Administrators and never share
  the file.
- `python_exe` is recorded during setup because inside the service,
  `sys.executable` is `pythonservice.exe`, which cannot run `host.py`.
- To change the password or port, stop the service, re-run
  `py service.py setup`, and start it again. When updating the code,
  copy new files over the folder but **keep `config.json`**.

### Host options

| Option | Default | Meaning |
|---|---|---|
| `--port` | 8765 | TCP port to listen on |
| `--fps` | 15 | Maximum frames per second |
| `--quality` | 60 | JPEG quality (1–95) |
| `--max-width` | 1280 | Downscale frames wider than this |
| `--view-only` | off | Client can watch but not control |
| `--elevate` | off | Relaunch as Administrator if not already |
| `--config` | — | JSON config file (service mode) |
| `--log-file` | — | Append stdout/stderr to a file (service mode) |

## Protocol

Transport is a single TCP connection (default port 8765) carrying two
kinds of traffic: JSON-line control messages and length-prefixed JPEG
frames. The connection is **not encrypted** in the current version.

### Authentication

1. Host sends `{"type": "auth_challenge", "nonce": "<32 hex chars>"}`.
2. Client derives `key = SHA-256("python-rdp-v1:" + password)` and replies
   `{"type": "auth", "response": "<HMAC-SHA256(key, nonce) hex>"}`.
   The password itself is never sent.
3. Host compares with `hmac.compare_digest`. On success it sends
   `{"type": "auth_ok", "view_only": bool, "admin": bool, "system": bool}`
   so the client can warn when UAC will be read-only. On failure it sends
   `auth_failed` after a 1-second delay; **5 failures from one IP lock
   that IP out for 60 seconds**.

### Screen frames (host → client)

Each frame is a 4-byte big-endian length followed by that many bytes of
JPEG. The host captures the primary monitor with `mss`
(`mss.MSS()` on current versions; `mss.mss()` is the deprecated old name),
downscales to `--max-width`, and encodes at `--quality`, up to `--fps`.
Frames larger than 20 MB are rejected by the client.

### Control messages (client → host)

One JSON object per line. Mouse coordinates are **normalized** to
`0.0–1.0` across the host screen, so client window size does not matter.

| `type` | Fields | Meaning |
|---|---|---|
| `mouse_move` | `x`, `y` | Move pointer (throttled to ~33/sec by the client) |
| `mouse_down` / `mouse_up` | `x`, `y`, `button` (`left`/`middle`/`right`) | Press/release button |
| `scroll` | `x`, `y`, `dx`, `dy` | Scroll wheel steps |
| `key_down` / `key_up` | `key` | `char:<c>` for characters, or a special name: `enter`, `esc`, `tab`, `space`, `backspace`, `delete`, `shift`, `ctrl`, `alt`, `win`, arrows, `home`, `end`, `page_up`, `page_down`, `caps_lock`, `f1`–`f12` |

The host replays input with `pynput` and tracks pressed keys/buttons so
it can release everything if the client disconnects mid-press (no stuck
keys). One client is served at a time.

## How UAC control works, step by step

1. The service starts at boot as LocalSystem in Session 0 and waits for an
   active console session (`WTSGetActiveConsoleSessionId`).
2. It enables the privileges it needs (`SeDebugPrivilege`,
   `SeTcbPrivilege`, `SeAssignPrimaryTokenPrivilege`,
   `SeIncreaseQuotaPrivilege`), finds `winlogon.exe` in that session, and
   duplicates its token — `winlogon` already runs as LocalSystem in the
   interactive session.
3. With `CreateProcessAsUserW` (desktop `winsta0\default`), it launches
   `host.py --config config.json --log-file host.log` as LocalSystem
   inside the user's session. It supervises the agent: relaunch after a
   crash (with a pause so a crashing agent cannot spin the CPU), move it
   when the console session changes, stop it when the service stops.
4. The agent authenticates the client, then runs two threads:
   - **Capture thread:** before each frame, follow the input desktop;
     if it changed, recreate the `mss` capture object (device contexts
     belong to the old desktop) and continue. Grab failures during a
     desktop switch are skipped and retried.
   - **Input thread:** before replaying each event, follow the input
     desktop, so synthetic input lands on the desktop that has focus.
5. When a UAC prompt appears, Windows switches input to the Winlogon
   secure desktop. Both threads follow, so the client sees the prompt and
   its clicks/keys are delivered by a SYSTEM process — UIPI allows them.
   When the prompt closes, both threads follow back to the normal desktop.

## Security model and limitations

**What protects you now**

- Password challenge-response; the password is never sent or stored.
- Login throttling and per-IP lockout.
- `config.json` ACL-restricted to SYSTEM + Administrators.
- Scripts in an admin-only folder, so normal users cannot tamper with
  code that runs as SYSTEM.

**Limitations — read before extending**

- **No encryption.** Frames and keystrokes (including anything typed into
  the remote PC) are readable by anyone who can observe the network.
  Trusted LAN or Tailscale only; never port-forward.
- The derived key in `config.json` is password-equivalent, and the
  derivation is a single fast SHA-256, so a leaked config invites offline
  guessing. Use a long password; see the encryption extension below for
  the proper fix.
- Anyone with the password gets full SYSTEM-level control, including
  approving UAC prompts. There is no accept/deny prompt on the host yet.
- Primary monitor only; no audio, clipboard, or file transfer yet.
- JPEG frames are bandwidth-hungry compared to a real video codec.
- The client is a plain Tkinter window; there is no installer or code
  signing yet.

## Operations

```powershell
py service.py start      # start the service
py service.py stop       # stop it (also stops the agent)
py service.py restart
py service.py remove     # uninstall the service (config.json remains)
Get-Service PythonRdpHost
Get-Content .\service.log -Tail 20
Get-Content .\host.log -Tail 20
python check_uac.py      # diagnose elevation / secure-desktop state
```

**Updating the code:** stop the service, copy the new files over
`C:\Program Files\python-rdp` **keeping `config.json`**, then start the
service. Update `client.py` + `common.py` on the client PC at the same
time if the protocol changed.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| UAC prompt visible but clicks/keys do nothing | Host below SYSTEM integrity (user or admin); UIPI drops input | Use the service host. Admin + `PromptOnSecureDesktop=0` does not fix this |
| UAC prompt invisible / frozen picture | Host not following the secure desktop, or not SYSTEM | Service host; check `host.log` for desktop-switch messages |
| "The specified service does not exist" on start | `setup`/`install` never succeeded | Run setup (12+ char password), then install, then start — in order |
| `No module named pywin32_postinstall` | pywin32 not installed in that Python | `py -m pip install --upgrade pywin32`, same `py` throughout |
| `OpenProcessToken(self) failed (error 0)` repeating in `service.log` | Old build without ctypes prototypes; handles truncated on 64-bit | Update to the fixed build; stop the service first |
| "Cannot listen on port 8765" | Manual host or another agent already running | Stop the other host/service instance |
| Client says "Wrong password" with the right password | Client/host version mismatch (`common.py` changed) | Use `client.py` + `common.py` from the same zip as the host |
| `DeprecationWarning: mss.mss is deprecated` | Old `host.py` using the renamed constructor | Update `host.py`; current code uses `mss.MSS()` with fallback |
| Service starts then stops, agent never launches | Python/packages not accessible to SYSTEM (venv, per-user paths, DLLs) | Use a non-venv Python SYSTEM can read; check `service.log` |
| `--elevate` window flashes and vanishes | Elevated copy crashed on startup | Current build relaunches via `cmd /k` so the error stays visible |

## Extending the code

### Principles

- **Respect the privilege boundary.** The host agent runs as SYSTEM.
  Anything the client sends is untrusted input to a SYSTEM process:
  validate every message type, field, size, and range; never execute
  client-supplied code, commands, or file paths without strict checks
  and explicit host-side consent.
- **Version the protocol.** Add a `protocol` field to the auth handshake
  before changing message shapes, so old clients fail with a clear
  "version mismatch" instead of "Wrong password".
- **Keep the three UAC requirements intact.** New capture or input code
  must run in threads that follow the input desktop, and anything that
  creates windows/hooks must be checked against desktop switching.
- **Declare ctypes prototypes** for every new Windows API call, and load
  DLLs with `use_last_error=True`.

### Adding a control message (worked pattern)

Example: clipboard text from client to host.

1. `common.py` — document the message; add size limits next to the frame
   limit. For large payloads, prefer a length-prefixed binary channel
   like frames instead of giant JSON lines.
2. `client.py` — send `{"type": "clipboard_set", "text": ...}` from a UI
   action; cap the size before sending.
3. `host.py` — handle it in `handle_input` (or a sibling handler):
   validate type/length, then apply it. Remember the input thread is
   attached to the current input desktop; clipboard access is
   desktop-scoped, so test it during UAC/lock screens too.
4. Decide the security story: clipboard sync can leak passwords both
   ways. Make it opt-in in config, and consider view-only interaction.
5. Update this document's protocol table and the testing checklist.

### Encryption (highest priority)

Wrap the TCP socket in TLS so frames and keystrokes are confidential and
the host is authenticated:

- Generate a self-signed certificate during `service.py setup`, store the
  private key next to `config.json` with the same ACL, and print the
  certificate fingerprint for the user to verify on first client connect
  (trust-on-first-use pinning, like SSH).
- Host: `ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)`; wrap the accepted
  socket before the auth handshake. Client: `PROTOCOL_TLS_CLIENT` with
  the pinned fingerprint/certificate instead of public CA verification.
- Keep the password auth inside TLS (defense in depth), and upgrade the
  stored key derivation to a slow KDF (e.g. `hashlib.scrypt` or PBKDF2
  with a random salt stored in `config.json`).
- Bump the protocol version; refuse plaintext connections once TLS is on,
  or keep a clearly-labelled `--insecure` flag for LAN debugging only.

### AnyDesk-style ID and relay server

To connect from anywhere by a short ID instead of an IP address:

- Run a small always-on **rendezvous/relay server** (a VPS is enough).
  Host and client both connect *outbound* to it, which works through
  home routers/NAT without port-forwarding.
- The host registers its ID (derived from a persistent keypair, not a
  guessable number) and proves possession of the private key. The client
  asks the server to pair it with that ID; the server either brokers a
  direct peer-to-peer connection (NAT hole-punching, e.g. UDP + STUN) or
  relays the encrypted stream when direct connection fails.
- The relay must only ever see TLS-encrypted traffic. Add rate limiting,
  abuse controls, and signed host identities before exposing this to the
  internet — an always-on SYSTEM agent reachable by ID is a high-value
  target.

### Video performance and multi-monitor

- Send only changed regions (dirty rectangles) instead of full JPEG
  frames, or encode H.264 (e.g. PyAV/`av`) for far lower bandwidth.
- Adapt `--fps`/`--quality` dynamically based on measured throughput and
  frame age; drop frames rather than queueing latency.
- Multi-monitor: enumerate `mss` monitors, add a `select_monitor`
  message, and keep coordinate normalization per-monitor. Re-check
  desktop following after monitor changes.
- Consider DXGI Desktop Duplication for lower-latency capture on Windows,
  noting its behavior across desktop switches must be re-validated.

### File transfer, audio, clipboard

- **File transfer:** chunked, length-prefixed, with per-file consent on
  the host, strict destination handling (no path traversal, no writing
  into system folders by default), size limits, and integrity hashes.
  Never let the client choose an absolute path unchecked — the agent is
  SYSTEM.
- **Audio:** capture host output (WASAPI loopback) and stream Opus;
  treat as optional and off by default.
- **Clipboard:** bidirectional text (and later images) with loop
  prevention (don't echo back what you just set) and an opt-in toggle.

### Host consent and session controls

- Accept/deny prompt on the host before control begins, with
  view-only vs. full-control choice and a visible "being controlled"
  indicator plus a disconnect hotkey. Note the prompt itself must work
  when the secure desktop is showing, or be deferred until it closes.
- Per-session permissions in config: allow clipboard/file transfer/UAC
  interaction separately. Unattended access (current behavior) should be
  an explicit opt-in with a strong password.

### Packaging and distribution

- Package host/service/client with PyInstaller, then a real installer
  (e.g. Inno Setup) that installs to `Program Files`, creates the
  service, sets ACLs and firewall rules, and registers uninstall.
- Code-sign the binaries; unsigned SYSTEM services trigger antivirus and
  SmartScreen friction.
- Configure service recovery options (restart on failure) in the
  installer, and plan updates so a new version can replace files without
  losing `config.json` or the host identity key.
- If Python-in-a-service becomes limiting, the natural evolution is a
  small native (C#/C++) agent with the same architecture: SYSTEM service,
  session agent, desktop following.

### Suggested roadmap order

1. TLS encryption + certificate pinning + slow password KDF
2. Protocol versioning and message validation hardening
3. Host accept/deny prompt and session permissions
4. Clipboard, then file transfer with consent
5. H.264/dirty-region video and multi-monitor
6. ID + relay server for internet access
7. Installer, code signing, auto-update

## Testing checklist

Run through this on a real Windows PC (ideally a VM snapshot you can roll
back) after any change to service, capture, input, or protocol code:

- [ ] Fresh install: setup → install → start; service Running; agent in
      `host.log` as LocalSystem; client connects with setup password
- [ ] Wrong password rejected; 5 failures lock the IP out for 60 seconds
- [ ] Normal desktop: mouse, clicks, scroll, typing, shortcuts (Ctrl+C)
- [ ] Elevated app (e.g. Task Manager as Administrator) is controllable
- [ ] **UAC prompt with `PromptOnSecureDesktop = 1`: visible and Yes/No
      clickable from the client; keyboard works in the prompt**
- [ ] Lock screen and Ctrl+Alt+Del screen visible and usable
- [ ] Log off / log on / switch user: agent follows to the new session
- [ ] Client disconnects mid-key-press: no stuck keys/buttons on host
- [ ] Service restart and PC reboot: agent comes back automatically
- [ ] Manual host and service do not run at the same time (port conflict
      message is clear)
- [ ] `check_uac.py` output matches reality in user/admin/SYSTEM runs
- [ ] Old client against new host fails with a clear version message
      (once protocol versioning exists)

## Glossary

- **LocalSystem / SYSTEM** — Windows' most privileged local account;
  services commonly run as it. Integrity level *System*.
- **Integrity level** — a label (Low/Medium/High/System) on processes and
  objects. Input and messages generally cannot flow from lower to higher.
- **UIPI** — User Interface Privilege Isolation; the mechanism that drops
  synthetic input sent upward across integrity levels.
- **Secure desktop (Winlogon desktop)** — the separate desktop used for
  UAC prompts, the lock screen, and Ctrl+Alt+Del.
- **Session 0** — the isolated session services run in since Windows
  Vista; no interactive user desktop there.
- **Console session** — the session of the user physically at the PC;
  the agent must run there to see and control the screen.
- **consent.exe** — the process that displays the UAC prompt; runs as
  SYSTEM, which is why only a SYSTEM host can click it remotely.
