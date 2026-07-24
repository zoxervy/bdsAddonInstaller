"""
Installation summary dashboard with visual indicators.
"""
from pathlib import Path
from typing import List, Tuple

from .terminal import (
    c_bold, c_cyan, c_green, c_yellow, c_gray, c_red,
    ui_panel, ui_kv, ui_status, plural, ui_badge
)


def print_install_dashboard(archive_results, dep_missing, dry_run=False):
    """
    Print an enhanced visual dashboard summarizing installation results.

    Args:
        archive_results: List of (archive_name, packs, worlds) tuples
        dep_missing: List of missing dependencies
        dry_run: Whether this was a dry run
    """
    # Calculate totals
    total_archives = len(archive_results)
    total_packs = sum(len(packs) for _, packs, _ in archive_results)
    total_worlds = sum(len(worlds) for _, _, worlds in archive_results)
    total_bp = sum(len([p for p in packs if p["kind"] == "bp"]) for _, packs, _ in archive_results)
    total_rp = sum(len([p for p in packs if p["kind"] == "rp"]) for _, packs, _ in archive_results)

    # Build overview panel
    overview_rows = [
        ("Archives Processed", c_cyan(plural(total_archives, 'file'))),
        ("Packs Installed", f"{c_green(str(total_packs))} total ({total_bp} BP, {total_rp} RP)"),
    ]

    if total_worlds > 0:
        overview_rows.append(("Worlds Imported", c_yellow(plural(total_worlds, 'world'))))

    if dry_run:
        overview_rows.append(("Mode", ui_badge("DRY-RUN", "warn")))

    # Dependency status
    if dep_missing:
        dep_count = len(set(p["pack_id"] for p, _, _ in dep_missing))
        overview_rows.append(("Dependencies", f"{c_red('⚠')} {dep_count} {plural(dep_count, 'issue')}"))
    else:
        overview_rows.append(("Dependencies", f"{c_green('✓')} All satisfied"))

    ui_panel("📊 Installation Summary", overview_rows, kind="ok")

    # Per-archive breakdown
    for archive_name, packs, worlds in archive_results:
        if not packs and not worlds:
            continue

        print()
        print(f"  {c_bold(archive_name)}")

        # Show packs
        if packs:
            bp_packs = [p for p in packs if p["kind"] == "bp"]
            rp_packs = [p for p in packs if p["kind"] == "rp"]

            if bp_packs:
                for p in bp_packs:
                    version = ".".join(map(str, p["version"]))
                    print(f"    {c_green('✓')} [BP] {p['name']} {c_gray(f'v{version}')}")

            if rp_packs:
                for p in rp_packs:
                    version = ".".join(map(str, p["version"]))
                    print(f"    {c_green('✓')} [RP] {p['name']} {c_gray(f'v{version}')}")

        # Show worlds
        if worlds:
            for w in worlds:
                action = w.get("action", "imported")
                action_icon = "🔄" if action == "replaced" else "➕"
                world_name = w.get("source", "Unknown")
                print(f"    {action_icon} World: {c_cyan(world_name)}")

    # Dependency issues detail
    if dep_missing:
        print()
        ui_status("err", f"⚠ {plural(len(dep_missing), 'dependency issue')} detected")
        for pack, dep, status in dep_missing:
            dep_uuid = dep['uuid']
            dep_ver = dep.get('version', 'any')
            if status == "version_mismatch":
                print(f"    {c_red('✗')} {pack['name']} requires {c_yellow(dep_uuid)} v{dep_ver} (version mismatch)")
            else:
                print(f"    {c_red('✗')} {pack['name']} requires {c_yellow(dep_uuid)} v{dep_ver} (missing)")


def print_uninstall_dashboard(removed_packs, world_name, dry_run=False):
    """
    Print a visual dashboard for uninstallation results.

    Args:
        removed_packs: List of pack dicts that were removed
        world_name: Name of the world where packs were removed
        dry_run: Whether this was a dry run
    """
    total = len(removed_packs)
    bp_count = len([p for p in removed_packs if p.get("kind") == "bp"])
    rp_count = len([p for p in removed_packs if p.get("kind") == "rp"])

    overview_rows = [
        ("Packs Removed", f"{c_cyan(str(total))} total ({bp_count} BP, {rp_count} RP)"),
        ("From World", c_yellow(world_name)),
    ]

    if dry_run:
        overview_rows.append(("Mode", ui_badge("DRY-RUN", "warn")))

    ui_panel("📊 Uninstall Summary", overview_rows, kind="ok")

    print()
    for pack in removed_packs:
        kind_label = "BP" if pack.get("kind") == "bp" else "RP"
        print(f"  {c_red('✗')} [{kind_label}] {pack.get('name', 'Unknown')}")


def print_reorder_dashboard(packs, kind_label, world_name):
    """
    Print a visual dashboard showing the new pack order.

    Args:
        packs: List of pack dicts in their new order
        kind_label: "BP" or "RP"
        world_name: Name of the world
    """
    overview_rows = [
        ("Pack Type", f"{c_cyan(kind_label)} ({plural(len(packs), 'pack')})"),
        ("World", c_yellow(world_name)),
    ]

    ui_panel("📊 Load Order Updated", overview_rows, kind="ok")

    print()
    for idx, pack in enumerate(packs, 1):
        print(f"  {c_cyan(str(idx))}. {pack.get('name', 'Unknown')}")
