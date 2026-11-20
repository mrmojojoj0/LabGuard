"""Windows installer UI Automation test engine.

Usage:
    py -u test.py --list
    py -u test.py --dry-run
    py -u test.py --run
    py -u test.py --run --pid 1234

Only use with installers you trust. UAC prompts require manual approval.
"""
import argparse
import logging
import re
import sys
import time
from pathlib import Path

try:
    import psutil
    from pywinauto import Desktop
except ImportError:
    print('Install dependencies: py -m pip install pywinauto pywin32 psutil', flush=True)
    raise SystemExit(1)

LOG = logging.getLogger('InstallerBot')
OPTIONS = {
    'path': True,
    # Select the affirmative license radio/checkbox when present.
    # Negative choices are never clicked.
    # License choices are handled exclusively by license_gate().
    'license': False,
    'all_users': False,
    'desktop_shortcut': False,
    'start_menu': False,
    'vscode_editor': True,
    'vscode_context': False,
}
NEGATIVE_LICENSE_PATTERNS = [
    # Explicit rejection / refusal wording. These are never clicked.
    r'\bi\s+do\s+not\s+accept\b',
    r'\bdo\s+not\s+accept\b',
    r'\bi\s+do\s+not\s+agree\b',
    r'\bdo\s+not\s+agree\b',
    r'\bi\s+reject(?:\s+(?:the\s+)?)?(?:license|licence|terms|conditions|agreement)?\b',
    r'\breject(?:\s+(?:the\s+)?)?(?:license|licence|terms|conditions|agreement)\b',
    r'\breject\b',
    r'\bdecline(?:\s+(?:the\s+)?)?(?:license|licence|terms|conditions|agreement)?\b',
    r'\bdisagree(?:\s+with)?(?:\s+(?:the\s+)?)?(?:license|licence|terms|conditions|agreement)?\b',
]
PATTERNS = {
    'path': [r'add .*\bpath\b', r'add .*environment variables?', r'\bpath\b environment variable'],
    'license': [
        # Only affirmative consent phrases; a bare 'license/terms/agreement'
        # label is not consent and must never be selected automatically.
        r'\bi\s+accept\b',
        r'\bi\s+agree\b',
        r'\baccept\s+(?:the\s+)?(?:license|licence|terms|conditions|agreement)\b',
        r'\bagree\s+to\s+(?:the\s+)?(?:license|licence|terms|conditions|agreement)\b',
    ],
    'all_users': [r'install for all users', r'for everyone', r'\ball users\b'],
    'desktop_shortcut': [r'desktop (?:icon|shortcut)', r'create a desktop icon'],
    'start_menu': [r'start menu shortcut', r'start menu folder'],
    'vscode_editor': [r'register code as an editor'],
    'vscode_context': [r'open with code', r'explorer (?:file|directory) context menu'],
}
BUTTON_PATTERNS = [
    # Never click an Agree/Accept button: license consent must be manual.
    ('next', r'^(?:next|continue|proceed)(?:\s*>+)?$'),
    ('install', r'^(?:install|install now|start installation|ready to install)$'),
    # Do not click generic Close controls; they may be window chrome.
    ('finish', r'^(?:finish|done|complete)$'),
]
DANGEROUS = re.compile(
    r'\b(?:cancel|uninstall|remove|restart|reboot|purchase|buy|trial|'
    r'reject|decline|disagree|back|repair)\b|'
    r'\bdo\s+not\s+(?:accept|agree)\b',
    re.I,
)
INSTALLER_NAME = re.compile(r'(setup|install|installer|wizard|msiexec|inno|nsis|burn)', re.I)


def setup_logging():
    LOG.setLevel(logging.INFO)
    LOG.handlers.clear()
    fmt = logging.Formatter('%(asctime)s | %(levelname)s | %(message)s', '%H:%M:%S')
    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(fmt)
    LOG.addHandler(stream)
    try:
        file_handler = logging.FileHandler(Path(__file__).with_name('installer_automation.log'), encoding='utf-8')
        file_handler.setFormatter(fmt)
        LOG.addHandler(file_handler)
    except OSError as exc:
        LOG.warning('Cannot create log file: %s', exc)


def norm(s):
    return re.sub(r'\s+', ' ', (s or '').replace('&', '')).strip().lower()


def process_name(pid):
    try:
        return psutil.Process(pid).name()
    except (psutil.Error, OSError):
        return ''


def children_of(pid):
    try:
        return {p.pid for p in psutil.Process(pid).children(recursive=True)}
    except (psutil.Error, OSError):
        return set()


def get_windows(desktop):
    try:
        return desktop.windows(visible_only=True)
    except Exception as exc:
        LOG.warning('Could not enumerate windows: %s', exc)
        return []


def discover(desktop, forced_pid=None, exe_name=None):
    matches = []
    for w in get_windows(desktop):
        try:
            pid = w.process_id()
            title = w.window_text().strip()
            proc = process_name(pid)
            if not title or not w.is_visible():
                continue
            if forced_pid is not None and pid != forced_pid:
                continue

            # Exact executable filename supplied by the user.
            if exe_name:
                wanted = Path(exe_name).name.lower()
                actual = proc.lower()
                if actual != wanted:
                    try:
                        actual = Path(psutil.Process(pid).exe()).name.lower()
                    except (psutil.Error, OSError):
                        pass
                if actual != wanted:
                    continue
            elif forced_pid is None and not (
                INSTALLER_NAME.search(title) or INSTALLER_NAME.search(proc)
            ):
                continue
            score = (5 if 'setup - ' in title.lower() else 0) + (3 if INSTALLER_NAME.search(proc) else 0)
            matches.append((score, w, pid, title, proc))
        except Exception:
            continue
    matches.sort(key=lambda item: item[0], reverse=True)
    return matches


def safe_controls(w):
    try:
        return w.descendants()
    except Exception as exc:
        LOG.warning('UIA controls inaccessible: %s', exc)
        return []


def control_type(c):
    try:
        return c.element_info.control_type
    except Exception:
        return ''


def control_label(c):
    try:
        label = c.window_text()
        if not label:
            label = c.element_info.name
        return norm(label)
    except Exception:
        return ''


def signature(w):
    # Static text and buttons often change when the installer advances.
    parts = []
    for c in safe_controls(w):
        label = control_label(c)
        if label:
            parts.append(f'{control_type(c)}:{label}')
    return (w.window_text(), tuple(parts))


def show_controls(w):
    LOG.info('Window: %s | PID %s | %s', w.window_text(), w.process_id(), process_name(w.process_id()))
    for c in safe_controls(w):
        label = control_label(c)
        if label and control_type(c) in ('Button', 'CheckBox', 'RadioButton', 'Text', 'Hyperlink'):
            LOG.info('  %-12s %s', control_type(c), label[:140])


def is_match(label, group):
    return any(re.search(p, label, re.I) for p in PATTERNS[group])


def toggle_state(c):
    try:
        if control_type(c) == 'CheckBox':
            return c.get_toggle_state()
        if control_type(c) == 'RadioButton':
            return 1 if c.is_selected() else 0
    except Exception:
        pass
    return None


def set_options(w, dry_run):
    actions = []
    for c in safe_controls(w):
        kind = control_type(c)
        if kind not in ('CheckBox', 'RadioButton'):
            continue
        label = control_label(c)
        if not label:
            continue

        # Never let generic option matching toggle a rejection/refusal choice.
        if any(re.search(p, label, re.I) for p in NEGATIVE_LICENSE_PATTERNS):
            LOG.info('Negative license option protected; skipping: %s', label)
            continue

        # License controls are managed only by license_gate(), never here.
        for group, wanted in OPTIONS.items():
            if group == 'license':
                continue
            if not wanted or not is_match(label, group):
                continue
            state = toggle_state(c)
            if state == 1:
                LOG.info('Already enabled: %s', label)
            elif state == 0:
                LOG.info('%s enable: %s', '[DRY RUN] Would' if dry_run else 'Will', label)
                if not dry_run:
                    try:
                        c.click_input()
                        time.sleep(0.3)
                        if toggle_state(c) != 1:
                            LOG.warning('Could not verify selection: %s', label)
                    except Exception as exc:
                        LOG.warning('Failed to enable %s: %s', label, exc)
                actions.append(label)
            else:
                LOG.warning('Unknown state, skipped: %s', label)
            break
    return actions


def license_choice_status(w):
    """Return (status, label) for an explicit negative license choice.

    Negative license choices are never clicked. If a negative checkbox/radio
    is selected, navigation is blocked. Static text is informational only.
    """
    for c in safe_controls(w):
        kind = control_type(c)
        if kind not in ("CheckBox", "RadioButton"):
            continue
        label = control_label(c)
        if not label or not any(re.search(p, label, re.I) for p in NEGATIVE_LICENSE_PATTERNS):
            continue
        state = toggle_state(c)
        if state == 1:
            return "rejected", label
        if state == 0:
            LOG.info('Negative license choice detected; will NOT select it: %s', label)
            return "negative_option_available", label
        return "unknown", label
    return "not_present", ""


def positive_license_selected(w):
    """Return True only when a positive license control is visibly selected."""
    found = False
    for c in safe_controls(w):
        if control_type(c) not in ("CheckBox", "RadioButton"):
            continue
        label = control_label(c)
        if not label or not is_match(label, "license"):
            continue
        # Do not accidentally treat negative wording as positive consent.
        if any(re.search(p, label, re.I) for p in NEGATIVE_LICENSE_PATTERNS):
            continue
        found = True
        if toggle_state(c) == 1:
            return True
    # None means no explicit positive consent control was exposed.
    return False if found else None


def license_gate(w, dry_run=False):
    """Select and verify the affirmative license control, never the negative one.

    If an installer exposes an affirmative radio button such as
    "I accept the agreement", click that control when it is not selected.
    Rejection controls are detected but are never clicked.
    """
    status, negative_label = license_choice_status(w)

    # A selected rejection choice is an unconditional stop.
    if status == "rejected":
        LOG.error("A negative license choice is selected (%s). Stopping.", negative_label)
        return False

    positive_controls = []
    for c in safe_controls(w):
        if control_type(c) not in ("CheckBox", "RadioButton"):
            continue
        label = control_label(c)
        if not label or not is_match(label, "license"):
            continue
        # Explicitly exclude all rejection/refusal wording.
        if any(re.search(p, label, re.I) for p in NEGATIVE_LICENSE_PATTERNS):
            continue
        positive_controls.append((c, label))

    if not positive_controls:
        if status in ("rejected", "negative_option_available", "unknown"):
            LOG.error(
                "License rejection option detected (%s), but no affirmative "
                "control is available. Stopping safely.", negative_label
            )
            return False
        # No explicit license-choice control on this page.
        return True

    # Prefer the first affirmative option in the installer's visual/control order.
    control, label = positive_controls[0]
    state = toggle_state(control)

    if state == 1:
        LOG.info("Affirmative license choice already selected: %s", label)
        return True

    if state != 0:
        LOG.error("Cannot determine affirmative license state (%s). Stopping.", label)
        return False

    if dry_run:
        LOG.info("[DRY RUN] Would select affirmative license option: %s", label)
        return True

    LOG.info("Selecting affirmative license option: %s", label)
    try:
        control.click_input()
        time.sleep(0.4)
        if toggle_state(control) == 1:
            LOG.info("Verified affirmative license selection: %s", label)
            return True
        LOG.error("Could not verify affirmative license selection: %s", label)
        return False
    except Exception as exc:
        LOG.error("Could not select affirmative license option %s: %s", label, exc)
        return False


def next_button(w):
    found = []
    for c in safe_controls(w):
        if control_type(c) != 'Button':
            continue
        label = control_label(c)
        if not label or DANGEROUS.search(label):
            continue
        try:
            if not c.is_enabled() or not c.is_visible():
                continue
        except Exception:
            continue
        for priority, (action, pattern) in enumerate(BUTTON_PATTERNS):
            if re.fullmatch(pattern, label, re.I):
                found.append((priority, action, label, c))
                break
    found.sort(key=lambda x: x[0])
    return found[0][1:] if found else None


def find_window(desktop, root_pid, known_pids, exe_name=None):
    known_pids.update(children_of(root_pid))
    # If the launcher exits, prefer any recognized installer window instead.
    windows = get_windows(desktop)
    candidates = []
    for w in windows:
        try:
            pid = w.process_id()
            title = w.window_text()
            proc = process_name(pid)
            if not title or not w.is_visible():
                continue
            related = pid in known_pids
            if exe_name:
                wanted = Path(exe_name).name.lower()
                actual = proc.lower()
                if actual != wanted:
                    try:
                        actual = Path(psutil.Process(pid).exe()).name.lower()
                    except (psutil.Error, OSError):
                        pass
                installer = actual == wanted
            else:
                installer = bool(INSTALLER_NAME.search(title) or INSTALLER_NAME.search(proc))

            # Prefer tracked processes; also match the explicit executable name.
            if related or installer:
                score = (20 if related else 0) + (5 if 'setup - ' in title.lower() else 0) + (2 if installer else 0)
                candidates.append((score, w))
        except Exception:
            continue
    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1] if candidates else None


def ocr_diagnostic(w):
    try:
        import mss
        import pytesseract
        from PIL import Image
        r = w.rectangle()
        with mss.mss() as sct:
            shot = sct.grab({'left': r.left, 'top': r.top, 'width': r.width(), 'height': r.height()})
        im = Image.frombytes('RGB', shot.size, shot.rgb)
        text = pytesseract.image_to_string(im)
        LOG.info('OCR text (diagnostic only):\n%s', text.strip() or '(nothing recognized)')
    except Exception as exc:
        LOG.info('OCR unavailable: %s', exc)


def main():
    parser = argparse.ArgumentParser(description='Windows installer automation test')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--run', action='store_true', help='Perform installer actions')
    mode.add_argument('--dry-run', action='store_true', help='Inspect without clicking (default)')
    mode.add_argument('--list', action='store_true', help='List installer windows')
    parser.add_argument('--pid', type=int, help='Target a specific installer PID')
    parser.add_argument('--exe-name', help='Exact running executable filename, e.g. FreeCAD_setup.exe')
    parser.add_argument('--ocr', action='store_true', help='Run OCR diagnostic if no UIA action is found')
    parser.add_argument('--max-steps', type=int, default=30)
    args = parser.parse_args()
    setup_logging()
    dry_run = not args.run
    LOG.info('Starting installer automation | mode=%s', 'DRY RUN' if dry_run else 'RUN')
    LOG.info('License policy: select the affirmative option only; never click rejection options.')
    desktop = Desktop(backend='uia')
    matches = discover(desktop, args.pid, args.exe_name)
    if args.list:
        if not matches:
            LOG.warning('No installer windows found. Open a setup wizard first.')
        for _, _, pid, title, proc in matches:
            LOG.info('PID=%s | %s | %s', pid, proc, title)
        return
    if not matches:
        LOG.error('No installer found. Try --list, --pid <PID>, or --exe-name <filename>.')
        return
    _, w, root_pid, title, proc = matches[0]
    LOG.info('Selected: PID=%s | %s | %s', root_pid, proc, title)
    known_pids = {root_pid}
    seen = set()
    for step in range(1, max(1, args.max_steps) + 1):
        w = find_window(desktop, root_pid, known_pids, args.exe_name)
        if w is None:
            LOG.info('Installer window no longer visible. Verify completion manually.')
            break
        LOG.info('========== STEP %d ==========', step)
        show_controls(w)
        # Check for an explicit rejection BEFORE changing any license control.
        if not license_gate(w, dry_run=dry_run):
            break
        set_options(w, dry_run)
        fp = signature(w)
        if fp in seen:
            LOG.warning('Repeated page detected. Stopping to avoid a loop.')
            break
        seen.add(fp)
        action = next_button(w)
        if action is None:
            LOG.warning('No safe button detected; stopping.')
            if args.ocr:
                ocr_diagnostic(w)
            break
        kind, label, button = action
        LOG.info('%s button: %s', '[DRY RUN] Would click' if dry_run else 'Clicking', label)
        if dry_run:
            LOG.info('Dry run inspects only the current page; cannot preview later pages without clicking.')
            break
        if kind == 'install':
            # Explicit --run authorizes the installation step.
            LOG.info('Starting installation.')
        try:
            button.click_input()
        except Exception as exc:
            LOG.error('Click failed: %s', exc)
            break
        if kind == 'finish':
            LOG.info('Finish/Close clicked. Verify installation success.')
            break
        changed = False
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            time.sleep(0.75)
            new_w = find_window(desktop, root_pid, known_pids, args.exe_name)
            if new_w is None:
                continue
            if signature(new_w) != fp:
                changed = True
                break
        if not changed:
            LOG.warning('Page did not change within timeout. Stopping.')
            break
    LOG.info('Session finished. Log: %s', Path(__file__).with_name('installer_automation.log'))


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print('\nStopped by user.', flush=True)
    except Exception:
        LOG.exception('Unexpected error')
        raise
