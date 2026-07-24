"""
Archive inspection, ZIP/Tar extraction, fast parallel scanning, nested archive processing, and conflict detection.
"""
import io
import logging
import os
import shutil
import sys
import tarfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath
from typing import Optional

from ..ui.terminal import (
    c_bold, c_cyan, c_divider, c_err, c_gray, c_green, c_ok, c_yellow,
    clip_text, display_len, pad_ansi, plural, short_path, terminal_width,
    ui_badge, ui_kv, ui_menu, ui_option, ui_panel, ui_status, ask,
    ui_subitem, is_exit_choice, c_warn, ui_phase
)
from .manifest import (
    clean_name, clean_pack_title, detect_pack_kinds, load_json,
    manifest_display_name, manifest_kind_label, manifest_version_label,
    parse_json_string, safe_folder_component,
    title_for_pack, version_array,
    manifest_module_types, validate_uuid, manifest_dependencies, dependency_status, format_version
)
from .transaction import safe_child_path, is_within_dir
from .world import pack_folder_name, unique_pack_dest

log = logging.getLogger("bedrock_addon")

PACK_EXTS = {".mcpack", ".mcaddon", ".mctemplate", ".zip"}
TAR_EXTS = {".tar.gz", ".tgz", ".tar.bz2"}
MAX_ARCHIVE_MB = 500


def is_tar_file(path: Path) -> bool:
    name = path.name.lower()
    return any(name.endswith(ext) for ext in TAR_EXTS)


def is_pack_file(path: Path) -> bool:
    return path.suffix.lower() in PACK_EXTS or is_tar_file(path)


def normalized_zip_member_name(name: str) -> str:
    return str(name).replace("\\", "/")


def zip_member_path(name: str) -> PurePosixPath:
    return PurePosixPath(normalized_zip_member_name(name))


def is_pack_name(name: str) -> bool:
    lower_name = normalized_zip_member_name(name).lower()
    return PurePosixPath(lower_name).suffix in PACK_EXTS or any(lower_name.endswith(ext) for ext in TAR_EXTS)


def parse_manifest_bytes(source_label: str, data: bytes):
    try:
        raw = data.decode("utf-8-sig", errors="replace")
        manifest = parse_json_string(raw)
        if not isinstance(manifest, dict):
            raise ValueError(f"Manifest must be a JSON object, got {type(manifest).__name__}")
        return manifest
    except Exception as e:
        ui_status("warn", f"Skip invalid manifest: {source_label} ({e})")
        log.warning("Skip invalid manifest %s: %s", source_label, e)
        return None


def load_manifests_from_zip_file(zip_file: zipfile.ZipFile, archive_label: str):
    manifests = []
    for member in zip_file.infolist():
        if member.is_dir():
            continue
        path = zip_member_path(member.filename)
        if path.name.lower() == "manifest.json":
            manifest = parse_manifest_bytes(f"{archive_label}!{member.filename}", zip_file.read(member))
            if manifest:
                manifests.append((member.filename, manifest))
        elif is_pack_name(member.filename):
            try:
                nested_bytes = zip_file.read(member)
                nested_manifests = load_manifests_from_archive_bytes(
                    f"{archive_label}!{member.filename}", member.filename, nested_bytes
                )
                manifests.extend(nested_manifests)
            except Exception as e:
                log.warning("Skip nested archive in %s!%s: %s", archive_label, member.filename, e)
    return manifests


def load_manifests_from_tar_file(tar: tarfile.TarFile, archive_label: str):
    manifests = []
    for member in tar.getmembers():
        if not member.isfile():
            continue
        path = zip_member_path(member.name)
        if path.name.lower() == "manifest.json":
            f = tar.extractfile(member)
            if f:
                manifest = parse_manifest_bytes(f"{archive_label}!{member.name}", f.read())
                if manifest:
                    manifests.append((member.name, manifest))
        elif is_pack_name(member.name):
            f = tar.extractfile(member)
            if f:
                nested_manifests = load_manifests_from_archive_bytes(
                    f"{archive_label}!{member.name}", member.name, f.read()
                )
                manifests.extend(nested_manifests)
    return manifests


def load_manifests_from_archive_bytes(archive_label: str, source_name: str, data: bytes):
    if is_tar_file(Path(source_name)):
        try:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tar:
                return load_manifests_from_tar_file(tar, archive_label)
        except Exception as e:
            log.warning("Cannot read tar bytes %s: %s", archive_label, e)
            return []
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            return load_manifests_from_zip_file(zf, archive_label)
    except Exception as e:
        log.warning("Cannot read zip bytes %s: %s", archive_label, e)
        return []


def load_manifests_from_archive(archive_path: Path):
    archive_path = Path(archive_path).expanduser().resolve()
    if is_tar_file(archive_path):
        with tarfile.open(archive_path, mode="r:*") as tar:
            return load_manifests_from_tar_file(tar, archive_path.name)
    with zipfile.ZipFile(archive_path) as zf:
        return load_manifests_from_zip_file(zf, archive_path.name)


def process_nested_archives(directory: Path, max_depth: int = 10) -> None:
    """Find and extract archive files inside a directory recursively."""
    found_any = True
    nested_count = 0
    failed: set[Path] = set()
    while found_any:
        if nested_count >= max_depth:
            log.warning("Nested archive depth limit reached (%d). Stop.", max_depth)
            break
        found_any = False
        log.info("Scan nested archives: %s", directory)
        for path in list(directory.rglob("*")):
            if path.is_file() and is_pack_file(path) and path not in failed:
                dest_dir = path.parent / f"_extracted_{path.stem}"
                log.info("Extracting nested archive: %s -> %s", path.name, dest_dir.name)
                try:
                    if is_tar_file(path):
                        safe_extract_tar(path, dest_dir)
                    else:
                        safe_extract(path, dest_dir)
                    path.unlink()
                    nested_count += 1
                    found_any = True
                    break
                except Exception as e:
                    log.warning("Failed to extract nested archive %s: %s", path.name, e)
                    failed.add(path)
    if nested_count > 0:
        ui_status("ok", f"{plural(nested_count, 'sub-pack')} extracted.")


def temp_extract_dir(archive: Path) -> Path:
    """Local extract folder: bdsAddonInstaller/.temp/extracts/<addon-name>."""
    from .transaction import _package_dir
    temp_root = _package_dir() / ".temp" / "extracts"
    temp_root.mkdir(parents=True, exist_ok=True)
    name = clean_name(archive.name)
    dest = safe_child_path(temp_root, name, name)
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True, exist_ok=True)
    return dest


def extract_archive_to_temp(archive: Path) -> Path:
    """Extract archive (zip or tar) to a temp directory and return its path."""
    tmp = temp_extract_dir(archive)
    log.info("Prepare temp: %s", tmp)
    if is_tar_file(archive):
        log.info("Extract tar: %s", archive.name)
        safe_extract_tar(archive, tmp)
    else:
        log.info("Extract zip: %s", archive.name)
        safe_extract(archive, tmp)

    process_nested_archives(tmp)
    return tmp


def safe_extract(archive_path: Path, dest_dir: Path) -> None:
    dest_dir = dest_dir.resolve()
    with zipfile.ZipFile(archive_path, "r") as zip_ref:
        total_size = sum(zinfo.file_size for zinfo in zip_ref.infolist())
        total_mb = total_size / (1024 * 1024)
        if total_mb > MAX_ARCHIVE_MB:
            raise RuntimeError(f"Archive exceeds size limit ({total_mb:.1f} MB > {MAX_ARCHIVE_MB} MB): {archive_path.name}")

        members = zip_ref.infolist()
        for member in members:
            rel_path = zip_member_path(member.filename)
            target = dest_dir.joinpath(*rel_path.parts)
            if not is_within_dir(dest_dir, target):
                raise RuntimeError(f"Path traversal blocked: {member.filename}")
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zip_ref.open(member) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)


def safe_extract_tar(archive_path: Path, dest_dir: Path) -> None:
    dest_dir = dest_dir.resolve()
    with tarfile.open(archive_path, mode="r:*") as tar:
        total_size = sum(member.size for member in tar.getmembers() if member.isfile())
        total_mb = total_size / (1024 * 1024)
        if total_mb > MAX_ARCHIVE_MB:
            raise RuntimeError(f"Archive exceeds size limit ({total_mb:.1f} MB > {MAX_ARCHIVE_MB} MB): {archive_path.name}")

        for member in tar.getmembers():
            rel_path = zip_member_path(member.name)
            target = dest_dir.joinpath(*rel_path.parts)
            if not is_within_dir(dest_dir, target):
                raise RuntimeError(f"Path traversal blocked in tar: {member.name}")

        if sys.version_info >= (3, 12):
            tar.extractall(path=dest_dir, filter="data")
        else:
            tar.extractall(path=dest_dir)  # nosec B202 — paths pre-validated above


def list_archives(search_dirs) -> list:
    files = []
    seen_paths: set[Path] = set()
    for directory in search_dirs:
        if not directory.exists():
            continue
        for path in sorted(directory.rglob("*")):
            resolved = path.resolve()
            if path.is_file() and is_pack_file(path) and resolved not in seen_paths:
                files.append(resolved)
                seen_paths.add(resolved)
    return files


def archive_installed_hint(archive: Path, installed_keys) -> str:
    try:
        pack_keys = []
        for _, manifest in load_manifests_from_archive(archive):
            pack_id = manifest.get("header", {}).get("uuid")
            if not pack_id:
                continue
            for kind in detect_pack_kinds(manifest):
                pack_keys.append((pack_id, kind))
    except Exception as e:
        log.warning("Cannot inspect archive for installed hint %s: %s", archive, e)
        return ""

    if not pack_keys:
        return ""
    installed_count = sum(1 for key in pack_keys if key in installed_keys)
    if installed_count == len(pack_keys):
        return c_yellow("(already installed)")
    if installed_count:
        return c_yellow("(partially installed)")
    return ""


def build_archive_hints(candidates, server_dir, world_dir=None):
    if world_dir:
        from .world import get_world_enabled_pack_ids
        installed_keys = get_world_enabled_pack_ids(world_dir)
    else:
        from .world import get_installed_addons
        installed_keys = {
            (pack.get("pack_id"), pack.get("kind"))
            for pack in get_installed_addons(server_dir)
            if pack.get("pack_id") and pack.get("kind")
        }
    if not installed_keys or not candidates:
        return {}

    def check_one(archive):
        hint = archive_installed_hint(archive, installed_keys)
        return (archive, hint) if hint else None

    hints = {}
    max_workers = min(8, max(1, len(candidates)))
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        results = executor.map(check_one, candidates)
        for res in results:
            if res:
                archive, hint = res
                hints[archive] = hint
    return hints


def inspect_archive(archive_path: Path) -> None:
    print(c_divider("Inspect addon"))
    ui_kv("File", archive_path)
    if not archive_path.exists():
        ui_status("err", "File does not exist.")
        return

    size_mb = archive_path.stat().st_size / (1024 * 1024)
    ui_kv("Size", f"{size_mb:.1f} MB")
    try:
        items = load_manifests_from_archive(archive_path)
    except Exception as e:
        ui_status("err", f"Cannot read archive: {e}")
        return

    if not items:
        ui_status("warn", "No manifest.json files found in archive.")
        return

    bp_count = sum(1 for _, m in items if "bp" in detect_pack_kinds(m))
    rp_count = sum(1 for _, m in items if "rp" in detect_pack_kinds(m))
    ui_kv("Manifests", plural(len(items), "manifest"))
    ui_kv("Detected", f"{bp_count} BP, {rp_count} RP")
    print()

    for idx, (manifest_name, manifest) in enumerate(items, 1):
        header = manifest.get("header", {})
        title = header.get("name") or archive_path.stem
        deps = manifest.get("dependencies", [])
        kind_label = manifest_kind_label(manifest)

        print(c_divider(f"Manifest {idx}: {title}"))
        ui_kv("Source", f"{archive_path.name}!{manifest_name}")
        ui_kv("Name", title)
        ui_kv("Kind", kind_label)
        ui_kv("UUID", header.get("uuid", "missing"))
        ui_kv("Version", manifest_version_label(manifest))
        if deps:
            ui_kv("Dependencies", plural(len(deps), "dependency"))
            for dep in deps:
                if dep.get("uuid"):
                    v_str = f" version {dep.get('version')}" if dep.get("version") else ""
                    print(f"    UUID: {dep.get('uuid')}{v_str}")
        else:
            ui_kv("Dependencies", "none")
        print()


def _virtual_pack_dir(archive: Path, manifest_name: str) -> Path:
    label = normalized_zip_member_name(str(manifest_name).split("!", 1)[-1])
    parent = PurePosixPath(label).parent
    return Path(parent.name if parent.parts else archive.stem)


def manifest_pack_records(archive_path: Path, items, server_dir: Path, claimed_records=None):
    records = []
    if claimed_records is None:
        claimed_records = []
    for manifest_name, manifest in items:
        header = manifest.get("header", {})
        pack_id = header.get("uuid")
        if not pack_id:
            continue
        kinds = detect_pack_kinds(manifest)
        if not kinds:
            continue
        virtual_dir = _virtual_pack_dir(archive_path, manifest_name)
        for kind in kinds:
            dest_name = pack_folder_name(virtual_dir, manifest, kind, archive_path.name)
            base_dir = server_dir / ("resource_packs" if kind == "rp" else "behavior_packs")
            dest = unique_pack_dest(base_dir, dest_name, pack_id, claimed_records)
            record = {
                "archive": archive_path,
                "manifest_name": manifest_name,
                "name": title_for_pack(virtual_dir, manifest, archive_path.name),
                "pack_id": pack_id,
                "version": version_array(header.get("version")),
                "kind": kind,
                "dest": dest,
                "path": dest,  # for unique_pack_dest claimed_records compatibility
            }
            records.append(record)
            claimed_records.append(record)
    return records


def build_archive_batch_context(archives, server_dir: Path) -> dict:
    from .world import get_installed_addons
    from .manifest import pack_version_index
    
    archive_items = {}
    selected_packs = []
    server_packs = get_installed_addons(server_dir)
    bp_count = 0
    rp_count = 0
    dependencies = []
    all_records = []
    claimed_records = []

    for archive in archives:
        archive_path = Path(archive).expanduser().resolve()
        try:
            items = load_manifests_from_archive(archive_path)
        except Exception as e:
            log.warning("Cannot pre-scan archive %s: %s", archive_path, e)
            archive_items[archive_path] = []
            continue
        archive_items[archive_path] = items
        all_records.extend(manifest_pack_records(archive_path, items, server_dir, claimed_records))
        for _, manifest in items:
            header = manifest.get("header", {})
            pack_id = header.get("uuid")
            kinds = detect_pack_kinds(manifest)
            if pack_id and kinds:
                selected_packs.append({"pack_id": pack_id, "version": header.get("version")})
            if "bp" in kinds:
                bp_count += 1
            if "rp" in kinds:
                rp_count += 1
            dependencies.extend(manifest_dependencies(manifest))

    available_versions = pack_version_index(server_packs + selected_packs)
    return {
        "archive_items": archive_items,
        "all_records": all_records,
        "available_ids": set(available_versions),
        "available_versions": available_versions,
        "selected_ids": {pack["pack_id"] for pack in selected_packs},
        "server_ids": {pack.get("pack_id") for pack in server_packs if pack.get("pack_id")},
        "bp_count": bp_count,
        "rp_count": rp_count,
        "dependencies": dependencies,
    }


def scan_install_conflicts(archives, server_dir: Path, batch_context: dict, world_dir: Optional[Path] = None) -> list:
    from .world import installed_pack_index
    index = installed_pack_index(server_dir, world_dir=world_dir)
    conflicts = []
    seen_keys = {}
    seen_destinations = {}
    archive_items = batch_context.get("archive_items", {})
    claimed_records = []

    for archive in archives:
        archive_path = Path(archive).expanduser().resolve()
        records = manifest_pack_records(archive_path, archive_items.get(archive_path, []), server_dir, claimed_records)
        for record in records:
            key = (record["pack_id"], record["kind"])
            installed_pack = index["by_key"].get(key)
            if installed_pack:
                conflicts.append({
                    "type": "installed_uuid",
                    "record": record,
                    "installed": installed_pack,
                })
                if installed_pack.get("version") != record.get("version"):
                    conflicts.append({
                        "type": "version_change",
                        "record": record,
                        "installed": installed_pack,
                    })

            previous = seen_keys.get(key)
            if previous:
                conflicts.append({
                    "type": "batch_duplicate_uuid",
                    "record": record,
                    "previous": previous,
                })
            else:
                seen_keys[key] = record

            dest = record["dest"]
            installed_folder_pack = index["by_folder"].get(dest.name.lower())
            if dest.exists() and not installed_pack:
                conflicts.append({
                    "type": "dest_exists",
                    "record": record,
                    "installed": installed_folder_pack,
                })

            prev_dest = seen_destinations.get(dest)
            if prev_dest:
                conflicts.append({
                    "type": "batch_duplicate_dest",
                    "record": record,
                    "previous": prev_dest,
                })
            else:
                seen_destinations[dest] = record

    return conflicts


def confirm_install_conflicts(conflicts: list) -> bool:
    if not conflicts:
        return True
    return ask(f"\nProceed with installation despite {plural(len(conflicts), 'conflict')}? (y/n)", "y").lower() in ("y", "yes")


WORLD_MARKERS = {"level.dat", "levelname.txt"}

def validate_archive(archive: Path) -> None:
    if not archive.exists():
        raise RuntimeError(f"File does not exist: {archive}")
    size_mb = archive.stat().st_size / (1024 * 1024)
    log.info("Archive: %s (%.1f MB)", archive.name, size_mb)
    if size_mb > MAX_ARCHIVE_MB:
        raise RuntimeError(
            f"File is too large: {size_mb:.1f} MB (limit {MAX_ARCHIVE_MB} MB). "
            f"Change MAX_ARCHIVE_MB if needed."
        )
    if is_tar_file(archive):
        if not tarfile.is_tarfile(archive):
            raise RuntimeError(f"Not a valid tar file: {archive}")
    elif not zipfile.is_zipfile(archive):
        raise RuntimeError(f"Not a valid zip/mcpack file: {archive}")
    log.info("Archive valid: %s (%.1f MB)", archive.name, size_mb)


def scan_addon_content(root):
    """Scan manifests and world markers once so large addons are not scanned repeatedly."""
    manifests = []
    worlds = set()
    markers = set(WORLD_MARKERS)
    log.info("Scan addon content: %s", root)
    for path in root.rglob("*"):
        if path.name == "manifest.json" and path.is_file():
            manifests.append(path)
        elif path.name in markers and path.is_file():
            worlds.add(path.parent)
    return sorted(manifests), sorted(worlds)

def pack_kind_counts(pack_items) -> tuple[int, int]:
    """Return behavior/resource pack counts for manifest items."""
    bp_count = sum(1 for _, manifest in pack_items if "bp" in detect_pack_kinds(manifest))
    rp_count = sum(1 for _, manifest in pack_items if "rp" in detect_pack_kinds(manifest))
    return bp_count, rp_count

def world_template_count(pack_items) -> int:
    """Return the number of world template manifests in scanned content."""
    return sum(1 for _, manifest in pack_items if "world_template" in manifest_module_types(manifest))

def format_detected_content(bp_count: int, rp_count: int, template_count: int, world_count: int) -> str:
    parts = [f"{bp_count} BP", f"{rp_count} RP", plural(world_count, "world")]
    if template_count:
        parts.append(plural(template_count, "template"))
    return ", ".join(parts)


def print_pack_kind_notice(pack_items, available_versions=None) -> None:
    """Print only extra scan notes that are not already covered by the detected row."""
    available_versions = available_versions or {}
    bp_count, rp_count = pack_kind_counts(pack_items)
    dependencies = [
        dep
        for _, manifest in pack_items
        for dep in manifest_dependencies(manifest)
    ]
    matched_deps = [
        dep for dep in dependencies
        if dependency_status(dep, available_versions) == "found"
    ]
    if bp_count and not rp_count and not matched_deps:
        ui_subitem(c_warn("Note:"), "Install companion resource pack separately if needed.")

    version_mismatches = [
        dep for dep in dependencies
        if dependency_status(dep, available_versions) == "version_mismatch"
    ]
    if version_mismatches:
        ui_subitem(c_warn("Dependency:"), f"{plural(len(version_mismatches), 'dependency')} found with a different version.")

def print_archive_batch_overview(context, archive_count) -> None:
    """Print a compact overview before individual archive processing."""
    rows = [
        ("Archives", plural(archive_count, "archive")),
        ("Detected", f"{context['bp_count']} BP, {context['rp_count']} RP"),
    ]
    deps = context["dependencies"]
    if deps:
        statuses = [dependency_status(dep, context["available_versions"]) for dep in deps]
        matched = statuses.count("found")
        mismatched = statuses.count("version_mismatch")
        detail = f"{matched}/{len(deps)} manifest dependencies found"
        if mismatched:
            detail += f"; {mismatched} version mismatch"
        rows.append(("Dependencies", detail))
    ui_panel("Selected content", rows, kind="info")
    if context["bp_count"] and context["rp_count"]:
        ui_status("ok", "BP/RP packs are present across this install batch.")
    elif context["bp_count"]:
        ui_status("warn", "Only Behavior Packs detected in the selected archives.")
    elif context["rp_count"]:
        ui_status("warn", "Only Resource Packs detected in the selected archives.")
    if deps and matched != len(deps):
        message = f"Manifest dependencies found: {matched}/{len(deps)}."
        if mismatched:
            message += f" {mismatched} require a different version."
        ui_status("warn", message)

def print_install_conflicts(conflicts) -> None:
    if not conflicts:
        ui_status("ok", "No install conflicts found.")
        return

    ui_panel("Install conflicts", [
        f"{ui_badge('WARN', 'warn')} Found {plural(len(conflicts), 'possible conflict')} before copying files.",
        ("Safety", "Installer will still ask before replacing files."),
    ], kind="warn")
    for idx, conflict in enumerate(conflicts, 1):
        record = conflict["record"]
        installed = conflict.get("installed") or {}
        kind = "RP" if record["kind"] == "rp" else "BP"
        print(f"\n  {idx}. {c_bold(record['name'])} {c_gray(f'[{kind}]')}")
        ui_kv("  Type", conflict["type"].replace("_", " "))
        ui_kv("  UUID", record["pack_id"])
        ui_kv("  Archive", record["archive"].name)
        ui_kv("  Selected", f"v{format_version(record.get('version'))} -> {short_path(record['dest'])}")
        if installed:
            ui_kv("  Installed", f"v{format_version(installed.get('version'))} -> {short_path(installed.get('path'))}")
        previous = conflict.get("previous")
        if previous:
            ui_kv("  Previous", f"{previous['archive'].name} -> {short_path(previous['dest'])}")

def validate_install_manifest(manifest: dict, context: str) -> bool:
    """Validate installable manifest fields before filesystem changes begin."""
    kinds = detect_pack_kinds(manifest)
    if not kinds:
        return False
    header = manifest.get("header", {})
    validate_uuid(header.get("uuid"), context=context)
    version_array(header.get("version"))
    return True

def dry_run_install_manifest(manifest_name: str, manifest: dict, server_dir: Path, source_name=None, claimed_records=None):
    """Simulate pack installation from manifest without full archive extraction."""
    from .world import unique_pack_dest
    installed = []
    header = manifest.get("header", {})
    pack_id = header.get("uuid")
    version = version_array(header.get("version"))
    validate_uuid(pack_id, f"manifest {manifest_name} header.uuid")
    kinds = detect_pack_kinds(manifest)
    if not kinds:
        log.info("Skip non-pack manifest %s: %s", manifest_name, manifest_kind_label(manifest))
        return installed

    for kind in kinds:
        base = server_dir / ("resource_packs" if kind == "rp" else "behavior_packs")
        log.info("Dry-run ensure dir: %s", base)
        virtual_pack_dir = _virtual_pack_dir(Path(source_name or "pack"), manifest_name)
        dest = unique_pack_dest(
            base, pack_folder_name(virtual_pack_dir, manifest, kind, source_name),
            pack_id, claimed_records,
        )
        log.info("Dry-run would install: %s -> %s", manifest_name, dest)
        installed.append({
            "pack_id": pack_id,
            "version": version,
            "path": str(dest),
            "backup": None,
            "name": title_for_pack(virtual_pack_dir, manifest, source_name),
            "kind": kind,
            "dependencies": manifest_dependencies(manifest),
        })
    return installed
