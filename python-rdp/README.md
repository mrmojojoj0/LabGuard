# Python Remote Desktop (AnyDesk-style prototype)

Full documentation — UAC requirements, architecture, protocol, operations, troubleshooting, and how to extend the code — is in [DOCUMENTATION.md](DOCUMENTATION.md).

A small remote-desktop system in Python: one PC shares its screen and
accepts mouse/keyboard control, the other PC views and controls it.

## How it works

- `host.py` — run on the Windows PC you want to control. Captures the
  primary screen with `mss`, sends JPEG frames over a TCP socket, and
  replays incoming mouse/keyboard events with `pynput`.
- `client.py` — run on the PC you are sitting at. Shows the host screen
  in a Tkinter window and forwards your mouse and keyboard.
- `common.py` — the shared protocol: JSON-line control messages,
  length-prefixed JPEG frames, and a challenge-response password check
  (the password itself is never sent).
- `win_desktop.py` — Windows helpers for running elevated and following
  the input desktop (needed for UAC, see below).
- `service.py` — Windows service (LocalSystem) that launches `host.py`
  inside your logged-in session, so UAC prompts are visible remotely
  without weakening UAC. This is the AnyDesk-style setup, see below.

## Setup (both PCs)

```powershell
pip install -r requirements.txt
```

## Run

On the PC to be controlled:

```powershell
python host.py
```

Set a session password when asked. It prints an IP address like
`192.168.1.50`. If Windows Firewall asks, allow Python on **Private**
networks.

On your PC (same Wi-Fi):

```powershell
python client.py 192.168.1.50
```

Enter the same password. You should see the host screen and be able to
control it.

Useful host options:

```powershell
python host.py --view-only          # client can watch, not control
python host.py --fps 20 --quality 70
python host.py --max-width 1920     # sharper, uses more bandwidth
```

Testing on one PC: run the host with `--view-only` in one terminal and
`python client.py 127.0.0.1` in another. Without view-only the client
window shows itself inside itself and the mouse fights you.

## Security — read this

This is a **trusted-network prototype**. The password check is solid,
but the screen frames and keystrokes are **not encrypted yet**.

- Use it on your own Wi-Fi, or over a private network like Tailscale.
- Do **not** port-forward port 8765 on your router to the internet.
- Anyone with the password gets full control of the host PC.

## UAC prompts

The UAC prompt does not appear on your normal desktop. Windows switches
to a separate **secure desktop** ("Winlogon"), so a normal app captures a
frozen/black picture and its mouse/keyboard input never reaches the
prompt. This is by design — it stops malware from clicking "Yes" for you.
There are three levels of fix:

**1. Run the host as Administrator** (controls already-elevated windows,
but cannot click the UAC prompt itself -- see option 3 for why):

```powershell
python host.py --elevate
```

**2. The real AnyDesk way: install the service (now built in).**
`service.py` runs as LocalSystem and launches `host.py` as LocalSystem
inside your active session (by duplicating winlogon's token), so the
agent can follow Windows onto the secure desktop. UAC stays fully on —
no registry change. First copy this folder somewhere only administrators
can edit, e.g. `C:\Program Files\PythonRDP` — the service runs these
scripts as LocalSystem, so anyone who can edit them would get SYSTEM.
Then, in an **Administrator** PowerShell, in that folder:

```powershell
pip install -r requirements.txt
python -m pywin32_postinstall -install
python service.py setup                  # set password -> config.json
python service.py --startup auto install
python service.py start
```

Then connect with `client.py` as usual, using the password from setup.
The host now also starts at boot and follows you across logoff/logon and
the lock screen. Manage it with `python service.py stop` /
`python service.py remove`. Logs land in `service.log` and `host.log`
next to the scripts if anything misbehaves.

Notes:

- `config.json` stores only a derived key, never your password, and
  setup restricts it to SYSTEM + Administrators. That key is still
  password-equivalent for this protocol, so don't loosen its permissions
  or share the file.
- Do not register `host.py` itself as a service — services run in
  isolated Session 0 and cannot see your screen. That is exactly what
  `service.py` works around.
- Quick one-off test without installing anything, from an admin terminal
  with Sysinternals PsExec: `psexec -s -i python C:\path\to\host.py`

**3. Not a fix: showing UAC on the normal desktop.** Setting
`PromptOnSecureDesktop` to `0` makes the prompt *visible* to a normal or
elevated host, but it stays read-only. The prompt (`consent.exe`) runs as
SYSTEM at System integrity, above Administrator (High), and Windows UIPI
silently drops synthetic clicks/keys sent upward -- so neither a user
host nor an admin host can click it, on either desktop. Only a
LocalSystem host (option 2) matches its level. If you set that registry
value earlier, restore it (`/d 1`):

```powershell
reg add HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System /v PromptOnSecureDesktop /t REG_DWORD /d 1 /f
```

The lock screen and Ctrl+Alt+Del screen are on the secure desktop too,
so they behave the same way.

## Known limits

- Primary monitor only; no audio, clipboard, or file transfer yet.
- UAC/lock-screen access needs the service setup above (option 2).
- The password protocol changed in this version (derived key), so use
  this folder's `client.py` and `host.py` together — an old client
  cannot log in to a new host, and vice versa.
- JPEG frames are simple but bandwidth-hungry compared to a real video
  codec.

## Next steps toward real AnyDesk

1. **Encryption** — wrap the socket in TLS (`ssl` module) with a
   self-signed certificate, or use a Noise/libsodium channel.
2. **IDs + relay server** — AnyDesk's magic is connecting by a short ID
   from anywhere. That needs a small always-on server both PCs connect
   out to, which pairs them and relays traffic when a direct
   peer-to-peer connection (NAT hole-punching) fails.
3. **Better video** — send only changed regions, or encode H.264
   (e.g. via `av`/PyAV) instead of full JPEG frames.
4. **Extras** — clipboard sync, file transfer, multi-monitor, an
   accept/deny prompt on the host, and packaging as an `.exe` with
   PyInstaller.
