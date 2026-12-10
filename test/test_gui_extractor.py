"""Dump a window's accessible controls and state to a plain-text file."""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
import sys
from typing import Any
from unittest.mock import patch


DEFAULT_OUTPUT = Path(__file__).with_name("gui_extractor.txt")
_ELEMENT_INFO_FIELDS = (
    "name",
    "control_type",
    "automation_id",
    "class_name",
    "control_id",
    "handle",
    "process_id",
    "framework_id",
    "runtime_id",
    "access_key",
    "help_text",
    "is_control_element",
    "is_content_element",
    "is_enabled",
    "is_offscreen",
    "is_password",
    "native_window_handle",
    "rectangle",
)
_CONTROL_FIELDS = (
    "control_type",
    "friendly_class_name",
    "class_name",
    "control_id",
    "automation_id",
    "process_id",
    "handle",
    "window_text",
    "texts",
    "get_value",
    "is_visible",
    "is_enabled",
    "is_active",
    "is_minimized",
    "is_maximized",
    "is_dialog",
    "is_unicode",
    "is_keyboard_focusable",
    "has_keyboard_focus",
    "is_checked",
    "is_selected",
    "get_toggle_state",
    "get_check_state",
    "get_show_state",
    "get_selection",
    "selected_text",
    "get_items",
)
_UIA_STATE_FIELDS = (
    ("iface_toggle", "CurrentToggleState"),
    ("iface_selection_item", "CurrentIsSelected"),
    ("iface_selection", "CurrentCanSelectMultiple"),
    ("iface_selection", "CurrentIsSelectionRequired"),
    ("iface_value", "CurrentValue"),
    ("iface_range_value", "CurrentValue"),
    ("iface_range_value", "Minimum"),
    ("iface_range_value", "Maximum"),
    ("iface_range_value", "SmallChange"),
    ("iface_range_value", "LargeChange"),
    ("iface_expand_collapse", "CurrentExpandCollapseState"),
    ("iface_legacy_iaccessible", "CurrentState"),
    ("iface_legacy_iaccessible", "CurrentValue"),
    ("iface_legacy_iaccessible", "CurrentName"),
    ("iface_legacy_iaccessible", "CurrentRole"),
    ("iface_legacy_iaccessible", "CurrentDescription"),
    ("iface_legacy_iaccessible", "CurrentHelp"),
    ("iface_legacy_iaccessible", "CurrentDefaultAction"),
    ("iface_legacy_iaccessible", "CurrentKeyboardShortcut"),
    ("iface_window", "CurrentWindowVisualState"),
    ("iface_window", "CurrentWindowInteractionState"),
    ("iface_window", "CurrentIsModal"),
    ("iface_window", "CurrentIsTopmost"),
    ("iface_grid_item", "CurrentRow"),
    ("iface_grid_item", "CurrentColumn"),
    ("iface_grid_item", "CurrentRowSpan"),
    ("iface_grid_item", "CurrentColumnSpan"),
    ("iface_scroll", "CurrentHorizontalScrollPercent"),
    ("iface_scroll", "CurrentVerticalScrollPercent"),
)


def _read(obj: Any, attribute: str) -> Any:
    try:
        value = getattr(obj, attribute)
        return value() if callable(value) else value
    except AttributeError:
        return "<not exposed>"
    except Exception as exc:
        return f"<error {type(exc).__name__}: {exc}>"


def _read_path(obj: Any, *attributes: str) -> Any:
    for attribute in attributes[:-1]:
        try:
            obj = getattr(obj, attribute)
        except AttributeError:
            return "<not exposed>"
        except Exception as exc:
            return f"<error {type(exc).__name__}: {exc}>"
    return _read(obj, attributes[-1])


def _is_tree_item(control: Any) -> bool:
    friendly_name = _read(control, "friendly_class_name")
    element_info = _read(control, "element_info")
    control_type = _read(element_info, "control_type")
    return any(
        str(value).casefold() == "treeitem"
        for value in (friendly_name, control_type)
    )


def _native_tree_item_image_index(control: Any) -> int | str:
    try:
        tree_control = control.tree_ctrl
        item_handle = control.elem
    except AttributeError:
        return "<not a native Win32 TreeView item>"

    try:
        import pywinauto.win32defines as win32defines
        import pywinauto.win32structures as win32structures
        from pywinauto.handleprops import is64bitprocess
        from pywinauto.remote_memory_block import RemoteMemoryBlock
        from pywinauto.sysinfo import is_x64_Python

        item_type = (
            win32structures.TVITEMW
            if is64bitprocess(tree_control.process_id()) or not is_x64_Python()
            else win32structures.TVITEMW32
        )
        item = item_type()
        item.mask = win32defines.TVIF_HANDLE | win32defines.TVIF_IMAGE
        item.hItem = item_handle

        remote_memory = RemoteMemoryBlock(tree_control)
        try:
            remote_memory.Write(item)
            succeeded = tree_control.send_message(
                win32defines.TVM_GETITEMW, 0, remote_memory
            )
            if not succeeded:
                return "<TVM_GETITEMW failed>"
            remote_memory.Read(item)
            return int(item.iImage)
        finally:
            del remote_memory
    except Exception as exc:
        return f"<error {type(exc).__name__}: {exc}>"


def _display(value: Any) -> str:
    if isinstance(value, (str, int, float, bool, type(None))):
        return repr(value)
    try:
        edges = tuple(
            getattr(value, edge) for edge in ("left", "top", "right", "bottom")
        )
    except AttributeError:
        edges = ()
    except Exception as exc:
        return f"<error {type(exc).__name__}: {exc}>"
    if edges:
        left, top, right, bottom = edges
        return f"left={left}, top={top}, right={right}, bottom={bottom}"
    if isinstance(value, (list, tuple, set)):
        return repr(list(value))
    return repr(value)


def _control_lines(control: Any, number: int) -> list[str]:
    lines = [f"Control {number}"]
    for attribute in _CONTROL_FIELDS:
        lines.append(f"  {attribute}: {_display(_read(control, attribute))}")

    element_info = _read(control, "element_info")
    lines.append("  element_info:")
    if isinstance(element_info, str) and element_info.startswith("<error "):
        lines.append(f"    unavailable: {element_info}")
    else:
        for attribute in _ELEMENT_INFO_FIELDS:
            lines.append(
                f"    {attribute}: {_display(_read(element_info, attribute))}"
            )

    lines.append("  UI Automation state:")
    for pattern, attribute in _UIA_STATE_FIELDS:
        value = _read_path(control, pattern, attribute)
        lines.append(f"    {pattern}.{attribute}: {_display(value)}")
    try:
        document_text = control.iface_text.DocumentRange.GetText(-1)
    except AttributeError:
        document_text = "<not exposed>"
    except Exception as exc:
        document_text = f"<error {type(exc).__name__}: {exc}>"
    lines.append(f"    iface_text.DocumentRange: {_display(document_text)}")

    if _is_tree_item(control):
        image_index = _native_tree_item_image_index(control)
        lines.append(f"  Win32 TreeView image index: {_display(image_index)}")

    try:
        rectangle = control.rectangle()
        lines.append(
            "  bounds: "
            f"left={rectangle.left}, top={rectangle.top}, "
            f"right={rectangle.right}, bottom={rectangle.bottom}, "
            f"width={rectangle.width()}, height={rectangle.height()}"
        )
    except AttributeError:
        lines.append("  bounds: <not exposed>")
    except Exception as exc:
        lines.append(f"  bounds: <error {type(exc).__name__}: {exc}>")
    return lines


def _window_title(window: Any) -> str:
    title = _read(window, "window_text")
    if isinstance(title, str) and title.startswith("<error "):
        return title
    return str(title).strip() or "(untitled window)"


def _window_handle(window: Any) -> int | None:
    handle = _read(window, "handle")
    if isinstance(handle, int):
        return handle
    element_info = _read(window, "element_info")
    handle = _read(element_info, "handle")
    return handle if isinstance(handle, int) else None


def _window_pid(window: Any) -> int | None:
    process_id = _read(window, "process_id")
    return process_id if isinstance(process_id, int) else None


def _choose_window(windows: list[Any], args: argparse.Namespace) -> Any | None:
    if args.hwnd is not None:
        matches = [window for window in windows if _window_handle(window) == args.hwnd]
    elif args.pid is not None:
        matches = [window for window in windows if _window_pid(window) == args.pid]
    elif args.window_title:
        matches = [
            window for window in windows
            if args.window_title.casefold() in _window_title(window).casefold()
        ]
    else:
        matches = list(windows)

    if not matches:
        print("No visible window matched the requested selector.", file=sys.stderr)
        return None
    if len(matches) == 1:
        return matches[0]

    print("Visible windows:")
    for index, window in enumerate(matches, start=1):
        handle = _window_handle(window)
        hwnd = f"0x{handle:X}" if handle is not None else "unavailable"
        print(
            f"  {index}. {_window_title(window)} "
            f"(PID={_window_pid(window)}, HWND={hwnd})"
        )
    while True:
        try:
            choice = input("Choose a window number, or Q to quit: ").strip().casefold()
        except EOFError:
            return None
        if choice in {"q", "quit"}:
            return None
        if choice.isdigit() and 1 <= int(choice) <= len(matches):
            return matches[int(choice) - 1]
        print(f"Enter a number from 1 to {len(matches)}, or Q to quit.")


def _dump_window(window: Any) -> str:
    handle = _window_handle(window)
    hwnd = f"0x{handle:X}" if handle is not None else "<unavailable>"
    lines = [
        "GUI window capture",
        f"Captured at: {datetime.now().astimezone().isoformat(timespec='seconds')}",
        f"Title: {_window_title(window)}",
        f"PID: {_window_pid(window)}",
        f"HWND: {hwnd}",
        "",
        "Window details:",
        *_control_lines(window, 0),
        "",
    ]
    controls = window.descendants()
    lines.append(f"Descendants: {len(controls)}")
    lines.append("")
    for number, control in enumerate(controls, start=1):
        lines.extend(_control_lines(control, number))
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    selector = parser.add_mutually_exclusive_group()
    selector.add_argument("--window-title", help="visible window title substring")
    selector.add_argument("--pid", type=int, help="process ID owning the window")
    selector.add_argument("--hwnd", type=lambda value: int(value, 0),
                          help="window handle (decimal or 0x-prefixed)")
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"path to the text output (default: {DEFAULT_OUTPUT})",
    )
    parser.add_argument(
        "--backend",
        choices=("uia", "win32"),
        default="uia",
        help="pywinauto accessibility backend (default: uia)",
    )
    args = parser.parse_args(argv)

    if sys.platform != "win32":
        print("The GUI extractor is for Windows.", file=sys.stderr)
        return 2
    if args.output.resolve() == Path(__file__).resolve():
        print("The output file must not overwrite this script.", file=sys.stderr)
        return 2
    try:
        from pywinauto import Desktop
    except ImportError:
        print(
            "Install the GUI extraction dependency with: py -m pip install pywinauto",
            file=sys.stderr,
        )
        return 2

    try:
        windows = Desktop(backend=args.backend).windows(visible_only=True)
    except Exception as exc:
        print(
            f"Could not enumerate visible windows: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 1

    window = _choose_window(windows, args)
    if window is None:
        return 1
    try:
        contents = _dump_window(window)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(contents + "\n", encoding="utf-8", newline="\n")
    except Exception as exc:
        print(f"Could not extract or save the window: {type(exc).__name__}: {exc}",
              file=sys.stderr)
        return 1
    print(f"Saved {_window_title(window)} to {args.output.resolve()}")
    return 0


def test_control_dump_includes_text_type_value_and_state() -> None:
    class FakeControl:
        element_info = type(
            "ElementInfo",
            (),
            {"control_type": "Button", "name": "Save", "automation_id": "saveButton"},
        )()
        iface_toggle = type("Toggle", (), {"CurrentToggleState": 1})()

        def window_text(self) -> str:
            return "Save changes"

        def get_value(self) -> str:
            return "current value"

        def is_enabled(self) -> bool:
            return True

        def has_keyboard_focus(self) -> bool:
            return False

    output = "\n".join(_control_lines(FakeControl(), 1))

    assert "control_type: 'Button'" in output
    assert "window_text: 'Save changes'" in output
    assert "get_value: 'current value'" in output
    assert "iface_toggle.CurrentToggleState: 1" in output


def test_uia_tree_item_reports_native_image_state_as_unavailable() -> None:
    class FakeTreeItem:
        friendly_class_name = "TreeItem"
        element_info = type("ElementInfo", (), {"control_type": "TreeItem"})()

    output = "\n".join(_control_lines(FakeTreeItem(), 1))

    assert "Win32 TreeView image index: '<not a native Win32 TreeView item>'" in output


def test_native_tree_item_image_index_reads_win32_item_image() -> None:
    class FakeRemoteMemory:
        def __init__(self, _tree_control: Any) -> None:
            self.item: Any = None

        def Write(self, item: Any) -> None:
            self.item = item

        def Read(self, _item: Any) -> None:
            return None

    class FakeTreeControl:
        def process_id(self) -> int:
            return 123

        def send_message(self, _message: int, _wparam: int, memory: FakeRemoteMemory) -> int:
            memory.item.iImage = 1
            return 1

    class FakeTreeItem:
        tree_ctrl = FakeTreeControl()
        elem = 456

    with (
        patch("pywinauto.remote_memory_block.RemoteMemoryBlock", FakeRemoteMemory),
        patch("pywinauto.handleprops.is64bitprocess", return_value=True),
        patch("pywinauto.sysinfo.is_x64_Python", return_value=True),
    ):
        assert _native_tree_item_image_index(FakeTreeItem()) == 1


if __name__ == "__main__":
    raise SystemExit(main())