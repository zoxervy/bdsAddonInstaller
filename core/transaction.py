"""
Transaction management, atomic backups, path traversal guards, and automatic multi-step rollback context.
"""
import logging
import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Optional

from .manifest import clean_name
from ..ui.terminal import print_progress, ui_status, yes_no

log = logging.getLogger("bedrock_addon")


def is_within_dir(base: Path, target: Path) -> bool:
    """Check that target stays inside base after resolving paths."""
    try:
        target.resolve().relative_to(base.resolve())
        return True
    except (ValueError, RuntimeError):
        return False


def safe_child_path(base: Path, name: str, label: str) -> Path:
    """Build a child path that cannot escape base."""
    target = base / name
    if not is_within_dir(base, target):
        raise RuntimeError(f"Path traversal blocked: {label}")
    return target


def visible_folders(base: Path) -> list:
    """Return sorted list of non-hidden subdirectories inside base."""
    if not base.exists():
        return []
    return sorted(
        [p for p in base.iterdir() if p.is_dir() and not p.name.startswith(".")],
        key=lambda p: p.name.lower()
    )


def timestamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def find_server_root_for_path(path: Path) -> Optional[Path]:
    start = path if path.is_dir() else path.parent
    for candidate in [start, *start.parents]:
        if (candidate / "server.properties").exists() or (candidate / "bedrock_server").exists() or (candidate / "bedrock_server.exe").exists():
            return candidate
    return None


def _package_dir() -> Path:
    """Return the bdsAddonInstaller package directory."""
    return Path(__file__).resolve().parent.parent


def backup_root_for_path(path: Path, server_dir: Optional[Path] = None) -> Path:
    s_dir = server_dir or find_server_root_for_path(path)
    root = s_dir or Path.cwd()
    return _package_dir() / ".temp" / "backups" / clean_name(root.name)


def backup_category_for_path(path: Path, server_dir: Optional[Path]) -> str:
    if server_dir:
        try:
            first = path.resolve().relative_to(server_dir.resolve()).parts[0].lower()
        except (ValueError, IndexError):
            first = ""
        if first == "behavior_packs":
            return "bp"
        if first == "resource_packs":
            return "rp"
        if first == "worlds":
            return "worlds"
        if first in ("server.properties", "allowlist.json", "permissions.json"):
            return "config"
    return "other"


def backup_item_name(path: Path, server_dir: Optional[Path]) -> str:
    if server_dir:
        try:
            rel = path.resolve().relative_to(server_dir.resolve())
            if len(rel.parts) > 1 and rel.parts[0].lower() in ("behavior_packs", "resource_packs"):
                return rel.parts[1]
            if len(rel.parts) > 1 and rel.parts[0].lower() == "worlds":
                return rel.parts[1]
        except ValueError:
            pass
    return path.name


def unique_backup_path(base: Path, name: str) -> Path:
    stamp = timestamp()
    candidate = safe_child_path(base, f"{name}.bak-{stamp}", name)
    if not candidate.exists():
        return candidate
    counter = 1
    while True:
        candidate = safe_child_path(base, f"{name}.bak-{stamp}-{counter}", name)
        if not candidate.exists():
            return candidate
        counter += 1


def backup_existing(path: Path, server_dir: Optional[Path] = None) -> Optional[Path]:
    if not path.exists():
        return None
    category = backup_category_for_path(path, server_dir)
    category_dir = backup_root_for_path(path, server_dir) / category
    category_dir.mkdir(parents=True, exist_ok=True)
    item_name = backup_item_name(path, server_dir)
    backup = unique_backup_path(category_dir, item_name)
    log.info("Create backup: %s -> %s", path, backup)
    if path.is_dir():
        shutil.copytree(path, backup)
    else:
        shutil.copy2(path, backup)
    return backup


def uninstall_backup_path(server_dir: Path, pack_path: Path, kind: str) -> Path:
    category = "rp" if kind == "rp" else "bp"
    category_dir = backup_root_for_path(pack_path, server_dir) / category
    category_dir.mkdir(parents=True, exist_ok=True)
    return unique_backup_path(category_dir, pack_path.name)



def write_text(path: Path, text: str, dry_run: bool = False, on_prepared=None) -> Optional[Path]:
    """Atomically write text after registering the completed rollback backup."""
    if dry_run:
        return None
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = backup_existing(path) if path.exists() else None
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="", dir=path.parent,
            prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as temp:
            temp.write(text)
            temp.flush()
            os.fsync(temp.fileno())
            temp_path = Path(temp.name)
        if on_prepared:
            on_prepared(backup)
        log.info("Atomic write: %s (backup: %s)", path, backup)
        os.replace(temp_path, path)
        return backup
    finally:
        if temp_path and temp_path.exists():
            temp_path.unlink()


def rollback_path(path: Path, backup: Optional[Path]) -> None:
    """Remove a newly written path and restore its previous backup if one exists."""
    path = Path(path)
    if backup is not None and not Path(backup).exists():
        raise RuntimeError(f"Rollback backup is missing: {backup}")
    if path.exists():
        log.info("Rollback: remove %s", path)
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()
    if backup and backup.exists():
        log.info("Rollback: restore %s -> %s", backup, path)
        path.parent.mkdir(parents=True, exist_ok=True)
        if backup.is_dir():
            shutil.move(str(backup), str(path))
        else:
            shutil.move(str(backup), str(path))


def rollback_install(installed_packs: list, imported_worlds: list, config_changes: list) -> None:
    """Best-effort rollback for a cancelled or failed install transaction."""
    from ..ui.terminal import ui_status
    print()
    ui_status("warn", "Cancelling... Rolling back changes.")
    log.warning("Rollback transaction started")

    # 1. Roll back config changes in reverse order
    for path, backup in reversed(config_changes):
        try:
            rollback_path(path, backup)
            ui_status("ok", f"Restored config: {path.name}")
        except BaseException as e:
            ui_status("err", f"Rollback failed for {path}: {e}")
            log.warning("Rollback failed for %s: %s", path, e)

    # 2. Roll back imported worlds in reverse order
    for record in reversed(imported_worlds):
        if not record.get("prepared"):
            continue
        try:
            dest = Path(record["path"])
            backup = Path(record["backup"]) if record.get("backup") else None
            rollback_path(dest, backup)
            ui_status("ok", f"Restored world: {dest.name}")
        except BaseException as e:
            ui_status("err", f"Rollback failed for world {record}: {e}")
            log.warning("Rollback failed for world %s: %s", record, e)

    # 3. Roll back installed packs in reverse order
    for pack in reversed(installed_packs):
        path = Path(pack["path"]) if pack.get("path") else None
        if path and pack.get("prepared"):
            backup = Path(pack["backup"]) if pack.get("backup") else None
            try:
                rollback_path(path, backup)
                ui_status("ok", f"Restored pack: {path.name}")
            except BaseException as e:
                ui_status("err", f"Rollback failed for pack {path}: {e}")
                log.warning("Rollback failed for pack %s: %s", path, e)

        replaced_path = Path(pack["replaced_path"]) if pack.get("replaced_path") else None
        if replaced_path and pack.get("replaced_prepared"):
            replaced_backup = Path(pack["replaced_backup"]) if pack.get("replaced_backup") else None
            try:
                rollback_path(replaced_path, replaced_backup)
                ui_status("ok", f"Restored replaced pack: {replaced_path.name}")
            except BaseException as e:
                ui_status("err", f"Rollback failed for replaced pack {replaced_path}: {e}")
                log.warning("Rollback failed for replaced pack %s: %s", replaced_path, e)

def check_disk_space(src, dest_parent, dry_run: bool = False):
    """Ensure the destination disk has enough free space to copy src."""
    if dry_run:
        return
    needed = sum(f.stat().st_size for f in Path(src).rglob("*") if f.is_file())
    try:
        free = shutil.disk_usage(dest_parent).free
    except OSError:
        log.warning("Cannot check disk space at %s, skipping.", dest_parent)
        return
    needed_mb = needed / (1024 * 1024)
    free_mb = free / (1024 * 1024)
    log.info("Disk check: need %.1f MB, available %.1f MB at %s", needed_mb, free_mb, dest_parent)
    if needed > free:
        raise RuntimeError(
            f"Not enough disk space: need {needed_mb:.1f} MB, "
            f"available {free_mb:.1f} MB at {dest_parent}"
        )


def copytree_with_progress(src: Path, dest: Path, dry_run: bool = False) -> None:
    """Copy src directory to dest with disk check and progress bar."""
    if not dry_run:
        check_disk_space(src, dest.parent, dry_run=dry_run)
    log.info("Copy: %s → %s", src, dest)
    if not dry_run:
        # Collect file list first for the progress bar
        src_files = [f for f in Path(src).rglob("*") if f.is_file()]
        total = len(src_files)
        counter = [0]

        def _copy_fn(s: str, d: str) -> str:
            result = shutil.copy2(s, d)
            counter[0] += 1
            print_progress(counter[0], total, Path(s).name)
            return result

        shutil.copytree(src, dest, copy_function=_copy_fn)
        if total == 0:
            pass  # empty directory, no progress to show
        log.info("Copy complete: %s → %s (%d files)", src, dest, total)


def safe_copytree(src: Path, dest: Path, on_prepared=None, dry_run: bool = False):
    """Copy src directory after registering its backup with the caller's transaction."""
    backup = None
    if dest.exists():
        if yes_no(f"Folder {dest.name} already exists. Replace?", True):
            backup = backup_existing(dest)
            if on_prepared:
                on_prepared(backup)
            log.info("Remove: %s", dest)
            if not dry_run:
                shutil.rmtree(dest)
        else:
            raise RuntimeError("Cancelled because the pack/world folder already exists.")
    elif on_prepared:
        on_prepared(None)
    copytree_with_progress(src, dest, dry_run=dry_run)
    return backup


def replace_copytree(src: Path, dest: Path, on_prepared=None, dry_run: bool = False):
    """Replace an existing directory after registering its backup with the transaction."""
    backup = backup_existing(dest)
    if on_prepared:
        on_prepared(backup)
    log.info("Remove: %s", dest)
    if not dry_run and dest.exists():
        shutil.rmtree(dest)
    copytree_with_progress(src, dest, dry_run=dry_run)
    return backup
