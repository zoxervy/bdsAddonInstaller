"""
Enhanced error messages and help text with actionable suggestions.
"""
from .terminal import ui_status, c_bold, c_cyan, c_yellow


def error_no_server_dir():
    """Error when server directory not found."""
    ui_status("err", "Server directory not found.")
    print(f"\n  {c_cyan('→')} Make sure you're running this from your BDS server directory")
    print(f"  {c_cyan('→')} Or specify the path: {c_bold('./main.py --server /path/to/server')}")


def error_no_world_selected():
    """Error when world selection is required but none selected."""
    ui_status("err", "No world selected.")
    print(f"\n  {c_cyan('→')} A world is required for this operation")
    print(f"  {c_cyan('→')} Select a world from the menu or use: {c_bold('--world <name>')}")


def error_no_addons_found(search_paths):
    """Error when no addon archives found in search paths."""
    ui_status("err", "No addon archives found.")
    paths = ", ".join(str(p.name) if hasattr(p, 'name') else str(p) for p in search_paths)
    print(f"\n  {c_cyan('→')} Searched in: {paths}")
    print(f"  {c_cyan('→')} Supported formats: .zip, .mcpack, .mcaddon")
    print(f"  {c_cyan('→')} Add files manually with the 'm' key in the picker")


def error_no_installed_addons():
    """Error when no installed addons found for uninstall."""
    ui_status("warn", "No installed addons found.")
    print(f"\n  {c_cyan('→')} Install some addons first using the install menu")


def error_invalid_manifest(archive_name, reason):
    """Warning for invalid manifest in archive."""
    ui_status("warn", f"Invalid manifest: {archive_name}")
    print(f"  {c_yellow('⚠')} Reason: {reason}")
    print(f"  {c_cyan('→')} Check if the addon is corrupted or incompatible")


def error_install_conflict(conflicts):
    """Display installation conflicts with clear explanation."""
    ui_status("warn", f"Found {len(conflicts)} pack conflict(s)")
    print(f"\n  {c_yellow('⚠')} These packs will replace existing versions:")
    for conflict in conflicts[:5]:  # Show first 5
        print(f"    • {conflict}")
    if len(conflicts) > 5:
        print(f"    ... and {len(conflicts) - 5} more")


def warn_cancelled(operation="Operation"):
    """Generic cancellation warning."""
    ui_status("warn", f"{operation} cancelled.")


def warn_no_selection():
    """Warning when user makes no selection."""
    ui_status("warn", "No files selected.")
    print(f"  {c_cyan('→')} Use Space to select files, Enter to confirm")


def warn_dry_run():
    """Warning that dry-run mode is active."""
    ui_status("info", "DRY-RUN mode: no changes will be made")


def help_install():
    """Help text for install operation."""
    print(f"\n{c_bold('Install Help:')}")
    print(f"  {c_cyan('→')} Select addon files (.zip, .mcpack, .mcaddon)")
    print(f"  {c_cyan('→')} Files will be extracted to behavior_packs/ and resource_packs/")
    print(f"  {c_cyan('→')} World configs will be updated automatically")


def help_uninstall():
    """Help text for uninstall operation."""
    print(f"\n{c_bold('Uninstall Help:')}")
    print(f"  {c_cyan('→')} Select packs to remove from server")
    print(f"  {c_cyan('→')} Type {c_bold('DELETE')} to confirm removal")
    print(f"  {c_cyan('→')} Backups are created before deletion (unless force delete)")


def help_reorder():
    """Help text for reorder operation."""
    print(f"\n{c_bold('Reorder Help:')}")
    print(f"  {c_cyan('→')} Change pack loading order in world")
    print(f"  {c_cyan('→')} Higher priority packs load first")
    print(f"  {c_cyan('→')} Important for packs that override each other")


def success_install(count, world_name=None):
    """Success message for installation."""
    ui_status("ok", f"Installed {count} addon(s) successfully")
    if world_name:
        print(f"  {c_cyan('→')} Configured in world: {c_bold(world_name)}")


def success_uninstall(count, cleaned_worlds=0):
    """Success message for uninstall."""
    ui_status("ok", f"Removed {count} pack(s) successfully")
    if cleaned_worlds:
        print(f"  {c_cyan('→')} Cleaned {cleaned_worlds} world config(s)")


def success_reorder(world_name):
    """Success message for reorder."""
    ui_status("ok", "Pack order updated successfully")
    print(f"  {c_cyan('→')} World: {c_bold(world_name)}")
