"""
Archive inspection, ZIP/Tar extraction, fast parallel scanning, nested archive processing, and conflict detection.
"""
import io
import logging
import os
import shutil
import sys
import tarfile
import tempfile
import unicodedata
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
    manifest_module_types, validate_uuid, validate_manifest_structure, validate_bedrock_version,
    manifest_dependencies, dependency_status, format_version, uuid_key,
)
from .transaction import safe_child_path, is_within_dir
from .world import pack_folder_name, unique_pack_dest

log = logging.getLogger("bedrock_addon")

PACK_EXTS = {".mcpack", ".mcaddon", ".mctemplate", ".zip"}
TAR_EXTS = {".tar.gz", ".tgz", ".tar.bz2"}
MAX_ARCHIVE_MB = 500
MAX_ARCHIVE_BYTES = MAX_ARCHIVE_MB * 1024 * 1024
MAX_ARCHIVE_FILES = 10_000
MAX_COMPRESSION_RATIO = 100
MAX_NESTED_ARCHIVE_DEPTH = 10
_WINDOWS_RESERVED_NAMES = {
    "con", "prn", "aux", "nul",
    *(f"com{index}" for index in range(1, 10)),
    *(f"lpt{index}" for index in range(1, 10)),
}
_WINDOWS_ILLEGAL_CHARS = set('<>:"|?*')


class ExtractionBudget:
    """Aggregate limits for a root archive and all extracted nested archives."""
    def __init__(self, limit_bytes: int = MAX_ARCHIVE_BYTES, max_files: int = MAX_ARCHIVE_FILES):
        self.limit_bytes = limit_bytes
        self.max_files = max_files
        self.used_bytes = 0
        self.file_count = 0

    def reserve(self, size: int, label: str) -> None:
        if size < 0 or size > self.limit_bytes:
            raise RuntimeError(f"Archive member exceeds size limit: {label}")
        if self.used_bytes + size > self.limit_bytes:
            raise RuntimeError(f"Archive extraction exceeds total size limit: {label}")
        if self.file_count >= self.max_files:
            raise RuntimeError(f"Archive extraction exceeds file limit: {label}")
        self.used_bytes += size
        self.file_count += 1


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
        return validate_manifest_structure(manifest, source_label)
    except Exception as e:
        ui_status("warn", f"Skip invalid manifest: {source_label} ({e})")
        log.warning("Skip invalid manifest %s: %s", source_label, e)
        return None


def _bounded_read(stream, size: int, label: str) -> bytes:
    if size < 0 or size > MAX_ARCHIVE_BYTES:
        raise RuntimeError(f"Archive member exceeds size limit: {label}")
    data = stream.read(size + 1)
    if len(data) > size or len(data) > MAX_ARCHIVE_BYTES:
        raise RuntimeError(f"Archive member exceeds declared size: {label}")
    return data


def load_manifests_from_zip_file(zip_file: zipfile.ZipFile, archive_label: str, depth: int = 0, max_depth: int = 10):
    manifests = []
    for member in zip_file.infolist():
        if normalized_zip_member_name(member.filename).endswith("/"):
            continue
        path = zip_member_path(member.filename)
        if path.name.lower() == "manifest.json":
            with zip_file.open(member) as stream:
                manifest = parse_manifest_bytes(
                    f"{archive_label}!{member.filename}",
                    _bounded_read(stream, member.file_size, member.filename),
                )
            if manifest:
                manifests.append((member.filename, manifest))
        elif is_pack_name(member.filename) and depth < max_depth:
            try:
                with zip_file.open(member) as stream:
                    nested_bytes = _bounded_read(stream, member.file_size, member.filename)
                manifests.extend(load_manifests_from_archive_bytes(
                    f"{archive_label}!{member.filename}", member.filename, nested_bytes, depth + 1, max_depth
                ))
            except Exception as e:
                log.warning("Skip nested archive in %s!%s: %s", archive_label, member.filename, e)
    return manifests


def load_manifests_from_tar_file(tar: tarfile.TarFile, archive_label: str, depth: int = 0, max_depth: int = 10):
    manifests = []
    for member in tar.getmembers():
        if not member.isfile():
            continue
        path = zip_member_path(member.name)
        if path.name.lower() == "manifest.json":
            stream = tar.extractfile(member)
            if stream:
                manifest = parse_manifest_bytes(
                    f"{archive_label}!{member.name}", _bounded_read(stream, member.size, member.name)
                )
                if manifest:
                    manifests.append((member.name, manifest))
        elif is_pack_name(member.name) and depth < max_depth:
            try:
                stream = tar.extractfile(member)
                if stream:
                    nested_manifests = load_manifests_from_archive_bytes(
                        f"{archive_label}!{member.name}", member.name,
                        _bounded_read(stream, member.size, member.name), depth + 1, max_depth,
                    )
                    manifests.extend(nested_manifests)
            except Exception as error:
                log.warning("Skip nested archive in %s!%s: %s", archive_label, member.name, error)
    return manifests


def load_manifests_from_archive_bytes(archive_label: str, source_name: str, data: bytes, depth: int = 0, max_depth: int = 10):
    if len(data) > MAX_ARCHIVE_BYTES or depth > max_depth:
        raise RuntimeError(f"Nested archive limit exceeded: {archive_label}")
    if is_tar_file(Path(source_name)):
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tar:
            return load_manifests_from_tar_file(tar, archive_label, depth, max_depth)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return load_manifests_from_zip_file(zf, archive_label, depth, max_depth)


def load_manifests_from_archive(archive_path: Path):
    archive_path = Path(archive_path).expanduser().resolve()
    if archive_path.stat().st_size > MAX_ARCHIVE_BYTES:
        raise RuntimeError(f"Archive exceeds size limit: {archive_path.name}")
    if is_tar_file(archive_path):
        with tarfile.open(archive_path, mode="r:*") as tar:
            return load_manifests_from_tar_file(tar, archive_path.name)
    with zipfile.ZipFile(archive_path) as zf:
        return load_manifests_from_zip_file(zf, archive_path.name)


def process_nested_archives(directory: Path, max_depth: int = MAX_NESTED_ARCHIVE_DEPTH, budget: Optional[ExtractionBudget] = None) -> None:
    """Extract nested archives with one shared resource budget."""
    nested_count = 0
    budget = budget or ExtractionBudget()

    def extract_level(root: Path, depth: int) -> None:
        nonlocal nested_count
        archives = [path for path in root.iterdir() if path.is_file() and is_pack_file(path)]
        for path in archives:
            if depth > max_depth:
                raise RuntimeError(f"Nested archive depth limit exceeded: {path.name}")
            dest_dir = Path(tempfile.mkdtemp(prefix=".bds-addon-extract-", dir=path.parent))
            log.info("Extracting nested archive: %s -> %s", path.name, dest_dir.name)
            try:
                if is_tar_file(path):
                    safe_extract_tar(path, dest_dir, budget)
                else:
                    safe_extract(path, dest_dir, budget)
                path.unlink()
                nested_count += 1
                extract_level(dest_dir, depth + 1)
            except Exception:
                shutil.rmtree(dest_dir, ignore_errors=True)
                raise
        for child in [path for path in root.iterdir() if path.is_dir() and not path.name.startswith(".bds-addon-extract-")]:
            extract_level(child, depth)

    extract_level(directory, 1)
    if nested_count:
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


def extract_archive_to_temp(archive: Path, budget: Optional[ExtractionBudget] = None) -> Path:
    """Extract archive (zip or tar) to a temp directory and return its path."""
    tmp = temp_extract_dir(archive)
    budget = budget or ExtractionBudget()
    log.info("Prepare temp: %s", tmp)
    try:
        if is_tar_file(archive):
            log.info("Extract tar: %s", archive.name)
            safe_extract_tar(archive, tmp, budget)
        else:
            log.info("Extract zip: %s", archive.name)
            safe_extract(archive, tmp, budget)
        process_nested_archives(tmp, budget=budget)
        return tmp
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def _is_zip_symlink(member: zipfile.ZipInfo) -> bool:
    return (member.external_attr >> 16) & 0o170000 == 0o120000


def _validated_member_path(name: str, dest_dir: Path) -> tuple[Path, tuple[str, ...]]:
    normalized = normalized_zip_member_name(name)
    path = PurePosixPath(normalized)
    if path.is_absolute() or not path.parts:
        raise RuntimeError(f"Unsafe archive member path: {name}")
    parts = path.parts
    for part in parts:
        device_name = part.split(".", 1)[0].casefold()
        if (
            not part
            or part in {".", ".."}
            or part[-1] in {".", " "}
            or any(ord(char) < 32 or char in _WINDOWS_ILLEGAL_CHARS for char in part)
            or device_name in _WINDOWS_RESERVED_NAMES
        ):
            raise RuntimeError(f"Unsafe archive member path: {name}")
    target = dest_dir.joinpath(*parts)
    if not is_within_dir(dest_dir, target):
        raise RuntimeError(f"Path traversal blocked: {name}")
    canonical = tuple(unicodedata.normalize("NFC", part).casefold() for part in parts)
    return target, canonical


def _preflight_members(members, dest_dir: Path, get_name, is_dir, is_file, get_size, get_compressed_size, budget: ExtractionBudget):
    prepared = []
    destinations = {}
    for member in members:
        name = get_name(member)
        target, canonical = _validated_member_path(name, dest_dir)
        if canonical in destinations:
            raise RuntimeError(f"Archive member collision: {name}")
        for length in range(1, len(canonical)):
            parent = canonical[:length]
            if parent in destinations and not destinations[parent][1]:
                raise RuntimeError(f"Archive file/directory collision: {name}")
        if not is_dir(member) and not is_file(member):
            raise RuntimeError(f"Unsupported archive member blocked: {name}")
        if is_file(member):
            size = get_size(member)
            compressed = get_compressed_size(member)
            if compressed is not None:
                if compressed == 0 and size:
                    raise RuntimeError(f"Unsafe archive compression ratio: {name}")
                if compressed and size / compressed > MAX_COMPRESSION_RATIO:
                    raise RuntimeError(f"Unsafe archive compression ratio: {name}")
            budget.reserve(size, name)
        else:
            budget.reserve(0, name)
        destinations[canonical] = (target, is_dir(member))
        prepared.append((member, target))
    for canonical, (_, directory) in destinations.items():
        if not directory and any(other[:len(canonical)] == canonical and len(other) > len(canonical) for other in destinations):
            raise RuntimeError("Archive file/directory collision")
    return prepared


def safe_extract(archive_path: Path, dest_dir: Path, budget: Optional[ExtractionBudget] = None) -> None:
    dest_dir = dest_dir.resolve()
    budget = budget or ExtractionBudget()
    with zipfile.ZipFile(archive_path, "r") as zip_ref:
        members = zip_ref.infolist()
        if any(_is_zip_symlink(member) for member in members):
            raise RuntimeError(f"Unsupported zip symlink blocked: {archive_path.name}")
        prepared = _preflight_members(
            members, dest_dir, lambda member: member.filename,
            lambda member: normalized_zip_member_name(member.filename).endswith("/"),
            lambda member: not normalized_zip_member_name(member.filename).endswith("/"),
            lambda member: member.file_size, lambda member: member.compress_size, budget,
        )
        for member, target in prepared:
            if normalized_zip_member_name(member.filename).endswith("/"):
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zip_ref.open(member) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)


def _validate_tar_compression_ratio(archive_path: Path, members) -> None:
    compressed_size = archive_path.stat().st_size
    uncompressed_size = sum(member.size for member in members if member.isfile())
    if uncompressed_size and (not compressed_size or uncompressed_size > compressed_size * MAX_COMPRESSION_RATIO):
        raise RuntimeError(f"Unsafe archive compression ratio: {archive_path.name}")


def safe_extract_tar(archive_path: Path, dest_dir: Path, budget: Optional[ExtractionBudget] = None) -> None:
    dest_dir = dest_dir.resolve()
    budget = budget or ExtractionBudget()
    with tarfile.open(archive_path, mode="r:*") as tar:
        members = tar.getmembers()
        _validate_tar_compression_ratio(archive_path, members)
        prepared = _preflight_members(
            members, dest_dir, lambda member: member.name, lambda member: member.isdir(),
            lambda member: member.isfile(), lambda member: member.size,
            lambda member: None, budget,
        )
        for member, target in prepared:
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            source = tar.extractfile(member)
            if source is None:
                raise RuntimeError(f"Cannot read tar member: {member.name}")
            with source, open(target, "wb") as output:
                shutil.copyfileobj(source, output)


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
            pack_id = uuid_key(manifest.get("header", {}).get("uuid"))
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
            (uuid_key(pack.get("pack_id")), pack.get("kind"))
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
        pack_id = uuid_key(header.get("uuid"))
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
            pack_id = uuid_key(header.get("uuid"))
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
        "selected_ids": {uuid_key(pack["pack_id"]) for pack in selected_packs},
        "server_ids": {uuid_key(pack.get("pack_id")) for pack in server_packs if pack.get("pack_id")},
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
            key = (uuid_key(record["pack_id"]), record["kind"])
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
    validate_manifest_structure(manifest, context)
    kinds = detect_pack_kinds(manifest)
    if not kinds:
        return False
    header = manifest["header"]
    validate_uuid(header.get("uuid"), context=context)
    validate_bedrock_version(header.get("version"), context=context)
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
