#!/usr/bin/env python3
"""
Bedrock Addon Installer — Modular CLI Main Entry Point.
Automatically scans parent directory one level above addon_installer/ by default.
"""
import argparse
import json
import logging
import os
import shutil
import sys
from pathlib import Path
from typing import Optional

# Fix python import path to allow running as `python3 addon_installer/main.py`
INSTALLER_DIR = Path(__file__).resolve().parent
PARENT_DIR = INSTALLER_DIR.parent
if str(PARENT_DIR) not in sys.path:
    sys.path.insert(0, str(PARENT_DIR))

from bdsAddonInstaller.ui.terminal import (
    c_bold, c_cyan, c_divider, c_err, c_gray, c_green, c_info, c_ok, c_red, c_warn, c_yellow,
    enable_colors, is_exit_choice, plural, print_progress, short_path,
    ui_badge, ui_banner, ui_kv, ui_option, ui_pack_presence, ui_panel, ui_phase,
    ui_status, ui_step, ui_subitem, ask, yes_no
)
from bdsAddonInstaller.ui.messages import (
    error_no_addons_found, error_no_installed_addons, warn_no_selection,
    warn_cancelled, help_install, success_install, success_uninstall
)
from bdsAddonInstaller.ui.dashboard import print_install_dashboard
from bdsAddonInstaller.core.manifest import (
    check_dependencies, clean_name, detect_pack_kinds, format_version, load_json,
    manifest_dependencies, manifest_display_name, manifest_kind_label,
    title_for_pack, validate_uuid, version_array
)
from bdsAddonInstaller.core.transaction import (
    backup_existing, rollback_install, rollback_path, safe_copytree, write_text,
    uninstall_backup_path, safe_child_path, visible_folders
)
from bdsAddonInstaller.core.archive import (
    build_archive_batch_context, confirm_install_conflicts, extract_archive_to_temp,
    dry_run_install_manifest, format_detected_content, inspect_archive, list_archives,
    load_manifests_from_archive, manifest_pack_records, pack_kind_counts,
    print_archive_batch_overview, print_install_conflicts, print_pack_kind_notice,
    process_nested_archives, scan_addon_content, scan_install_conflicts,
    validate_archive, validate_install_manifest, world_template_count
)
from bdsAddonInstaller.core.world import (
    addon_group_label, check_texturepack_required, combined_world_reorder_entries,
    default_world_dir, disable_pack_in_world, find_installed_pack_path,
    get_installed_addons, group_uninstall_candidates, imported_world_path,
    installed_pack_lookup, normalize_world_local_pack_folders, pack_folder_name,
    print_installed_addon_overview, reorder_entry_label, rollback_reorder_backups,
    save_combined_world_order, set_texturepack_required, sort_addons_for_uninstall,
    unique_pack_dest, unique_world_pack_folder, world_ordered_addon_rows,
    apply_world_pack_state, rollback_world_pack_updates, world_pack_removal_updates,
    write_world_pack_updates
)
from bdsAddonInstaller.ui.pickers import (
    choose_archives, choose_server_dir, choose_world, format_server_version, get_key,
    looks_like_server_dir, server_binary_name, server_binary_path, validate_server_dir
)

log = logging.getLogger("bedrock_addon")
DRY_RUN = False


def setup_logging(dry_run: bool = False):
    log.setLevel(logging.DEBUG)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
    log_file = Path("addonInstaller.log").resolve()
    if not dry_run:
        has_fh = any(isinstance(h, logging.FileHandler) for h in log.handlers)
        if not has_fh:
            fh = logging.FileHandler(log_file, encoding="utf-8")
            fh.setLevel(logging.DEBUG)
            fh.setFormatter(fmt)
            log.addHandler(fh)
    has_sh = any(isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler) for h in log.handlers)
    if not has_sh:
        sh = logging.StreamHandler(sys.stderr)
        sh.setLevel(logging.WARNING)
        sh.setFormatter(fmt)
        log.addHandler(sh)
    log.info("Bedrock Addon Installer started (modular engine)")
    return None if dry_run else log_file


def print_server_info(server_dir: Path) -> None:
    worlds_dir = server_dir / "worlds"
    world_count = len(visible_folders(worlds_dir)) if worlds_dir.exists() else 0
    
    # Read server level name
    level_name = "Not set"
    prop_path = server_dir / "server.properties"
    if prop_path.exists():
        for line in prop_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("level-name="):
                level_name = line.split("=", 1)[1].strip()
                break

    installed = get_installed_addons(server_dir)
    bp_count = sum(1 for p in installed if p["kind"] == "bp")
    rp_count = sum(1 for p in installed if p["kind"] == "rp")

    rows = [
        ("Server Path", short_path(server_dir, 65)),
        ("Binary", server_binary_path(server_dir).name),
        ("Version", format_server_version(server_dir)),
        ("Active World", f"{c_bold(level_name)} ({plural(world_count, 'world')} available)"),
    ]
    ui_panel("🎮 Server Dashboard Summary", rows, kind="ok")


def process_archive(
    archive,
    server_dir,
    batch_context=None,
    transaction_installed=None,
    transaction_worlds=None,
    transaction_config_changes=None,
):
    """Process one archive, registering every mutable operation with the outer rollback."""
    archive = Path(archive).expanduser().resolve()
    batch_context = batch_context or {}
    batch_available_versions = batch_context.get("available_versions", {})
    validate_archive(archive)
    size_mb = archive.stat().st_size / (1024 * 1024)

    if DRY_RUN:
        ui_phase("Dry-run scan", "reads manifests without extraction")
        installed = []
        manifest_items = load_manifests_from_archive(archive)
        bp_count, rp_count = pack_kind_counts(manifest_items)
        template_count = world_template_count(manifest_items)
        ui_subitem(c_gray("Detected:"), format_detected_content(bp_count, rp_count, template_count, 0))
        print_pack_kind_notice(manifest_items, batch_available_versions)
        ui_phase("Simulate install")
        for manifest_name, manifest in manifest_items:
            try:
                result = dry_run_install_manifest(
                    manifest_name, manifest, server_dir, archive.name,
                    claimed_records=(transaction_installed or []) + installed,
                )
                for pack in result:
                    kind_label = "RP" if pack["kind"] == "rp" else "BP"
                    ui_subitem(c_ok(f"{kind_label}"), f"{pack['name']} {c_gray('-> ' + short_path(pack['path']))}")
                installed.extend(result)
            except Exception as e:
                ui_status("warn", f"Skip invalid manifest: {manifest_name} ({e})")
                log.warning("Skip invalid manifest %s in %s: %s", manifest_name, archive, e)
        return installed, []

    from bdsAddonInstaller.ui.animations import Spinner
    extract_spinner = Spinner(f"Extract archive {size_mb:.1f} MB", style="lines" if os.name == "nt" else "dots").start()
    try:
        tmp = extract_archive_to_temp(archive)
        extract_spinner.stop(f"Extracted archive {size_mb:.1f} MB")
    except BaseException as e:
        extract_spinner.stop(f"Extract failed: {e}", symbol="✗", color_func=c_red)
        raise

    installed = []
    imported_worlds = []
    try:
        ui_phase("Scan content")
        manifests, world_dirs = scan_addon_content(tmp)
        manifest_items = []
        for manifest_path in manifests:
            try:
                from bdsAddonInstaller.core.manifest import validate_manifest_structure
                manifest_items.append((manifest_path, validate_manifest_structure(load_json(manifest_path), str(manifest_path))))
            except Exception as e:
                ui_status("warn", f"Skip invalid manifest: {manifest_path} ({e})")
                log.warning("Skip invalid manifest %s: %s", manifest_path, e)
        bp_count, rp_count = pack_kind_counts(manifest_items)
        template_count = world_template_count(manifest_items)
        ui_subitem(c_gray("Detected:"), format_detected_content(bp_count, rp_count, template_count, len(world_dirs)))
        print_pack_kind_notice(manifest_items, batch_available_versions)

        ui_phase("Install packs")
        installable_items = []
        for manifest_path, manifest in manifest_items:
            try:
                if validate_install_manifest(manifest, str(manifest_path)):
                    installable_items.append((manifest_path, manifest))
            except Exception as e:
                ui_status("warn", f"Skip invalid manifest: {manifest_path} ({e})")
                log.warning("Skip invalid install manifest %s: %s", manifest_path, e)

        for manifest_path, manifest in installable_items:
            result = install_pack_dir(
                manifest_path.parent,
                manifest,
                server_dir,
                archive.name,
                transaction_installed,
            )
            for pack in result:
                kind_label = "RP" if pack["kind"] == "rp" else "BP"
                folder = Path(pack["path"]).parent.name + "/" + Path(pack["path"]).name
                version = ".".join(map(str, pack["version"]))
                ui_subitem(c_ok(f"{kind_label}"), f"{pack['name']} {c_gray('v' + version)}")
                ui_subitem(c_gray("   ->"), folder)
            installed.extend(result)

        if world_dirs:
            from bdsAddonInstaller.core.world import import_world_dir
            ui_phase("World imports")
            for world_dir in world_dirs:
                if yes_no(f"Template/world detected: {world_dir.name}. Import world?", True):
                    imported = import_world_dir(
                        world_dir,
                        server_dir,
                        archive.name,
                        transaction_worlds,
                        transaction_config_changes,
                    )
                    if imported:
                        imported_worlds.append(imported)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return installed, imported_worlds


def install_pack_dir(pack_dir, manifest, server_dir, source_name=None, transaction_installed=None):
    """Install one manifest and register each mutable destination before copying."""
    kinds = detect_pack_kinds(manifest)
    if not kinds:
        log.info("Skip non-pack manifest %s: %s", pack_dir, manifest_kind_label(manifest))
        return []

    header = manifest.get("header", {})
    pack_id = validate_uuid(header.get("uuid"), context=str(pack_dir))
    version = version_array(header.get("version"))
    pack_name = title_for_pack(Path(pack_dir), manifest, source_name)
    log.info("Pack found: %s | kind=%s | uuid=%s | version=%s", pack_name, kinds, pack_id, version)

    installed = []
    for kind in kinds:
        base = server_dir / ("resource_packs" if kind == "rp" else "behavior_packs")
        if not DRY_RUN:
            base.mkdir(parents=True, exist_ok=True)
        else:
            ui_status("info", f"Ensure dir: {base}")
        dest = unique_pack_dest(
            base, pack_folder_name(pack_dir, manifest, kind, source_name),
            pack_id, transaction_installed,
        )
        record = {
            "pack_id": pack_id,
            "version": version,
            "path": str(dest),
            "backup": None,
            "prepared": False,
            "replaced_path": None,
            "replaced_backup": None,
            "replaced_prepared": False,
            "name": pack_name,
            "kind": kind,
            "dependencies": manifest_dependencies(manifest),
        }
        installed.append(record)
        if transaction_installed is not None:
            transaction_installed.append(record)

        existing_dest = find_installed_pack_path(server_dir, pack_id, kind)
        if existing_dest and existing_dest.resolve() != dest.resolve():
            if not yes_no(f"Pack UUID already exists in {existing_dest.name}. Replace and rename folder?", True):
                raise RuntimeError("Cancelled because the pack UUID is already installed.")
            replaced_backup = backup_existing(existing_dest)
            record["replaced_path"] = str(existing_dest)
            record["replaced_backup"] = str(replaced_backup) if replaced_backup else None
            record["replaced_prepared"] = True
            log.info("Remove old pack folder after rename: %s", existing_dest)
            if not DRY_RUN:
                shutil.rmtree(existing_dest)

        def track_destination_backup(backup):
            record["backup"] = str(backup) if backup else None
            record["prepared"] = True

        safe_copytree(pack_dir, dest, track_destination_backup)
    return installed


def print_summary(archive_results, dep_missing) -> None:
    """Print a separate summary for each addon/archive."""
    for archive_name, packs, worlds in archive_results:
        rows = [
            ("Installed", plural(len(packs), "pack")),
            ("Imported worlds", plural(len(worlds), "world")),
        ]
        if DRY_RUN:
            rows.append(("Mode", ui_badge("DRY-RUN", "warn")))
        ui_panel(f"Summary: {archive_name}", rows, kind="ok")

        seen = set()
        for p in packs:
            pid = p["pack_id"]
            if pid not in seen:
                seen.add(pid)
                ui_status("ok", f"{p['name']} {c_gray('(' + pid + ')')}")

        bp_packs = [x for x in packs if x["kind"] == "bp"]
        has_bp = len(bp_packs) > 0
        ui_pack_presence("Behavior Pack", has_bp)
        if has_bp:
            for p in bp_packs:
                ui_kv("  Location", p["path"])
                ui_kv("  Version", ".".join(map(str, p["version"])))

        rp_packs = [x for x in packs if x["kind"] == "rp"]
        has_rp = len(rp_packs) > 0
        ui_pack_presence("Resource Pack", has_rp)
        if has_rp:
            for p in rp_packs:
                ui_kv("  Location", p["path"])
                ui_kv("  Version", ".".join(map(str, p["version"])))

        for w in worlds:
            path = imported_world_path(w)
            action_label = "replaced existing world" if w.get("action") == "replaced" else "created new world"
            ui_kv("  World", path)
            ui_kv("  Source", w.get("source", "unknown"))
            ui_kv("  Action", action_label)
            if w.get("backup"):
                ui_kv("  Backup", w["backup"])
            renamed_local_packs = w.get("renamed_local_packs") or []
            if renamed_local_packs:
                ui_kv("  Local packs renamed", plural(len(renamed_local_packs), "folder"))
                for renamed in renamed_local_packs:
                    ui_kv("    Folder", f"{renamed['old']} -> {renamed['new']}")
            if w.get("level_name_changed"):
                ui_kv("  server.properties", "level-name updated")
            elif w.get("manual_level_name"):
                ui_kv("  server.properties", "manual level-name update needed")

        pack_ids = {p["pack_id"] for p in packs}
        local_issues = [(p, d, status) for p, d, status in dep_missing if p["pack_id"] in pack_ids]
        if local_issues:
            ui_status("err", f"Action needed: {plural(len(local_issues), 'manifest dependency issue', 'manifest dependency issues')}.")
            ui_kv("  Note", "Dependency type is unknown; it may be BP, RP, or another pack.")
            for pack, dep, status in local_issues:
                ui_kv("  Pack", c_err(pack["name"]))
                if status == "version_mismatch":
                    ui_kv("  Needs", f"{c_yellow(dep['uuid'])} version {dep.get('version')} (installed version differs)")
                else:
                    ui_kv("  Needs", f"{c_yellow(dep['uuid'])} version {dep.get('version')} (missing)")
        else:
            ui_status("ok", "No missing or mismatched dependencies.")


def enable_pack(world_dir: Path, pack: dict, track_config_change=None):
    file_name = "world_resource_packs.json" if pack["kind"] == "rp" else "world_behavior_packs.json"
    path = world_dir / file_name
    path.parent.mkdir(parents=True, exist_ok=True)

    from bdsAddonInstaller.core.world import read_pack_list
    packs = read_pack_list(path, strict=True)

    pack_entry = {
        "pack_id": pack["pack_id"],
        "version": pack["version"],
    }
    # Update or append
    existing_idx = next((i for i, p in enumerate(packs) if isinstance(p, dict) and p.get("pack_id") == pack["pack_id"]), None)
    if existing_idx is not None:
        packs[existing_idx] = pack_entry
    else:
        packs.insert(0, pack_entry)

    new_text = json.dumps(packs, indent=2) + "\n"
    if not DRY_RUN:
        callback = (lambda backup: track_config_change(path, backup)) if track_config_change else None
        write_text(path, new_text, on_prepared=callback)


def parse_args():
    parser = argparse.ArgumentParser(description="Setup Bedrock RP/BP addons into a server folder (Modular Engine).")
    parser.add_argument("--dry-run", action="store_true", help="Preview actions without writing files.")
    parser.add_argument("--force-delete", action="store_true", help="Permanently delete addon folders during uninstall.")
    parser.add_argument("--inspect", metavar="PATH", help="Inspect addon archive contents without installing.")
    return parser.parse_args()


def main():
    global DRY_RUN
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except AttributeError:
        pass

    args = parse_args()
    DRY_RUN = args.dry_run

    if not DRY_RUN and not args.inspect:
        # Garbage collect abandoned extracts from previous crashes
        from bdsAddonInstaller.core.transaction import _package_dir
        import shutil
        stale_temp = _package_dir() / ".temp" / "extracts"
        if stale_temp.exists():
            shutil.rmtree(stale_temp, ignore_errors=True)

    # Target default search root: ONE DIRECTORY LEVEL ABOVE addon_installer/
    search_root = PARENT_DIR.resolve()

    log_file = setup_logging(DRY_RUN or bool(args.inspect))
    enable_colors(log)

    if args.inspect:
        inspect_archive(Path(args.inspect).expanduser().resolve())
        return

    ui_banner(log_file, DRY_RUN, args.force_delete)

    # Step 1: Choose server (Default root is parent directory) and Target World
    ui_step(1, "Choose server & world", f"Default root: {search_root.name}/")
    server_dir = choose_server_dir(search_root)
    ui_status("ok", f"Server selected: {server_dir}")
    print_server_info(server_dir)

    print()
    ui_kv("Next Step", "Select the specific game world you want to manage addons in:")
    selected_world_dir = choose_world(server_dir, [], dry_run=DRY_RUN)
    ui_status("ok", f"World selected: {selected_world_dir.name}")

    while True:
        # Step 2: Choose action
        ui_step(2, "Choose action")
        print_installed_addon_overview(server_dir, selected_world_dir)
        print()
        ui_option("1", "📥  Install & Enable", f"import archive files and activate them directly in {selected_world_dir.name}")
        ui_option("2", "⚡  Enable / Disable", f"quickly turn on/off installed server packs in {selected_world_dir.name}")
        ui_option("3", "🗑️   Uninstall Addon", f"remove pack references from {selected_world_dir.name} and delete / backup pack folders")
        ui_option("4", "🔄  Reorder Load Order", f"adjust BP/RP priority cleanly inside {selected_world_dir.name}")
        ui_option("5", "🌐  Switch World", "switch target management to a different game world folder")
        ui_option("0", "❌  Exit", "close application")

        action_choice = ask("Choose action", "1", allow_exit=False)
        if is_exit_choice(action_choice):
            warn_cancelled()
            return

        if action_choice == "5":
            print()
            ui_kv("Action", "Selecting a new game world...")
            selected_world_dir = choose_world(server_dir, [], dry_run=DRY_RUN)
            ui_status("ok", f"Active editing switched to: {selected_world_dir.name}")
            continue

        if action_choice == "2":
            toggle_addon_state_flow(server_dir, selected_world_dir)
            continue

        if action_choice == "3":
            uninstall_addon_flow(server_dir, selected_world_dir, force_delete=args.force_delete) # type: ignore
            continue

        if action_choice == "4":
            reorder_addon_flow(server_dir, selected_world_dir)
            continue

        if action_choice != "1":
            ui_status("warn", "Invalid option choice. Please choose from 0 to 5.")
            continue

        if not DRY_RUN:
            ui_kv("Tip", "Run with --dry-run first when installing unknown addons.")
        break

    # Step 3: Choose addons to import
    ui_step(3, "Choose addons to install", f"Select files (.mcpack, .mcaddon, .zip) to enable into [{selected_world_dir.name}].")
    archives = choose_archives(server_dir, search_root, world_dir=selected_world_dir)
    if not archives:
        warn_no_selection()
        return
    ui_status("ok", f"{plural(len(archives), 'addon')} selected.")

    installed = []
    imported_worlds = []
    config_changes = []
    archive_results = []
    total_archives = len(archives)

    try:
        # Step 4: Process install
        ui_step(4, "Install", f"Processing {plural(total_archives, 'archive')}.")
        batch_context = build_archive_batch_context(archives, server_dir)
        print_archive_batch_overview(batch_context, total_archives)
        conflicts = scan_install_conflicts(archives, server_dir, batch_context, world_dir=selected_world_dir)
        print_install_conflicts(conflicts)
        if not confirm_install_conflicts(conflicts):
            ui_status("warn", "Install cancelled - no files were copied.")
            return

        for idx, archive in enumerate(archives, 1):
            size_str = f"{archive.stat().st_size / (1024*1024):.1f} MB"
            print(c_divider(f"Archive {idx}/{total_archives}: {archive.name}"))
            ui_kv("Size", size_str)
            packs, worlds = process_archive(
                archive,
                server_dir,
                batch_context,
                installed,
                imported_worlds,
                config_changes,
            )
            if DRY_RUN:
                installed.extend(packs)
                imported_worlds.extend(worlds)
            archive_results.append((archive.name, packs, worlds))

        if not installed:
            ui_status("warn", "No RP/BP packs were installed.")
            return

        # If world templates were imported, offer to switch to one
        if imported_worlds:
            print(c_divider("Imported worlds"))
            for i, w in enumerate(imported_worlds, 1):
                from bdsAddonInstaller.core.world import imported_world_path
                path = imported_world_path(w)
                ui_option(str(i), path.name, str(path))
            if yes_no("Switch to an imported world template?", False):
                selected_world_dir = choose_world(server_dir, imported_worlds, dry_run=DRY_RUN)
                ui_status("ok", f"World switched to: {selected_world_dir.name}")

        # Step 5: Enable packs in world
        ui_step(5, "Enable packs")
        for pack in installed:
            kind_label = "RP" if pack["kind"] == "rp" else "BP"
            json_file = "world_resource_packs.json" if pack["kind"] == "rp" else "world_behavior_packs.json"

            def track_config_change(path, backup):
                config_changes.append((path, backup))

            enable_pack(selected_world_dir, pack, track_config_change)
            ui_status("ok", f"[{kind_label}] {pack['name']} -> {json_file}")

        if any(pack["kind"] == "rp" for pack in installed):
            if not check_texturepack_required(server_dir):
                if yes_no("\nSet texturepack-required=true so clients automatically download the pack?", True):
                    def track_texturepack_change(backup):
                        config_changes.append((server_dir / "server.properties", backup))

                    set_texturepack_required(server_dir, track_texturepack_change)
                    ui_status("ok", "texturepack-required=true")

        # Step 6: Summary
        ui_step(6, "Summary")
        dep_missing = check_dependencies(installed, get_installed_addons(server_dir) + installed)
        print_install_dashboard(archive_results, dep_missing, dry_run=DRY_RUN)
        print(c_divider())
        ui_status("ok", "Restart bedrock_server to apply changes.")
        ui_kv("Backups", "bdsAddonInstaller/.temp/backups/ keeps uninstall backups.")
        print()
    except KeyboardInterrupt:
        rollback_install(installed, imported_worlds, config_changes)
        raise
    except Exception:
        rollback_install(installed, imported_worlds, config_changes)
        raise


def toggle_addon_state_flow(server_dir: Path, world_dir: Optional[Path] = None):
    from bdsAddonInstaller.ui.pickers import choose_existing_world, choose_toggle_enabled_state
    from bdsAddonInstaller.core.world import addon_kind_label, format_group_versions, read_world_config_uuids
    if not world_dir:
        world_dir = choose_existing_world(server_dir)
    if not world_dir:
        return

    installed = get_installed_addons(server_dir, world_dir=world_dir)
    toggle_records = {}
    for pack in installed:
        key = (pack.get("pack_id"), pack.get("kind"))
        if key[0] and key[1] and key not in toggle_records:
            toggle_records[key] = pack
    installed = list(toggle_records.values())
    if not installed:
        print()
        ui_panel("⚡ Fast Pack State Switches (Paired BP & RP)", [
            ("Status", "No installed addons exist on this server to enable or disable."),
            ("What happened?", f"We searched in {server_dir.name} and inside {world_dir.name}, but zero Resource/Behavior packs were found on disk."),
            ("How to Fix", "Return to the main menu and pick option [1] (Install & Enable) to import some .mcpack or .mcaddon archives first!")
        ], kind="warn")
        print()
        ask("Press [Enter] to return to the main menu...", "", allow_exit=True)
        return

    enabled_uuids = read_world_config_uuids(world_dir)
    ui_panel("⚡ Fast Pack State Switches (Paired BP & RP)", [
        ("World", f"Managing target world: [{world_dir.name}]"),
        ("Controls", "Use ↑/↓ to move, Space to set the pending ON/OFF state, then Enter to apply."),
        ("Paired Addon", "One row controls both Behavior + Resource packs together when both are available.")
    ], kind="info")

    groups = group_uninstall_candidates(installed)
    picker_entries = []
    for group in groups:
        packs = [
            pack for pack in group["packs"]
            if pack.get("pack_id") and pack.get("kind") in {"bp", "rp"}
        ]
        active_packs = [
            pack for pack in packs
            if (pack["pack_id"], pack["kind"]) in enabled_uuids
        ]
        active_kinds = {pack["kind"].upper() for pack in active_packs}
        missing_kinds = {pack["kind"].upper() for pack in packs if pack not in active_packs}
        is_partial = bool(active_packs) and len(active_packs) != len(packs)
        state_hint = ""
        if is_partial:
            state_hint = f"{c_yellow('[ PARTIAL: ' + '/'.join(sorted(active_kinds)) + ' ON, ' + '/'.join(sorted(missing_kinds)) + ' OFF ]')}"
        picker_entries.append({
            "label": f"{addon_kind_label(group['items'])} {group['name']}{format_group_versions(group)}",
            "packs": packs,
            "active_packs": active_packs,
            "currently_enabled": bool(active_packs),
            "state_hint": state_hint,
        })

    desired_on, touched, confirmed = choose_toggle_enabled_state(picker_entries)
    if not confirmed:
        ui_status("info", "State changes cancelled. No pack references were modified.")
        return

    desired_on = set(desired_on)
    to_turn_on = []
    to_turn_off = set()
    for index in touched:
        entry = picker_entries[index]
        was_on = entry["currently_enabled"]
        should_be_on = index in desired_on
        if should_be_on and not was_on:
            to_turn_on.extend(entry["packs"])
        elif not should_be_on and was_on:
            to_turn_off.update((pack["pack_id"], pack["kind"]) for pack in entry["active_packs"])
        elif should_be_on and entry["state_hint"]:
            to_turn_on.extend(entry["packs"])

    if to_turn_off or to_turn_on:
        apply_world_pack_state(world_dir, to_turn_on, to_turn_off, DRY_RUN)
        if to_turn_off:
            ui_status("ok", f"Disabled {len(to_turn_off)} pack reference(s) in {world_dir.name}.")
        if to_turn_on:
            ui_status("ok", f"Enabled {len(to_turn_on)} pack reference(s) in {world_dir.name}.")
    else:
        ui_status("info", "No state changes requested.")


def reorder_addon_flow(server_dir: Path, world_dir: Optional[Path] = None):
    from bdsAddonInstaller.ui.pickers import choose_existing_world, reorder_packs_keyboard, reorder_packs_text
    if not world_dir:
        world_dir = choose_existing_world(server_dir)
    if not world_dir:
        return
    entries = combined_world_reorder_entries(server_dir, world_dir)
    if not entries:
        print()
        ui_panel("🔄 Reorder Load Order Priority", [
            ("Status", f"Zero enabled addon entries exist in world [{world_dir.name}]."),
            ("Explanation", "You can only reorder priority for addons that have already been attached and activated in this game world!"),
            ("How to Fix", "Select option [1] (Install & Enable) to add mods or option [2] (Enable / Disable) to turn on existing server packs in this world first.")
        ], kind="warn")
        print()
        ask("Press [Enter] to return to the main menu...", "", allow_exit=True)
        return
    if sys.stdin.isatty():
        should_save = reorder_packs_keyboard(entries)
    else:
        should_save = reorder_packs_text(entries)
    if not should_save:
        ui_status("warn", "Reorder cancelled - no changes made.")
        return

    changes = []
    try:
        changes = save_combined_world_order(world_dir, entries, DRY_RUN)
        ui_status("ok", "Saved reordered Behavior Packs and Resource Packs.")
        for path, backup in changes:
            ui_kv("Saved", path.name)
            if backup:
                ui_kv("Backup", backup)
        committed = yes_no("Commit this reorder change?", True)
    except KeyboardInterrupt:
        rollback_world_pack_updates(changes)
        ui_status("warn", "Reorder cancelled - restored previous order.")
        raise
    if not committed:
        rollback_world_pack_updates(changes)
        ui_status("warn", "Reorder discarded. Restored previous order.")
    else:
        ui_status("ok", "Reorder committed.")


def uninstall_addon_flow(server_dir: Path, world_dir: Optional[Path] = None, force_delete: bool = False):
    from bdsAddonInstaller.ui.pickers import choose_existing_world, choose_addons_keyboard, choose_addons_text
    from bdsAddonInstaller.core.transaction import backup_root_for_path, _package_dir
    pkg_dir = _package_dir()
    candidates = get_installed_addons(server_dir)
    if not candidates:
        print()
        ui_panel("🗑️ Addon Uninstaller", [
            ("Status", "Nothing to uninstall or delete."),
            ("Explanation", f"We found zero packs installed across the server's global or world storage folders in [{server_dir.name}]."),
            ("Advice", "Your server is currently completely clean of any user-installed mods or resource packs.")
        ], kind="warn")
        print()
        ask("Press [Enter] to return to the main menu...", "", allow_exit=True)
        return

    if not world_dir:
        world_dir = choose_existing_world(server_dir)
    if world_dir:
        candidates = sort_addons_for_uninstall(candidates, world_dir)
        ui_status("info", f"Sorted uninstall list by pack order in world: {world_dir.name}")
    else:
        ui_status("warn", "Using folder/name order because no world was selected.")

    grouped_candidates = group_uninstall_candidates(candidates)
    if sys.stdin.isatty():
        selected_groups = choose_addons_keyboard(grouped_candidates)
    else:
        selected_groups = choose_addons_text(grouped_candidates)

    if not selected_groups:
        ui_status("warn", "Uninstall cancelled - no addons removed.")
        return

    to_remove = [pack for group in selected_groups for pack in group["packs"]]

    delete_label = "permanently deleted" if force_delete else "moved to backup folders"
    total_addons = len(selected_groups)
    total_folders = len(to_remove)
    if force_delete:
        ui_panel("Warning: permanent deletion", [
            f"{ui_badge('DANGER', 'danger')} Selected addon folders will be deleted permanently.",
            "Recovery is only possible from your own backups.",
            ("Total", f"{plural(total_addons, 'addon')} ({plural(total_folders, 'folder')})"),
        ], kind="danger")
    else:
        backup_root = backup_root_for_path(server_dir, server_dir)
        try:
            backup_display = str(backup_root.relative_to(pkg_dir.parent))
        except ValueError:
            backup_display = str(backup_root)
        ui_panel("Uninstall preview", [
            f"{ui_badge('INFO', 'info')} Selected addon folders will be moved to backups.",
            ("Backup root", backup_display),
            ("Total", f"{plural(total_addons, 'addon')} ({plural(total_folders, 'folder')})"),
        ])
    print(c_divider("Selected for removal"))
    for i, group in enumerate(selected_groups, 1):
        print(f"\n  {ui_badge(str(i), 'danger')} {c_bold(addon_group_label(group))}")
        for pack in group["packs"]:
            kind_tag = "BP" if pack["kind"] == "bp" else "RP"
            try:
                rel_path = Path(pack["path"]).relative_to(server_dir)
            except ValueError:
                rel_path = pack["path"]
            print(f"     {ui_badge(kind_tag, 'info' if kind_tag == 'RP' else 'accent')}  {c_gray(str(rel_path))}")

    confirm = ask(f"\nType {c_bold('DELETE')} to confirm, or press Enter to cancel")
    if confirm != "DELETE":
        ui_status("warn", "Cancelled.")
        return

    worlds_dir = server_dir / "worlds"
    existing_worlds = visible_folders(worlds_dir)
    from bdsAddonInstaller.core.world import read_pack_list
    for existing_world in existing_worlds:
        for file_name in ("world_behavior_packs.json", "world_resource_packs.json"):
            config_path = existing_world / file_name
            if config_path.exists():
                read_pack_list(config_path, strict=True)

    total = len(to_remove)
    total_addons = len(selected_groups)
    action_label = "Deleting" if force_delete else "Removing"
    print(c_divider(f"{action_label} {plural(total_addons, 'addon')} ({plural(total, 'folder')})"))
    moved_backups = []
    config_changes = []
    updates = world_pack_removal_updates(
        existing_worlds, to_remove, server_dir, [pack["path"] for pack in to_remove]
    )

    def move_or_delete_folders():
        for idx, pack in enumerate(to_remove, 1):
            pack_path = Path(pack["path"])
            kind_label = "RP" if pack["kind"] == "rp" else "BP"
            backup = uninstall_backup_path(server_dir, pack_path, pack["kind"])
            print(f"\n  {ui_badge(f'{idx}/{total}', 'accent')} {c_bold(pack['name'])} {ui_badge(kind_label, 'info')}")
            if DRY_RUN:
                ui_status("warn", f"Dry-run: folder would be {delete_label}.")
                continue
            if not pack_path.exists():
                continue
            if force_delete:
                log.info("Permanently delete: %s", pack_path)
                shutil.rmtree(pack_path)
                ui_status("ok", "Folder deleted.")
            else:
                backup.parent.mkdir(parents=True, exist_ok=True)
                log.info("Move to backup: %s -> %s", pack_path, backup)
                moved_backups.append((pack_path, backup))
                shutil.move(str(pack_path), str(backup))
                ui_status("ok", "Moved to backup.")

    try:
        if force_delete:
            config_changes = write_world_pack_updates(updates, DRY_RUN)
            move_or_delete_folders()
        else:
            move_or_delete_folders()
            config_changes = write_world_pack_updates(updates, DRY_RUN)
        if config_changes:
            ui_status("ok", f"Removed stale references from {plural(len(config_changes), 'world config file')}.")
    except BaseException as e:
        ui_status("err", f"Uninstall error: {e}.")
        if force_delete:
            log.error("Permanent deletion failed after world references were removed; keeping JSON changes.")
            ui_status("warn", "Permanent deletion partially completed. World references remain removed.")
        else:
            ui_status("warn", "Rolling back changes...")
            rollback_world_pack_updates(config_changes)
            for pack_path, backup in reversed(moved_backups):
                try:
                    if backup.exists() and not pack_path.exists():
                        shutil.move(str(backup), str(pack_path))
                        ui_status("warn", f"Restored folder: {pack_path}")
                except BaseException as rollback_error:
                    log.error("Cannot restore folder %s: %s", pack_path, rollback_error)
        raise

    ui_panel("Uninstall complete", [
        (f"Total {action_label.lower()}", f"{plural(total_addons, 'addon')} ({plural(total, 'folder')})"),
    ], kind="ok")
    for group in selected_groups:
        ui_status("ok", addon_group_label(group))
    print(c_divider())
    ui_status("ok", "Restart bedrock_server to apply changes.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        ui_status("warn", "Cancelled.")
    except Exception as e:
        ui_status("err", f"Error: {e}")
        log.exception("Fatal error")
        sys.exit(1)
