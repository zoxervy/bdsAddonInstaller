"""
World management, pack lookup, global/world-local fallback scanning, and order serialization.
"""
import json
import logging
import re
from pathlib import Path
from typing import Optional

from ..ui.terminal import (
    c_gray, c_bold, ui_badge, plural, ui_panel
)
from .manifest import (
    load_json, load_manifest, manifest_display_name, version_array, clean_pack_title,
    clean_name, safe_folder_component, title_for_pack, manifest_version_label, safe_world_name,
    uuid_key,
)
from .transaction import safe_child_path, write_text, rollback_path, visible_folders

log = logging.getLogger("bedrock_addon")


def save_json_safe_with_backup(path: Path, data, dry_run: bool = False):
    """Write JSON data to path, creating a backup of the existing file first."""
    import json as _json
    text = _json.dumps(data, indent=2) + "\n"
    return write_text(path, text, dry_run=dry_run)


_EXACT_BUILTIN_NAMES = {
    "vanilla", "chemistry", "editor",
    "server_editor_library", "server_library", "server_ui_library",
}
_BUILTIN_PREFIXES = ("experimental_", "vanilla_", "chemistry_", "editor_", "server_")


def _is_builtin_pack(folder_name: str) -> bool:
    """Check whether this folder is a built-in Minecraft server pack."""
    name_lower = folder_name.lower()
    if ".bak-" in name_lower:
        return True
    if name_lower in _EXACT_BUILTIN_NAMES:
        return True
    return any(name_lower.startswith(prefix) for prefix in _BUILTIN_PREFIXES)


def get_installed_addons(server_dir: Path, world_dir: Optional[Path] = None) -> list:
    """Scan user-installed addons from global server folders and optionally world-local folders."""
    installed = []
    seen_keys = set()

    # 1. Global server packs & dev packs
    global_folders = [
        ("rp", "resource_packs"),
        ("bp", "behavior_packs"),
        ("rp", "development_resource_packs"),
        ("bp", "development_behavior_packs"),
    ]
    for kind, folder_name in global_folders:
        base = server_dir / folder_name
        if not base.exists():
            continue
        for pack_dir in sorted(base.iterdir(), key=lambda p: p.name.lower()):
            if not pack_dir.is_dir() or _is_builtin_pack(pack_dir.name):
                continue
            manifest_path = pack_dir / "manifest.json"
            if not manifest_path.exists():
                continue
            try:
                manifest = load_manifest(manifest_path)
                header = manifest.get("header")
                if not isinstance(header, dict):
                    continue
                uuid = uuid_key(header.get("uuid"))
                if uuid and (uuid, kind) in seen_keys:
                    log.warning("Skip duplicate installed pack UUID %s (%s): %s", uuid, kind, pack_dir)
                    continue
                installed.append({
                    "path": pack_dir,
                    "name": manifest_display_name(pack_dir, manifest),
                    "pack_id": uuid,
                    "version": version_array(header.get("version")),
                    "kind": kind,
                    "location": "Global",
                })
                if uuid:
                    seen_keys.add((uuid, kind))
            except Exception as e:
                log.warning("Failed to read %s: %s", manifest_path, e)

    # 2. World-local packs (embedded in worlds)
    world_dirs = []
    if world_dir:
        world_dirs.append(world_dir)
    else:
        worlds_base = server_dir / "worlds"
        if worlds_base.exists():
            world_dirs.extend([w for w in worlds_base.iterdir() if w.is_dir() and not w.name.startswith(".")])

    for w_dir in world_dirs:
        for kind, folder_name in [("rp", "resource_packs"), ("bp", "behavior_packs")]:
            base = w_dir / folder_name
            if not base.exists():
                continue
            for pack_dir in sorted([p for p in base.iterdir() if p.is_dir()], key=lambda p: p.name.lower()):
                if _is_builtin_pack(pack_dir.name):
                    continue
                manifest_path = pack_dir / "manifest.json"
                if not manifest_path.exists():
                    continue
                try:
                    manifest = load_manifest(manifest_path)
                    header = manifest.get("header") if isinstance(manifest, dict) else None
                    if not isinstance(header, dict):
                        continue
                    uuid = uuid_key(header.get("uuid"))
                    installed.append({
                        "path": pack_dir,
                        "name": manifest_display_name(pack_dir, manifest),
                        "pack_id": uuid,
                        "version": version_array(header.get("version")),
                        "kind": kind,
                        "location": "Local / Embedded in World",
                        "world_dir": w_dir,
                    })
                except Exception as e:
                    log.warning("Failed to read world-local manifest %s: %s", manifest_path, e)

    # Disambiguate duplicate names for distinct packs of the same kind only.
    # BP+RP sharing a name is expected (they are a pair), so count per (name, kind).
    kind_name_counts = {}
    for pack in installed:
        key = (pack["name"], pack["kind"])
        kind_name_counts[key] = kind_name_counts.get(key, 0) + 1

    duplicate_keys = {k for k, c in kind_name_counts.items() if c > 1}
    if duplicate_keys:
        kind_name_indexes = {}
        for pack in installed:
            key = (pack["name"], pack["kind"])
            if key in duplicate_keys:
                idx = kind_name_indexes.get(key, 1)
                kind_name_indexes[key] = idx + 1
                pack["name"] = f"{pack['name']} ({idx})"

    return installed


def find_installed_pack_path(server_dir: Path, pack_id: str, kind: str, world_dir: Optional[Path] = None):
    """Find an existing installed pack folder by UUID and kind."""
    folder = "resource_packs" if kind == "rp" else "behavior_packs"
    base = server_dir / folder
    if base.exists():
        for pack_dir in sorted(base.iterdir(), key=lambda p: p.name.lower()):
            if not pack_dir.is_dir() or _is_builtin_pack(pack_dir.name):
                continue
            manifest_path = pack_dir / "manifest.json"
            if not manifest_path.exists():
                continue
            try:
                manifest = load_manifest(manifest_path)
                header = manifest.get("header")
                if not isinstance(header, dict):
                    continue
            except Exception:
                continue
            if uuid_key(header.get("uuid")) == uuid_key(pack_id):
                return pack_dir

    # Fallback to world-local folder
    world_dirs = []
    if world_dir:
        world_dirs.append(world_dir)
    else:
        worlds_base = server_dir / "worlds"
        if worlds_base.exists():
            world_dirs.extend([w for w in worlds_base.iterdir() if w.is_dir() and not w.name.startswith(".")])

    for w_dir in world_dirs:
        w_base = w_dir / folder
        if not w_base.exists():
            continue
        for pack_dir in sorted([p for p in w_base.iterdir() if p.is_dir()], key=lambda p: p.name.lower()):
            manifest_path = pack_dir / "manifest.json"
            if not manifest_path.exists():
                continue
            try:
                manifest = load_manifest(manifest_path)
                header = manifest.get("header")
                if not isinstance(header, dict):
                    continue
            except Exception:
                continue
            if uuid_key(header.get("uuid")) == uuid_key(pack_id):
                return pack_dir
    return None


def find_world_local_pack_path(world_dir: Path, pack_id: str, kind: str):
    """Find a pack bundled inside worlds/<world>/behavior_packs or resource_packs."""
    folder_name = "resource_packs" if kind == "rp" else "behavior_packs"
    base = world_dir / folder_name
    if not pack_id or not base.exists():
        return None
    for pack_dir in sorted([p for p in base.iterdir() if p.is_dir()], key=lambda p: p.name.lower()):
        manifest_path = pack_dir / "manifest.json"
        if not manifest_path.exists():
            continue
        try:
            manifest = load_json(manifest_path)
            if not isinstance(manifest, dict) or not isinstance(manifest.get("header"), dict):
                continue
        except Exception:
            continue
        if uuid_key(manifest["header"].get("uuid")) == uuid_key(pack_id):
            return pack_dir
    return None


def pack_source_label(world_dir: Path, pack_id: str, kind: str, server_dir: Optional[Path] = None) -> str:
    if world_dir and find_world_local_pack_path(world_dir, pack_id, kind):
        return "Local / Embedded in World"
    return "Global"


def source_suffix_for_items(items) -> str:
    sources = {
        item.get("source")
        for item in items.values()
        if item.get("source")
    }
    if not sources:
        return ""
    formatted = []
    for s in sorted(sources):
        if "Local" in s or "Embedded" in s:
            formatted.append(ui_badge("LOCAL / EMBEDDED", "accent"))
        elif "Global" in s:
            formatted.append(ui_badge("GLOBAL", "info"))
        else:
            formatted.append(c_gray(f"({s})"))
    return " " + " ".join(formatted)


def installed_pack_lookup(server_dir: Path, world_dir: Optional[Path] = None):
    return {
        (pack.get("pack_id"), pack.get("kind")): pack
        for pack in get_installed_addons(server_dir, world_dir=world_dir)
        if pack.get("pack_id") and pack.get("kind")
    }



def installed_pack_index(server_dir: Path, world_dir: Optional[Path] = None):
    by_key = {}
    by_folder = {}
    for pack in get_installed_addons(server_dir, world_dir=world_dir):
        pack_id = pack.get("pack_id")
        kind = pack.get("kind")
        path = pack.get("path")
        if pack_id and kind:
            by_key[(pack_id, kind)] = pack
        if path:
            by_folder[Path(path).name.lower()] = pack
    return {"by_key": by_key, "by_folder": by_folder}


def world_pack_paths(world_dir: Path):
    return {
        "bp": world_dir / "world_behavior_packs.json",
        "rp": world_dir / "world_resource_packs.json",
    }


def read_pack_list(path: Path, strict: bool = False) -> list:
    if not path.exists():
        return []
    try:
        data = load_json(path)
        if not isinstance(data, list):
            raise ValueError("root must be a JSON array")
        if strict and any(not isinstance(entry, dict) for entry in data):
            raise ValueError("every pack entry must be a JSON object")
        entries = [entry for entry in data if isinstance(entry, dict)]
        for entry in entries:
            if entry.get("pack_id"):
                entry["pack_id"] = uuid_key(entry["pack_id"])
        return entries
    except Exception as e:
        if strict:
            raise RuntimeError(f"Cannot safely update pack JSON {path}: {e}") from e
        log.warning("Cannot read pack JSON %s: %s", path, e)
        return []


def get_world_enabled_pack_ids(world_dir: Path) -> set:
    """Return set of (pack_id, kind) tuples for packs enabled in this world."""
    enabled = set()
    for kind, file_name in (("bp", "world_behavior_packs.json"), ("rp", "world_resource_packs.json")):
        entries = read_pack_list(world_dir / file_name)
        for entry in entries:
            pack_id = entry.get("pack_id")
            if pack_id:
                enabled.add((pack_id, kind))
    return enabled


def read_world_config_uuids(world_dir: Path) -> set:
    return get_world_enabled_pack_ids(world_dir)


def rollback_world_pack_updates(changes) -> list:
    """Best-effort rollback for a committed set of world pack JSON files."""
    failures = []
    for path, backup in reversed(list(changes)):
        try:
            rollback_path(path, backup)
        except BaseException as error:
            failures.append((path, error))
            log.warning("World pack rollback failed for %s: %s", path, error)
    return failures


def write_world_pack_updates(updates: dict[Path, list], dry_run: bool = False) -> list:
    """Write changed BP/RP JSON files as one rollback-capable operation."""
    changes = []
    serialized = {}
    for path, entries in updates.items():
        if path.exists():
            read_pack_list(path, strict=True)
        serialized[path] = json.dumps(entries, indent=2) + "\n"
    if dry_run:
        return changes
    try:
        for path, text in serialized.items():
            write_text(path, text, on_prepared=lambda backup, target=path: changes.append((target, backup)))
        return changes
    except BaseException:
        rollback_world_pack_updates(changes)
        raise


def apply_world_pack_state(world_dir: Path, enable_records: list, disable_targets: set, dry_run: bool = False) -> list:
    """Apply a BP/RP toggle result atomically at the operation level."""
    targets = {(uuid_key(pack_id), kind) for pack_id, kind in disable_targets}
    updates = {}
    for kind, path in world_pack_paths(world_dir).items():
        existing = read_pack_list(path, strict=True) if path.exists() else []
        updated = [
            entry for entry in existing
            if (uuid_key(entry.get("pack_id")), kind) not in targets
        ]
        existing_ids = {uuid_key(entry.get("pack_id")) for entry in updated}
        for pack in enable_records:
            pack_id = uuid_key(pack.get("pack_id"))
            if pack.get("kind") == kind and pack_id and pack_id not in existing_ids:
                updated.append({"pack_id": pack_id, "version": version_array(pack.get("version"))})
                existing_ids.add(pack_id)
        if updated != existing:
            updates[path] = updated
    return write_world_pack_updates(updates, dry_run)


def unregister_from_world(world_dir: Path, target_tuples: set, dry_run: bool = False) -> int:
    changed_files = 0
    for kind, file_path in world_pack_paths(world_dir).items():
        if not file_path.exists():
            continue
        entries = read_pack_list(file_path, strict=True)
        normalized_targets = {(uuid_key(pack_id), pack_kind) for pack_id, pack_kind in target_tuples}
        new_entries = [e for e in entries if (uuid_key(e.get("pack_id")), kind) not in normalized_targets]
        if len(new_entries) != len(entries):
            log.info("Disabling %d items from %s", len(entries) - len(new_entries), file_path.name)
            if not dry_run:
                save_json_safe_with_backup(file_path, new_entries)
            changed_files += 1
    return changed_files


def register_into_world(world_dir: Path, packs_to_enable: list, dry_run: bool = False) -> int:
    paths = world_pack_paths(world_dir)
    changed_files = 0
    for kind, file_path in paths.items():
        existing = read_pack_list(file_path, strict=True)
        existing_ids = {item.get("pack_id") for item in existing}
        added = False
        for pack in packs_to_enable:
            if pack["kind"] == kind and pack.get("pack_id") and uuid_key(pack["pack_id"]) not in existing_ids:
                existing.append({
                    "pack_id": uuid_key(pack["pack_id"]),
                    "version": pack.get("version", [1, 0, 0])
                })
                existing_ids.add(uuid_key(pack["pack_id"]))
                added = True
        if added:
            if not dry_run:
                save_json_safe_with_backup(file_path, existing)
            changed_files += 1
    return changed_files


def set_world_enabled_packs(world_dir: Path, enable_pack_records: list, disable_pack_ids: set, dry_run: bool = False):
    """Enable or disable packs directly in world pack JSON without modifying files on disk."""
    from .manifest import version_array
    changed = False
    for kind, file_path in world_pack_paths(world_dir).items():
        existing = read_pack_list(file_path, strict=True) if file_path.exists() else []
        original = list(existing)
        # Remove disabled packs
        existing = [e for e in existing if e.get("pack_id") not in disable_pack_ids]
        # Append newly enabled packs
        existing_ids = {e.get("pack_id") for e in existing}
        for prec in enable_pack_records:
            if prec.get("kind") == kind and uuid_key(prec.get("pack_id")) not in existing_ids:
                existing.append({
                    "pack_id": uuid_key(prec["pack_id"]),
                    "version": version_array(prec.get("version"))
                })
                existing_ids.add(uuid_key(prec["pack_id"]))
        if existing != original:
            if not dry_run:
                save_json_safe_with_backup(file_path, existing)
            changed = True
    return changed



def pack_folder_name(pack_dir, manifest, kind=None, source_name=None):
    name = title_for_pack(Path(pack_dir), manifest, source_name)
    version = manifest_version_label(manifest)
    suffix = f" v{version}" if version != "unknown" else ""
    if kind in ("rp", "bp"):
        return safe_folder_component(f"{name}{suffix} {kind.upper()}")
    return safe_folder_component(f"{name}{suffix}")


def unique_pack_dest(base, folder_name, pack_id, claimed_records=None):
    """Return base/folder_name, suffixed with ' 2', ' 3'... if a different pack already claims it."""
    from .manifest import load_json
    claimed = {}
    for rec in claimed_records or []:
        claimed[str(Path(rec["path"]))] = rec.get("pack_id")
    candidate = base / folder_name
    n = 2
    while True:
        other = claimed.get(str(candidate))
        disk_id = None
        manifest_path = candidate / "manifest.json"
        if manifest_path.exists():
            try:
                disk_id = load_json(manifest_path).get("header", {}).get("uuid")
            except Exception:
                disk_id = None
        if (other is None or other == pack_id) and (disk_id is None or disk_id == pack_id):
            return candidate
        candidate = base / f"{folder_name} {n}"
        n += 1

def addon_group_key_from_name(name: str, fallback: str = "") -> str:
    text = re.sub(r"§.", "", str(name)).lower()
    text = re.sub(
        r"[\[\(]\s*(bp|rp|resource|resources|behavior|behaviour|texture|textures|addon|add-on|pack|world)\s*[\]\)]",
        " ",
        text,
    )
    text = re.sub(
        r"\s+-\s+(resource|resources|texture|textures|behavior|behaviour|addon|add-on|pack)\b.*$",
        " ",
        text,
    )
    text = re.sub(r"\b(resource|resources|behavior|behaviour|texture|textures)\s+pack\b", " ", text)
    text = re.sub(r"\b(bp|rp|world)\b", " ", text)
    text = re.sub(r"\s+", " ", text).strip(" -_")
    version_prefix = re.match(r"^(.+?\b\d+(?:\.\d+){1,3})\b", text)
    if version_prefix:
        text = version_prefix.group(1).strip(" -_")
    return text or fallback


def addon_display_name(name: str) -> str:
    return clean_pack_title(name)


def version_sort_value(version):
    return ".".join(map(str, version)) if isinstance(version, list) else str(version or "")


def format_group_versions(group):
    versions = {
        kind: version_sort_value(item.get("version"))
        for kind, item in group["items"].items()
        if item.get("version") is not None
    }
    if not versions:
        return ""
    if len(set(versions.values())) == 1:
        return f" {c_gray('v' + next(iter(versions.values())))}"
    parts = []
    if "bp" in versions:
        parts.append(f"BP v{versions['bp']}")
    if "rp" in versions:
        parts.append(f"RP v{versions['rp']}")
    return f" {c_gray(' / '.join(parts))}"


def read_server_level_name(server_dir: Path) -> Optional[str]:
    props = server_dir / "server.properties"
    if not props.exists():
        return None
    for line in props.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if line.startswith("level-name="):
            return line.split("=", 1)[1].strip() or None
    return None


def world_pack_order_maps(world_dir: Path):
    maps = {}
    for kind, file_name in (("bp", "world_behavior_packs.json"), ("rp", "world_resource_packs.json")):
        entries = read_pack_list(world_dir / file_name)
        kind_map = {}
        for index, entry in enumerate(entries):
            pack_id = entry.get("pack_id")
            if pack_id and pack_id not in kind_map:
                kind_map[pack_id] = index
        maps[kind] = kind_map
    return maps


def sort_addons_for_uninstall(candidates: list, world_dir: Optional[Path] = None):
    if not world_dir:
        return candidates
    order_maps = world_pack_order_maps(world_dir)
    kind_order = {"rp": 0, "bp": 1}
    return sorted(
        candidates,
        key=lambda pack: (
            kind_order.get(pack["kind"], 9),
            order_maps.get(pack["kind"], {}).get(pack.get("pack_id"), 999999),
            pack["name"].lower(),
        ),
    )


def default_world_dir(server_dir: Path) -> Optional[Path]:
    worlds_dir = server_dir / "worlds"
    prop_name = read_server_level_name(server_dir)
    if prop_name and (worlds_dir / prop_name).is_dir():
        return worlds_dir / prop_name
    existing = visible_folders(worlds_dir)
    return existing[0] if len(existing) == 1 else None


def unique_world_pack_folder(base: Path, desired_name: str, current: Path) -> Path:
    candidate = safe_child_path(base, desired_name, desired_name)
    if candidate.resolve() == current.resolve() or not candidate.exists():
        return candidate
    index = 2
    while True:
        candidate_name = f"{desired_name}-{index}"
        candidate = safe_child_path(base, candidate_name, candidate_name)
        if not candidate.exists():
            return candidate
        index += 1


def normalize_world_local_pack_folders(world_dir: Path, source_name=None):
    renamed = []
    for kind, folder_name in (("bp", "behavior_packs"), ("rp", "resource_packs")):
        base = world_dir / folder_name
        if not base.exists():
            continue
        for pack_dir in sorted([p for p in base.iterdir() if p.is_dir()], key=lambda p: p.name.lower()):
            manifest_path = pack_dir / "manifest.json"
            if not manifest_path.exists():
                continue
            try:
                manifest = load_manifest(manifest_path)
            except Exception as e:
                log.warning("Cannot read world-local pack manifest %s: %s", manifest_path, e)
                continue
            from .manifest import detect_pack_kinds
            if kind not in detect_pack_kinds(manifest):
                continue
            desired_name = pack_folder_name(pack_dir, manifest, kind, source_name)
            dest = unique_world_pack_folder(base, desired_name, pack_dir)
            if dest.resolve() == pack_dir.resolve():
                continue
            log.info("Rename world-local pack folder: %s -> %s", pack_dir, dest)
            pack_dir.rename(dest)
            renamed.append({"kind": kind, "old": pack_dir.name, "new": dest.name})
    return renamed


def reorder_entry_label(row):
    return f"{addon_kind_label(row['items'])} {row['name']}{format_group_versions(row)}{source_suffix_for_items(row['items'])}"


def print_installed_addon_overview(server_dir: Path, world_dir: Optional[Path] = None):
    installed = get_installed_addons(server_dir, world_dir=world_dir)
    print()
    if not installed:
        level_name = "Not set"
        prop_path = server_dir / "server.properties"
        if prop_path.exists():
            for line in prop_path.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("level-name="):
                    level_name = line.split("=", 1)[1].strip()
                    break
        if world_dir:
            is_active_props = (world_dir.name == level_name or (world_dir.name.casefold() == level_name.casefold()))
            status_text = "currently used on server.properties" if is_active_props else "not currently used on server.properties"
            ui_panel("🌍 Active Packs Enabled in World", [
                ("Selected world", c_bold(world_dir.name)),
                ("Status", c_gray(status_text)),
                f"{ui_badge('WARN', 'warn')} No addons are currently installed on this server to manage.",
                ("Next Step", "Choose option [1] (Install & Enable) to add new addon pack archives first."),
            ], kind="warn")
        else:
            ui_panel("🌍 Active Packs Enabled in World", [
                f"{ui_badge('WARN', 'warn')} No installed addons found in behavior_packs/resource_packs.",
                ("Next Step", "Choose option [1] (Install & Enable) to add new addon pack archives first."),
            ], kind="warn")
        return

    rows = []
    active_uuids = set()
    if world_dir:
        rows = world_ordered_addon_rows(server_dir, world_dir)
        for row in rows:
            for item in row.get("items", {}).values():
                if item.get("pack_id"):
                    active_uuids.add(item["pack_id"])

        # Check if selected world matches server.properties level-name
        level_name = "Not set"
        prop_path = server_dir / "server.properties"
        if prop_path.exists():
            for line in prop_path.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("level-name="):
                    level_name = line.split("=", 1)[1].strip()
                    break

        is_active_props = (world_dir.name == level_name or (world_dir.name.casefold() == level_name.casefold()))
        status_text = "currently used on server.properties" if is_active_props else "not currently used on server.properties"

        if rows:
            ui_panel("🌍 Active Packs Enabled in World", [
                ("Selected world", c_bold(world_dir.name)),
                ("Status", c_gray(status_text)),
            ], kind="ok")
            for index, row in enumerate(rows, 1):
                kind_text = addon_kind_label(row["items"])
                print(f"  {ui_badge(str(index), 'muted')} {kind_text} {row['name']}{format_group_versions(row)}{source_suffix_for_items(row['items'])}")
        else:
            ui_panel("🌍 Active Packs Enabled in World", [
                ("Selected world", c_bold(world_dir.name)),
                ("Status", c_gray(status_text)),
                f"{ui_badge('WARN', 'warn')} No enabled pack entries found in this world.",
                ("Next", "Choose Install addon to enable packs."),
            ], kind="warn")

    # Show available packs on disk that are NOT currently enabled in this world
    inactive_groups = {}
    for pack in installed:
        uuid = pack.get("pack_id")
        if uuid and uuid in active_uuids:
            continue
        name = pack["name"]
        group = inactive_groups.setdefault(name, {"name": name, "items": {}})
        group["items"][pack["kind"]] = pack

    if inactive_groups:
        print()
        ui_panel("📦 Available Addons on Disk (Not Enabled in World)", [
            ("Status", c_gray("Found in behavior_packs/ / resource_packs/ but ignored by Minecraft.")),
            ("Action", "Select " + c_gray("[ 1 ] Install Addon") + " to enable them without duplicates."),
        ])
        for index, group in enumerate(sorted(inactive_groups.values(), key=lambda x: x["name"].lower()), 1):
            kind_text = addon_kind_label(group["items"])
            print(f"  {ui_badge('-', 'muted')} {kind_text} {group['name']}{format_group_versions(group)}{source_suffix_for_items(group['items'])}")


def addon_group_label(group):
    return f"{addon_kind_label(group['items'])} {group['name']}{format_group_versions(group)}"


def addon_kind_label(items):
    labels = []
    if "bp" in items:
        labels.append(ui_badge("BP", "accent"))
    if "rp" in items:
        labels.append(ui_badge("RP", "info"))
    return " ".join(labels)


def world_ordered_addon_rows(server_dir: Path, world_dir: Path):
    pack_lookup = installed_pack_lookup(server_dir, world_dir=world_dir)
    groups = {}
    for kind, file_name, kind_order in (
        ("bp", "world_behavior_packs.json", 0),
        ("rp", "world_resource_packs.json", 1),
    ):
        entries = read_pack_list(world_dir / file_name)
        for index, entry in enumerate(entries, 1):
            pack_id = entry.get("pack_id", "")
            installed = pack_lookup.get((pack_id, kind)) or {}
            name = installed.get("name") or f"Unknown pack {pack_id[:8]}"
            version = entry.get("version") or installed.get("version")
            key = addon_group_key_from_name(name, pack_id or f"{kind}:{index}")
            group = groups.setdefault(key, {
                "names": [],
                "items": {},
                "orders": [],
            })
            group["names"].append(addon_display_name(name))
            group["items"][kind] = {
                "pack_id": pack_id,
                "name": name,
                "version": version,
                "source": pack_source_label(world_dir, pack_id, kind),
            }
            group["orders"].append((index, kind_order))

    rows = []
    for group in groups.values():
        rows.append({
            "name": min(group["names"], key=lambda value: (len(value), value.lower())),
            "items": group["items"],
            "order": min(group["orders"]),
        })
    return sorted(rows, key=lambda row: (row["order"], row["name"].lower()))


def combined_world_reorder_entries(server_dir: Path, world_dir: Path):
    pack_lookup = installed_pack_lookup(server_dir, world_dir=world_dir)
    groups = {}
    for kind, path in world_pack_paths(world_dir).items():
        entries = read_pack_list(path)
        for index, entry in enumerate(entries):
            pack_id = entry.get("pack_id", "")
            installed = pack_lookup.get((pack_id, kind)) or {}
            name = installed.get("name") or f"Unknown pack {pack_id[:8]}"
            key = addon_group_key_from_name(name, pack_id or f"{kind}:{index}")
            if key in groups and not any(item.get("pack_id") == pack_id for item in groups[key]["items"].values()):
                key = f"{key}:{pack_id}"
            group = groups.setdefault(key, {
                "names": [],
                "items": {},
                "orders": [],
            })
            group["names"].append(addon_display_name(name))
            group["items"][kind] = {
                "entry": entry,
                "pack_id": pack_id,
                "name": name,
                "version": entry.get("version"),
                "source": pack_source_label(world_dir, pack_id, kind),
            }
            group["orders"].append((index, 0 if kind == "bp" else 1))

    rows = []
    for group in groups.values():
        rows.append({
            "name": min(group["names"], key=lambda value: (len(value), value.lower())),
            "items": group["items"],
            "order": min(group["orders"]),
        })
    return sorted(rows, key=lambda row: (row["order"], row["name"].lower()))


def split_combined_reorder_entries(entries):
    split = {"bp": [], "rp": []}
    for row in entries:
        for kind in ("bp", "rp"):
            item = row["items"].get(kind)
            if item:
                split[kind].append(item["entry"])
    return split


def rollback_reorder_backups(backups):
    """Compatibility wrapper for older mapping-based reorder callers."""
    changes = list(backups.items()) if isinstance(backups, dict) else backups
    return rollback_world_pack_updates(changes)


def save_combined_world_order(world_dir: Path, entries: list, dry_run: bool = False):
    paths = world_pack_paths(world_dir)
    split = split_combined_reorder_entries(entries)
    updates = {
        path: split[kind]
        for kind, path in paths.items()
        if path.exists() or split[kind]
    }
    return write_world_pack_updates(updates, dry_run)


def _pack_source_scope(pack: dict) -> str:
    world_dir = pack.get("world_dir")
    return f"local:{Path(world_dir).resolve()}" if world_dir else "global"


def group_uninstall_candidates(candidates: list):
    groups = {}
    for index, pack in enumerate(candidates):
        title = addon_group_key_from_name(pack["name"], pack.get("pack_id") or pack["name"])
        scope = _pack_source_scope(pack)
        key = f"{title}:{scope}"
        if key in groups and pack["kind"] in groups[key]["items"]:
            key = f"{key}:{Path(pack['path']).resolve()}"
        group = groups.setdefault(key, {
            "names": [],
            "items": {},
            "packs": [],
            "order": index,
            "source_scope": scope,
        })
        group["names"].append(addon_display_name(pack["name"]))
        group["items"][pack["kind"]] = pack
        group["packs"].append(pack)
        group["order"] = min(group["order"], index)

    result = []
    for group in groups.values():
        group["name"] = min(group["names"], key=lambda value: (len(value), value.lower()))
        result.append(group)
    return sorted(result, key=lambda group: (group["order"], group["name"].lower()))


def pack_source_exists(server_dir: Path, world_dir: Path, pack_id: str, kind: str, excluded_paths=()) -> bool:
    """Check whether a world can still load UUID/kind after selected folders vanish."""
    excluded = {Path(path).resolve() for path in excluded_paths}
    target_id = uuid_key(pack_id)
    folder_name = "resource_packs" if kind == "rp" else "behavior_packs"
    global_folders = [folder_name, f"development_{folder_name}"]
    bases = [server_dir / name for name in global_folders] + [world_dir / folder_name]
    for base in bases:
        if not base.exists():
            continue
        for pack_dir in base.iterdir():
            if not pack_dir.is_dir() or pack_dir.resolve() in excluded:
                continue
            manifest_path = pack_dir / "manifest.json"
            if not manifest_path.exists():
                continue
            try:
                manifest = load_manifest(manifest_path)
                header = manifest.get("header")
                if isinstance(header, dict) and uuid_key(header.get("uuid")) == target_id:
                    return True
            except Exception:
                continue
    return False


def world_pack_removal_updates(worlds, packs: list, server_dir: Path, excluded_paths=()) -> dict[Path, list]:
    """Remove world references only when no selected UUID/kind source remains usable."""
    excluded = [*excluded_paths, *(pack.get("path") for pack in packs if pack.get("path"))]
    selected = {
        (uuid_key(pack.get("pack_id")), pack.get("kind"))
        for pack in packs
        if pack.get("pack_id") and pack.get("kind") in {"bp", "rp"}
    }
    updates = {}
    for world_dir in worlds:
        for kind, path in world_pack_paths(world_dir).items():
            if not path.exists():
                continue
            existing = read_pack_list(path, strict=True)
            removable_ids = {
                pack_id
                for pack_id, selected_kind in selected
                if selected_kind == kind
                and not pack_source_exists(server_dir, world_dir, pack_id, kind, excluded)
            }
            updated = [entry for entry in existing if uuid_key(entry.get("pack_id")) not in removable_ids]
            if updated != existing:
                updates[path] = updated
    return updates


def disable_pack_in_world(world_dir: Path, pack: dict, track_config_change=None, dry_run: bool = False):
    """Backward-compatible single-pack removal using UUID/kind identity."""
    server_dir = world_dir.parent.parent
    updates = world_pack_removal_updates([world_dir], [pack], server_dir, [pack.get("path", "")])
    if not updates:
        return False
    changes = write_world_pack_updates(updates, dry_run)
    if track_config_change:
        for path, backup in changes:
            track_config_change(path, backup)
    return True

def set_server_level_name(server_dir: Path, world_name: str, on_prepared=None):
    """Set server.properties level-name and register its rollback backup first."""
    props = server_dir / "server.properties"
    content = props.read_text(encoding="utf-8", errors="ignore") if props.exists() else ""
    lines = content.splitlines()
    found = False
    new_lines = []
    for line in lines:
        if line.strip().startswith("level-name="):
            new_lines.append(f"level-name={world_name}")
            found = True
        else:
            new_lines.append(line)
    if not found:
        new_lines.append(f"level-name={world_name}")
    backup = write_text(props, "\n".join(new_lines) + "\n", on_prepared=on_prepared)
    return props, backup

def template_world_default_name(src_world: Path) -> str:
    levelname_file = src_world / "levelname.txt"
    default_name = levelname_file.read_text(errors="ignore").strip() if levelname_file.exists() else src_world.name
    return default_name or src_world.name

def next_bedrock_world_name(worlds_dir: Path) -> str:
    """Suggest Bedrock level, Bedrock level-2, Bedrock level-3, etc."""
    base = "Bedrock level"
    existing = {folder.name.lower() for folder in visible_folders(worlds_dir)}
    if base.lower() not in existing:
        return base
    index = 2
    while True:
        candidate = f"{base}-{index}"
        if candidate.lower() not in existing:
            return candidate
        index += 1

def check_texturepack_required(server_dir):
    props = server_dir / "server.properties"
    if not props.exists():
        return False
    content = props.read_text(encoding="utf-8", errors="ignore")
    for line in content.splitlines():
        if line.strip().startswith("texturepack-required="):
            parts = line.split("=", 1)
            if len(parts) > 1:
                return parts[1].strip().lower() == "true"
    return False

def set_texturepack_required(server_dir, on_prepared=None):
    props = server_dir / "server.properties"
    if not props.exists():
        return None
    content = props.read_text(encoding="utf-8", errors="ignore")
    lines = content.splitlines()
    found = False
    new_lines = []
    for line in lines:
        if line.strip().startswith("texturepack-required="):
            new_lines.append("texturepack-required=true")
            found = True
        else:
            new_lines.append(line)
    if not found:
        new_lines.append("texturepack-required=true")
    # Use consistent newlines (\n) for cross-platform compatibility
    return write_text(props, "\n".join(new_lines) + "\n", on_prepared=on_prepared)

def imported_world_path(world):
    return world["path"] if isinstance(world, dict) else world


def import_world_as_new(
    src_world: Path,
    worlds_dir: Path,
    default_name: str,
    server_dir: Path,
    source_name=None,
    transaction_worlds=None,
    transaction_config_changes=None,
):
    """Create a new world from an extracted template directory."""
    from ..ui.terminal import ask, ui_kv, ui_status, yes_no
    from .manifest import safe_world_name
    from .transaction import safe_child_path, safe_copytree

    suggested_name = next_bedrock_world_name(worlds_dir)
    if suggested_name != default_name:
        ui_kv("Suggested folder", suggested_name)
    while True:
        world_name = safe_world_name(ask(f"New world folder name for template {src_world.name}", suggested_name))
        dest = safe_child_path(worlds_dir, world_name, world_name)
        if dest.exists():
            ui_status("warn", f"World folder already exists: {world_name}. Choose another name or replace existing world.")
            continue
        break

    record = {
        "path": dest,
        "backup": None,
        "prepared": False,
        "action": "created",
        "source": src_world.name,
        "renamed_local_packs": [],
        "level_name_changed": False,
        "manual_level_name": False,
        "config_changes": [],
    }
    def track_world_backup(backup):
        record["backup"] = backup
        record["prepared"] = True
        if transaction_worlds is not None and record not in transaction_worlds:
            transaction_worlds.append(record)

    safe_copytree(src_world, dest, track_world_backup)
    record["renamed_local_packs"] = normalize_world_local_pack_folders(dest, source_name)

    if yes_no(f'Set server.properties level-name to "{world_name}" so server uses this new world?', True):
        def track_config_backup(backup):
            change = (server_dir / "server.properties", backup)
            record["config_changes"].append(change)
            if transaction_config_changes is not None:
                transaction_config_changes.append(change)

        set_server_level_name(server_dir, world_name, track_config_backup)
        record["level_name_changed"] = True
        ui_status("ok", f"server.properties level-name={world_name}")
    else:
        record["manual_level_name"] = True
        ui_status("info", "server.properties not changed. Set level-name manually if server should load this world.")
    return record


def import_world_replace(src_world: Path, existing_worlds, source_name=None, transaction_worlds=None):
    """Replace an existing world with the template's world content."""
    from ..ui.terminal import ui_status, yes_no
    from ..ui.pickers import choose_world_to_replace
    from .transaction import replace_copytree

    dest = choose_world_to_replace(existing_worlds)
    if dest is None:
        ui_status("warn", "Skipped world import.")
        return None

    ui_status("err", f"This replaces current world folder and progress: {dest.name}")
    ui_status("err", "A backup will be created first, but active world progress will be overwritten.")
    if not yes_no("Replace this world now?", False):
        ui_status("warn", "Skipped world replacement.")
        return None

    record = {
        "path": dest,
        "backup": None,
        "prepared": False,
        "action": "replaced",
        "source": src_world.name,
        "renamed_local_packs": [],
        "level_name_changed": False,
        "manual_level_name": False,
        "config_changes": [],
    }
    def track_world_backup(backup):
        record["backup"] = backup
        record["prepared"] = True
        if transaction_worlds is not None and record not in transaction_worlds:
            transaction_worlds.append(record)

    replace_copytree(src_world, dest, track_world_backup)
    record["renamed_local_packs"] = normalize_world_local_pack_folders(dest, source_name)
    return record


def import_world_dir(src_world, server_dir, source_name=None, transaction_worlds=None, transaction_config_changes=None):
    """Interactive world import: create new or replace existing."""
    from ..ui.terminal import ask, c_divider, is_exit_choice, ui_kv, ui_option, ui_status

    worlds_dir = server_dir / "worlds"
    worlds_dir.mkdir(parents=True, exist_ok=True)

    src_world = Path(src_world)
    default_name = template_world_default_name(src_world)
    existing_worlds = visible_folders(worlds_dir)

    print(c_divider(f"World import: {src_world.name}"))
    ui_kv("Template name", default_name)
    ui_option("1", "Create new independent world", "does not touch existing worlds")
    if existing_worlds:
        ui_option("2", "Replace existing world", "backs up then overwrites world progress")
    ui_option("0", "Skip world import")

    while True:
        choice = ask("World import action", "1", allow_exit=False)
        if is_exit_choice(choice):
            ui_status("warn", "Skipped world import.")
            return None
        if choice == "1":
            return import_world_as_new(
                src_world,
                worlds_dir,
                default_name,
                server_dir,
                source_name,
                transaction_worlds,
                transaction_config_changes,
            )
        if choice == "2" and existing_worlds:
            return import_world_replace(src_world, existing_worlds, source_name, transaction_worlds)
        valid = "0, 1, or 2" if existing_worlds else "0 or 1"
        ui_status("warn", f"Choose {valid}.")
