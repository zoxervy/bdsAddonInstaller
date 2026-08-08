"""
Interactive terminal pickers, keyboard/text navigation, server directory selection, and addon pickers.
"""
import os
import sys
from pathlib import Path
from typing import Optional

from .terminal import (
    c_bold, c_cyan, c_divider, c_err, c_gray, c_green, c_ok, c_yellow,
    clear_screen, display_len, pad_ansi, plural, short_path, strip_ansi, terminal_width,
    ui_badge, ui_help, ui_kv, ui_menu, ui_option, ui_panel, ui_status, ask,
    is_exit_choice, yes_no, UserExit
)
from ..core.transaction import safe_child_path, visible_folders
from ..core.manifest import clean_name, safe_world_name
from ..core.archive import (
    build_archive_hints, list_archives, is_pack_file, archive_installed_hint
)
from ..core.world import (
    addon_group_label, addon_kind_label, format_group_versions,
    group_uninstall_candidates, installed_pack_lookup,
    pack_source_label, source_suffix_for_items, get_installed_addons,
    imported_world_path, read_server_level_name
)


def get_key() -> str:
    """Read one key for the interactive picker."""
    if not sys.stdin.isatty():
        raise RuntimeError("Interactive keyboard input requires a TTY.")
    if sys.platform == "win32":
        import msvcrt
        key = msvcrt.getch()
        if key == b"\x03":
            raise KeyboardInterrupt
        if key in (b"\x00", b"\xe0"):
            ext = msvcrt.getch()
            if ext == b"H":
                return "up"
            if ext == b"P":
                return "down"
            return ""
        if key in (b"\r", b"\n"):
            return "enter"
        if key == b" ":
            return "space"
        try:
            return key.decode("utf-8", errors="ignore").lower()
        except UnicodeDecodeError:
            return ""

    import select
    import termios
    import tty
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        ch = sys.stdin.read(1)
        if ch == "\x03":
            raise KeyboardInterrupt
        if ch == "\x1b":
            seq = ""
            while len(seq) < 16 and select.select([sys.stdin], [], [], 0.02)[0]:
                seq += sys.stdin.read(1)
                if seq[-1:].isalpha() or seq[-1:] == "~":
                    break
            if seq and seq[0] in "[O" and seq[-1] == "A":
                return "up"
            if seq and seq[0] in "[O" and seq[-1] == "B":
                return "down"
            return ""
        if ch in ("\r", "\n"):
            return "enter"
        if ch == " ":
            return "space"
        return ch.lower()
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def server_binary_name() -> str:
    return "bedrock_server.exe" if sys.platform == "win32" else "bedrock_server"


def server_binary_path(server_dir: Path) -> Path:
    return server_dir / server_binary_name()


def windows_file_version(path: Path) -> Optional[str]:
    """Read Windows executable file version without starting the server."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        version_dll = ctypes.windll.version
        handle = wintypes.DWORD()
        size = version_dll.GetFileVersionInfoSizeW(str(path), ctypes.byref(handle))
        if not size:
            return None

        buffer = ctypes.create_string_buffer(size)
        if not version_dll.GetFileVersionInfoW(str(path), 0, size, buffer):
            return None

        value = ctypes.c_void_p()
        value_len = wintypes.UINT()
        if not version_dll.VerQueryValueW(buffer, "\\", ctypes.byref(value), ctypes.byref(value_len)):
            return None

        class VS_FIXEDFILEINFO(ctypes.Structure):
            _fields_ = [
                ("dwSignature", wintypes.DWORD),
                ("dwStrucVersion", wintypes.DWORD),
                ("dwFileVersionMS", wintypes.DWORD),
                ("dwFileVersionLS", wintypes.DWORD),
                ("dwProductVersionMS", wintypes.DWORD),
                ("dwProductVersionLS", wintypes.DWORD),
                ("dwFileFlagsMask", wintypes.DWORD),
                ("dwFileFlags", wintypes.DWORD),
                ("dwFileOS", wintypes.DWORD),
                ("dwFileType", wintypes.DWORD),
                ("dwFileSubtype", wintypes.DWORD),
                ("dwFileDateMS", wintypes.DWORD),
                ("dwFileDateLS", wintypes.DWORD),
            ]

        info = ctypes.cast(value, ctypes.POINTER(VS_FIXEDFILEINFO)).contents
        if info.dwSignature != 0xFEEF04BD:
            return None
        parts = [
            info.dwFileVersionMS >> 16,
            info.dwFileVersionMS & 0xFFFF,
            info.dwFileVersionLS >> 16,
            info.dwFileVersionLS & 0xFFFF,
        ]
        if not any(parts):
            return None
        return ".".join(map(str, parts))
    except Exception as e:
        import logging
        logging.getLogger(__name__).debug("Cannot read Windows file version from %s: %s", path, e)
        return None


def read_server_version_file(server_dir: Path) -> Optional[str]:
    """Read a simple version marker file when a server bundle provides one."""
    import re
    version_pattern = re.compile(r"\b\d+\.\d+(?:\.\d+){1,2}\b")
    for file_name in ("version.txt", "bedrock_server.version", "server_version.txt"):
        path = server_dir / file_name
        if not path.exists() or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        match = version_pattern.search(text)
        if match:
            return match.group(0)
    return None


def scan_binary_for_version(path: Path) -> Optional[str]:
    """Best-effort fallback for binaries that expose a readable version string."""
    import re
    version_pattern = re.compile(rb"\b1\.\d{1,3}\.\d{1,3}(?:\.\d{1,3})?\b")
    matches = set()
    try:
        with path.open("rb") as src:
            tail = b""
            for _ in range(64):
                chunk = src.read(256 * 1024)
                if not chunk:
                    break
                blob = tail + chunk
                matches.update(match.decode("ascii") for match in version_pattern.findall(blob))
                tail = blob[-32:]
    except OSError as e:
        import logging
        logging.getLogger(__name__).debug("Cannot scan server binary version from %s: %s", path, e)
        return None

    if not matches:
        return None
    return sorted(matches, key=lambda v: [int(p) for p in v.split(".")])[-1]


def detect_server_version(server_dir: Path) -> Optional[str]:
    """Return the Bedrock server version when it can be detected safely."""
    binary = server_binary_path(server_dir)
    return (
        read_server_version_file(server_dir)
        or windows_file_version(binary)
        or scan_binary_for_version(binary)
    )


def format_server_version(server_dir: Path) -> str:
    version = detect_server_version(server_dir)
    return f"v{version}" if version else "unknown"


def looks_like_server_dir(path: Path) -> bool:
    path = path.resolve()
    return (path / "server.properties").exists() or (path / server_binary_name()).exists()


def validate_server_dir(path: Path) -> Path:
    target = path.expanduser().resolve()
    if not target.exists():
        raise RuntimeError(f"Server folder does not exist: {target}")
    if not target.is_dir():
        raise RuntimeError(f"Server path is not a folder: {target}")
    if not looks_like_server_dir(target):
        raise RuntimeError(
            f"Folder does not look like a Bedrock server (missing server.properties or {server_binary_name()}): {target}"
        )
    return target


def choose_server_dir(default_search_root: Path) -> Path:
    """Choose a Bedrock server folder through an interactive menu."""
    current = default_search_root.resolve()
    while True:
        ui_menu("Server folder selection", [("Search Root", current)])
        ui_option("1", "Browse server folders in parent root", f"{current.name}/")
        ui_option("2", "Use parent folder directly as server", f"{current.name}/")
        ui_option("3", "Enter custom path")
        ui_option("0", "Exit")
        choice = ask("Select option", "1")

        try:
            if choice == "1":
                folders = [folder for folder in visible_folders(current) if looks_like_server_dir(folder)]
                if not folders:
                    ui_status("warn", f"No Bedrock server folders found in {current.name}/.")
                    ui_kv("Expected", "folder with server.properties or bedrock_server(.exe)")
                    ui_kv("Tip", "Use option 3 if the server is elsewhere.")
                    if looks_like_server_dir(current):
                        return current
                    continue
                print(c_divider("Available Bedrock server folders"))
                for idx, folder in enumerate(folders, 1):
                    try:
                        from bdsAddonInstaller.core.world import get_installed_addons
                        packs = get_installed_addons(folder)
                        if packs:
                            count_str = c_cyan(f"({len(packs)} pack{'s' if len(packs) != 1 else ''} found on disk)")
                        else:
                            count_str = c_gray("(no packs found)")
                    except Exception:
                        count_str = ""
                    ui_option(str(idx), f"{folder.name}  {count_str}")
                raw = ask("Select server folder", "1")
                try:
                    index = int(raw)
                except ValueError:
                    ui_status("warn", "Invalid choice.")
                    continue
                if 1 <= index <= len(folders):
                    return validate_server_dir(folders[index - 1])
                ui_status("warn", "Invalid choice.")
                continue

            if choice == "2":
                return validate_server_dir(current)

            if choice == "3":
                manual = ask("Server folder path", str(current))
                if not manual:
                    continue
                return validate_server_dir(Path(manual))

            if choice == "0":
                raise UserExit
        except RuntimeError as e:
            ui_status("err", str(e))


def ui_checkbox_row(index: int, text: str, selected: bool = False, cursor: bool = False, hint: str = "", order: Optional[int] = None) -> None:
    order_prefix = f"{order:<2}" if order is not None else "  "
    pointer = c_cyan("›") if cursor else " "
    check = c_green("[✓]") if selected else c_gray("[ ]")
    number = ui_badge(str(index), "muted")
    row_text = c_bold(text) if cursor else text
    suffix = ""
    if hint:
        clean_hint = hint
        lowered = clean_hint.lower()
        if "already installed" in lowered:
            clean_hint = clean_hint.replace("(already installed)", "").strip()
            suffix = f" {c_gray(clean_hint)} {ui_badge('INSTALLED', 'warn')}"
        elif "partially installed" in lowered:
            clean_hint = clean_hint.replace("(partially installed)", "").strip()
            suffix = f" {c_gray(clean_hint)} {ui_badge('PARTIAL', 'warn')}"
        else:
            suffix = f" {c_gray(clean_hint)}"
    line = f"  {order_prefix}{pointer} {check} {number} {row_text}{suffix}"
    if cursor:
        print(f"\033[7m{pad_ansi(strip_ansi(line), terminal_width() - 2)}\033[0m")
    else:
        print(line)


def choose_archive_location(server_dir: Path, default_search_root: Path) -> Path:
    cwd = default_search_root.resolve()
    while True:
        ui_menu("Addon source directory", [("Parent Root", cwd)])
        ui_option("1", "Browse parent project folders", f"{cwd.name}/")
        ui_option("2", "Scan server folder", f"{server_dir.name}/")
        ui_option("3", "Enter custom folder or file path")
        ui_option("0", "Exit")
        choice = ask("Select option", "1")

        if choice == "1":
            folders = visible_folders(cwd)
            if not folders:
                ui_status("warn", "No folders found in directory.")
                continue
            import sys as _sys
            from bdsAddonInstaller.core.archive import is_pack_file
            visible = []
            for i, folder in enumerate(folders, 1):
                print(f"\r  Scanning folders… {i}/{len(folders)}", end="", flush=True)
                try:
                    pack_count = sum(1 for f in folder.rglob("*") if f.is_file() and is_pack_file(f))
                except (PermissionError, OSError):
                    pack_count = 0
                if pack_count > 0:
                    visible.append((folder, pack_count))
            print(f"\r{' ' * 40}\r", end="", flush=True)
            if not visible:
                ui_status("warn", "No folders with addon files found.")
                continue
            print(c_divider(f"Project folders: {cwd.name}/ "))
            for idx, (folder, pack_count) in enumerate(visible, 1):
                count_str = c_cyan(f"({pack_count} file{'s' if pack_count != 1 else ''})")
                ui_option(str(idx), f"{folder.name}/  {count_str}")
            raw = ask("Select folder", "1")
            try:
                index = int(raw)
                if 1 <= index <= len(visible):
                    return visible[index - 1][0]
            except ValueError:
                pass
            ui_status("warn", "Invalid folder selection.")
            continue

        if choice == "2":
            return server_dir.resolve()

        if choice == "3":
            manual = ask("Addon folder or file path", str(cwd))
            if not manual:
                continue
            path = Path(manual).expanduser().resolve()
            if not path.exists():
                ui_status("err", f"Path does not exist: {path}")
                continue
            return path

        if choice == "0":
            raise UserExit


def render_checkbox_picker(candidates, selected, cursor, search_dirs, archive_hints, search_filter=""):
    clear_screen()
    scan_names = ", ".join(d.name for d in search_dirs if d.exists())

    # Apply search filter
    if search_filter:
        filtered_indices = [i for i, path in enumerate(candidates)
                          if search_filter.lower() in path.name.lower()]
        search_info = f"{len(filtered_indices)}/{len(candidates)} matches"
    else:
        filtered_indices = list(range(len(candidates)))
        search_info = plural(len(candidates), "file")

    ui_menu("Select addons to install", [
        ("Found", search_info),
        ("Selected", plural(len(selected), "file")),
        ("Source", scan_names or "-"),
    ])

    if search_filter:
        print(f"  {c_cyan('🔍')} Filter: {c_yellow(search_filter)}")

    print()
    selected_order = {index: position + 1 for position, index in enumerate(selected)}

    # Display only filtered items
    for idx in filtered_indices:
        path = candidates[idx]
        hint = archive_hints.get(path, "")
        folder = f"({path.parent.name}/)"
        row_hint = f"{folder} {hint}".strip()
        ui_checkbox_row(idx + 1, path.name, idx in selected_order, idx == cursor, row_hint, selected_order.get(idx))

    if not filtered_indices:
        print(f"  {c_yellow('No matches found')}")

    print()
    ui_help("↑/↓ move", "Space select", "Enter continue")
    ui_help("a all", "c clear", "/ search", "q cancel")


def choose_archives_keyboard(candidates, search_dirs, server_dir, world_dir=None):
    if not candidates:
        return []
    cursor = 0
    selected = []
    search_filter = ""
    archive_hints = build_archive_hints(candidates, server_dir, world_dir=world_dir)

    def get_filtered_indices():
        if search_filter:
            return [i for i, path in enumerate(candidates)
                   if search_filter.lower() in path.name.lower()]
        return list(range(len(candidates)))

    while True:
        filtered = get_filtered_indices()
        render_checkbox_picker(candidates, selected, cursor, search_dirs, archive_hints, search_filter)
        key = get_key()

        if key == "up":
            if filtered:
                cursor = filtered[(filtered.index(cursor) - 1) % len(filtered)] if cursor in filtered else filtered[0]
        elif key == "down":
            if filtered:
                cursor = filtered[(filtered.index(cursor) + 1) % len(filtered)] if cursor in filtered else filtered[0]
        elif key == "space":
            if cursor in filtered:
                if cursor in selected:
                    selected.remove(cursor)
                else:
                    selected.append(cursor)
        elif key == "enter":
            print()
            return [candidates[i] for i in selected]
        elif key == "/":
            # Enter search mode
            print()
            search_filter = ask("Search filter", "").strip()
            filtered = get_filtered_indices()
            if filtered and cursor not in filtered:
                cursor = filtered[0]
        elif key == "a":
            selected = list(get_filtered_indices())
        elif key == "c":
            selected.clear()
        elif key == "q":
            print()
            return []


def choose_existing_world(server_dir: Path) -> Optional[Path]:
    worlds_dir = server_dir / "worlds"
    existing = visible_folders(worlds_dir)
    if not existing:
        ui_status("warn", "No world folders found.")
        return None
    print(c_divider("Choose world"))
    for i, world in enumerate(existing, 1):
        ui_option(str(i), world.name)
    ui_option("0", "Exit")
    while True:
        raw = ask("Choose world", "1")
        try:
            idx = int(raw)
            if idx == 0:
                return None
            if 1 <= idx <= len(existing):
                return existing[idx - 1]
            ui_status("warn", f"Choose a number 0-{len(existing)}.")
        except ValueError:
            ui_status("warn", "Enter a valid number.")


def move_selected(entries, selected, direction):
    selected = set(selected)
    order = sorted(selected) if direction < 0 else sorted(selected, reverse=True)
    for index in order:
        target = index + direction
        if target < 0 or target >= len(entries) or target in selected:
            continue
        entries[index], entries[target] = entries[target], entries[index]
        selected.remove(index)
        selected.add(target)
    return selected


def render_reorder_picker(entries, selected, cursor):
    from ..core.world import reorder_entry_label
    clear_screen()
    ui_menu("Reorder world addons", [
        ("Items", plural(len(entries), "addon")),
        ("Selected", plural(len(selected), "addon")),
        ("Mode", "BP and RP sides move together"),
    ])
    print()
    for i, row in enumerate(entries):
        ui_checkbox_row(i + 1, reorder_entry_label(row), i in selected, i == cursor)
    print()
    ui_help("↑/↓ move", "Space select", "Enter save")
    ui_help("a all", "c clear", "q cancel")


def reorder_packs_keyboard(entries):
    cursor = 0
    selected = set()
    while True:
        render_reorder_picker(entries, selected, cursor)
        key = get_key()
        if key == "up":
            if selected:
                selected = move_selected(entries, selected, -1)
                cursor = min(selected) if selected else cursor
            else:
                cursor = (cursor - 1) % len(entries)
        elif key == "down":
            if selected:
                selected = move_selected(entries, selected, 1)
                cursor = max(selected) if selected else cursor
            else:
                cursor = (cursor + 1) % len(entries)
        elif key == "space":
            if cursor in selected:
                selected.remove(cursor)
            else:
                selected.add(cursor)
        elif key == "a":
            selected = set(range(len(entries)))
        elif key == "c":
            selected.clear()
        elif key == "enter":
            print()
            return True
        elif key == "q":
            print()
            return False


def reorder_packs_text(entries):
    from ..core.world import reorder_entry_label
    selected = set()
    while True:
        ui_menu("Reorder world addons", [
            ("Items", plural(len(entries), "addon")),
            ("Selected", plural(len(selected), "addon")),
            ("Mode", "BP and RP sides move together"),
        ])
        for i, row in enumerate(entries, 1):
            ui_checkbox_row(i, reorder_entry_label(row), i - 1 in selected)
        print()
        ui_kv("Input", "Toggle numbers, example: 1 or 1,3")
        ui_help("u up", "d down", "a all", "c clear", "Enter save", "q cancel")
        choice = ask("Reorder command", "").lower()
        if choice == "":
            return True
        if choice == "q":
            return False
        if choice == "a":
            selected = set(range(len(entries)))
            continue
        if choice == "c":
            selected.clear()
            continue
        if choice == "u":
            selected = move_selected(entries, selected, -1)
            continue
        if choice == "d":
            selected = move_selected(entries, selected, 1)
            continue
        ok = True
        for part in [p.strip() for p in choice.split(",") if p.strip()]:
            if not part.isdigit():
                ok = False
                break
            index = int(part) - 1
            if 0 <= index < len(entries):
                if index in selected:
                    selected.remove(index)
                else:
                    selected.add(index)
        if not ok:
            ui_status("warn", "Enter numbers separated by commas, u (up), d (down), or Enter.")


def render_checkbox_picker_addons(candidates, selected, cursor):
    clear_screen()
    ui_menu("Select addon to uninstall", [
        ("Found", plural(len(candidates), "addon")),
        ("Selected", plural(len(selected), "addon")),
    ])
    print()
    for i, group in enumerate(candidates):
        ui_checkbox_row(i + 1, addon_group_label(group), i in selected, i == cursor)
    print()
    ui_help("↑/↓ move", "Space select", "Enter remove")
    ui_help("a all", "c clear", "q cancel")


def choose_addons_keyboard(candidates):
    if not candidates:
        return []
    cursor = 0
    selected = set()
    while True:
        render_checkbox_picker_addons(candidates, selected, cursor)
        key = get_key()
        if key == "up":
            cursor = (cursor - 1) % len(candidates)
        elif key == "down":
            cursor = (cursor + 1) % len(candidates)
        elif key == "space":
            if cursor in selected:
                selected.remove(cursor)
            else:
                selected.add(cursor)
        elif key == "enter":
            print()
            return [candidates[i] for i in sorted(selected)]
        elif key == "a":
            selected = set(range(len(candidates)))
        elif key == "c":
            selected.clear()
        elif key == "q":
            print()
            return []


def choose_addons_text(candidates):
    selected = set()
    while True:
        ui_menu("Select addon to uninstall", [
            ("Found", plural(len(candidates), "addon")),
            ("Selected", plural(len(selected), "addon")),
        ])
        for i, group in enumerate(candidates, 1):
            ui_checkbox_row(i, addon_group_label(group), i in selected)
        print()
        ui_kv("Input", "Toggle numbers, example: 1 or 1,3")
        ui_help("a all", "c clear", "Enter continue")

        choice = ask("Choose addon to delete", "")
        if choice == "":
            break
        if choice.lower() == "a":
            selected = set(range(1, len(candidates) + 1))
            continue
        if choice.lower() == "c":
            selected.clear()
            continue
        ok = True
        for part in [p.strip() for p in choice.split(",") if p.strip()]:
            if part.isdigit():
                idx = int(part)
                if 1 <= idx <= len(candidates):
                    if idx in selected:
                        selected.remove(idx)
                    else:
                        selected.add(idx)
                else:
                    ok = False
            else:
                ok = False
        if not ok:
            ui_status("warn", f"Choose numbers between 1 and {len(candidates)}, 'a' (all), or Enter.")
    return [candidates[i - 1] for i in sorted(selected)]


def _toggle_picker_rows(entries, selected, cursor=None):
    for index, entry in enumerate(entries):
        hint = entry.get("state_hint", "")
        label = f"{entry['label']} {hint}".rstrip()
        ui_checkbox_row(index + 1, label, index in selected, index == cursor)


def render_toggle_state_picker(entries, selected, cursor):
    clear_screen()
    ui_menu("Fast Pack State Switches", [
        ("Total", plural(len(entries), "addon group")),
        ("Pending ON", plural(len(selected), "group")),
        ("Tip", "[✓] ON / [ ] OFF is the state applied only after Enter."),
    ])
    print()
    _toggle_picker_rows(entries, selected, cursor)
    print()
    ui_help("↑/↓ move", "Space change pending ON/OFF", "Enter apply changes")
    ui_help("a toggle all ON/OFF", "q cancel without changes")


def toggle_packs_keyboard(entries):
    cursor = 0
    selected = {index for index, entry in enumerate(entries) if entry.get("currently_enabled")}
    touched = set()
    while True:
        render_toggle_state_picker(entries, selected, cursor)
        key = get_key()
        if key == "up":
            cursor = (cursor - 1) % len(entries)
        elif key == "down":
            cursor = (cursor + 1) % len(entries)
        elif key == "space":
            touched.add(cursor)
            if cursor in selected:
                selected.remove(cursor)
            else:
                selected.add(cursor)
        elif key == "enter":
            print()
            return sorted(selected), sorted(touched), True
        elif key == "a":
            selected = set() if len(selected) == len(entries) else set(range(len(entries)))
            touched = set(range(len(entries)))
        elif key == "q":
            print()
            return sorted(selected), sorted(touched), False


def toggle_packs_text(entries):
    selected = {index for index, entry in enumerate(entries) if entry.get("currently_enabled")}
    touched = set()
    while True:
        ui_menu("Fast Pack State Switches", [
            ("Total", plural(len(entries), "addon group")),
            ("Pending ON", plural(len(selected), "group")),
            ("Tip", "[✓] ON / [ ] OFF is the state applied only after Enter."),
        ])
        _toggle_picker_rows(entries, selected)
        print()
        ui_kv("Input", "Toggle numbers (e.g. 1 or 2,4), a (toggle all ON/OFF), or Enter (Apply)")
        choice = ask("Set pending addon states", "")
        if choice == "":
            return sorted(selected), sorted(touched), True
        if choice.lower() == "q":
            return sorted(selected), sorted(touched), False
        if choice.lower() == "a":
            selected = set() if len(selected) == len(entries) else set(range(len(entries)))
            touched = set(range(len(entries)))
            continue

        toggled = False
        for part in [value.strip() for value in choice.replace(" ", ",").split(",") if value.strip()]:
            if not part.isdigit():
                continue
            index = int(part) - 1
            if 0 <= index < len(entries):
                touched.add(index)
                toggled = True
                if index in selected:
                    selected.remove(index)
                else:
                    selected.add(index)
        if not toggled:
            ui_status("warn", f"Choose numbers between 1 and {len(entries)}, 'a', or Enter.")


def choose_toggle_enabled_state(entries):
    if sys.stdin.isatty():
        try:
            return toggle_packs_keyboard(entries)
        except Exception:
            pass
    return toggle_packs_text(entries)


def choose_archives(server_dir: Path, default_search_root: Path, world_dir=None) -> list:
    location = choose_archive_location(server_dir, default_search_root)
    search_dirs = [location] if location.is_dir() else [location.parent]

    if location.is_file() and is_pack_file(location):
        candidates = [location.resolve()]
    else:
        candidates = list_archives(search_dirs)

    if not candidates:
        ui_status("warn", f"No supported addon files found in {location}.")
        return []

    if sys.stdin.isatty():
        return choose_archives_keyboard(candidates, search_dirs, server_dir, world_dir=world_dir)
    else:
        return choose_archives_text(candidates, search_dirs, server_dir, world_dir=world_dir)

def choose_world_to_replace(existing_worlds):
    print(c_divider("Replace existing world"))
    for i, world in enumerate(existing_worlds, 1):
        ui_option(str(i), world.name, str(world))
    ui_option("0", "Skip world import")
    while True:
        choice = ask("World to replace", "0", allow_exit=False)
        if is_exit_choice(choice):
            return None
        try:
            idx = int(choice)
        except ValueError:
            ui_status("warn", "Enter a valid number.")
            continue
        if 1 <= idx <= len(existing_worlds):
            return existing_worlds[idx - 1]
        ui_status("warn", f"Choose a number 0-{len(existing_worlds)}.")

def choose_world(server_dir, imported_worlds, dry_run=False):
    if imported_worlds:
        print(c_divider("Imported worlds"))
        for i, w in enumerate(imported_worlds, 1):
            path = imported_world_path(w)
            ui_option(str(i), path.name, str(path))
        if yes_no("Use this imported world to enable packs?", True):
            if len(imported_worlds) == 1:
                return imported_world_path(imported_worlds[0])
            while True:
                raw = ask("Choose imported world", "1")
                try:
                    idx = int(raw)
                    if 1 <= idx <= len(imported_worlds):
                        return imported_world_path(imported_worlds[idx - 1])
                    ui_status("warn", f"Choose a number 1-{len(imported_worlds)}.")
                except ValueError:
                    ui_status("warn", "Enter a valid number.")

    worlds_dir = server_dir / "worlds"
    if not dry_run:
        worlds_dir.mkdir(parents=True, exist_ok=True)
    else:
        ui_status("info", f"Ensure dir: {worlds_dir}")
    existing = visible_folders(worlds_dir)

    if existing:
        print(c_divider("World folders"))
        for i, w in enumerate(existing, 1):
            ui_option(str(i), w.name)
        ui_option("0", "Create/use another name")
        ui_help("q/exit cancel")
        while True:
            choice = ask("Choose world", "1", allow_exit=False)
            if is_exit_choice(choice) and choice != "0":
                raise UserExit
            try:
                idx = int(choice)
                if idx == 0:
                    break
                if 1 <= idx <= len(existing):
                    return existing[idx - 1]
                ui_status("warn", f"Choose a number 0-{len(existing)}.")
            except ValueError:
                ui_status("warn", "Enter a valid number.")

    prop_name = read_server_level_name(server_dir)
    default_name = prop_name or "Bedrock level"

    ui_status("warn", "This server folder has no world yet.")
    ui_kv("Suggestion", f"Create a new world folder named \"{default_name}\".")

    if not yes_no("Create this world now?", True):
        ui_status("info", "No world created. Exiting.")
        raise UserExit
    world_name = safe_world_name(default_name)

    world_dir = safe_child_path(worlds_dir, world_name, world_name)
    if not dry_run:
        world_dir.mkdir(parents=True, exist_ok=True)
    else:
        ui_status("info", f"Ensure dir: {world_dir}")
    return world_dir

def choose_archives_text(candidates, search_dirs, server_dir, world_dir=None):
    """Text-input fallback addon picker, preserving the order toggles were selected."""
    selected = []
    archive_hints = build_archive_hints(candidates, server_dir, world_dir=world_dir)
    while True:
        ui_menu("Select addons", [
            ("Found", plural(len(candidates), "file")),
            ("Selected", plural(len(selected), "file")),
        ])
        selected_order = {index: position + 1 for position, index in enumerate(selected)}
        for i, path in enumerate(candidates, 1):
            hint = archive_hints.get(path, "")
            folder = f"({path.parent.name}/)"
            row_hint = f"{folder} {strip_ansi(hint)}".strip()
            ui_checkbox_row(i, path.name, i in selected_order, False, row_hint, selected_order.get(i))
        print()
        ui_kv("Input", "Toggle numbers, example: 1 or 1,3")
        ui_help("a all", "c clear", "r refresh", "0 add file", "q exit", "Enter continue")

        choice = ask("Choose addon/template", "", allow_exit=False)
        if is_exit_choice(choice) and choice != "0":
            raise UserExit
        if choice == "":
            break
        if choice.lower() == "a":
            selected = list(range(1, len(candidates) + 1))
            continue
        if choice.lower() == "c":
            selected.clear()
            continue
        if choice.lower() == "r":
            old_selected_paths = [candidates[i - 1] for i in selected]
            candidates.clear()
            candidates.extend(list_archives(search_dirs))
            archive_hints.clear()
            archive_hints.update(build_archive_hints(candidates, server_dir, world_dir=world_dir))
            selected.clear()
            for old_path in old_selected_paths:
                if old_path in candidates:
                    selected.append(candidates.index(old_path) + 1)
            ui_status("ok", f"Refreshed: {plural(len(candidates), 'file')} found.")
            continue
        if choice == "0":
            manual = ask("File path")
            if manual:
                manual_path = Path(manual).expanduser().resolve()
                if not manual_path.exists():
                    ui_status("err", f"File does not exist: {manual_path}")
                    continue
                if not manual_path.is_file() or not is_pack_file(manual_path):
                    ui_status("err", f"File is not a Bedrock addon/template/archive: {manual_path}")
                    continue
                candidates.append(manual_path)
                hint = archive_installed_hint(
                    manual_path,
                    {
                        (pack.get("pack_id"), pack.get("kind"))
                        for pack in get_installed_addons(server_dir)
                        if pack.get("pack_id") and pack.get("kind")
                    },
                )
                if hint:
                    archive_hints[manual_path] = hint
                selected.append(len(candidates))
            continue

        ok = True
        for part in [p.strip() for p in choice.split(",") if p.strip()]:
            if not part.isdigit():
                ok = False
                break
            index = int(part)
            if index < 1 or index > len(candidates):
                ok = False
                break
            if index in selected:
                selected.remove(index)
            else:
                selected.append(index)
        if not ok:
            ui_status("warn", "Invalid choice. Use numbers, example: 1 or 1,3.")

    return [candidates[i - 1] for i in selected]
