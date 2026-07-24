# Bedrock Addon Installer (BDS Addon Installer)

Interactive Python CLI package for installing, uninstalling, and managing Minecraft Bedrock Dedicated Server (BDS) addons.

It supports resource packs, behavior packs, combined addons, nested addon archives, world/template imports, dry-run previews, safe archive extraction, and transactional rollback.

## Requirements

- Python 3
- A valid Minecraft Bedrock Server folder containing:
  - `server.properties`
  - `bedrock_server.exe` on Windows, or `bedrock_server` on Linux/macOS

## Quick start

Run the package directory as a module:

```bash
python -m bdsAddonInstaller.main
```

## Supported addon formats

The installer accepts:
- `.mcpack`, `.mcaddon`, `.mctemplate`
- `.zip`, `.tar.gz`, `.tgz`, `.tar.bz2`

## Core Features

### Install Flow & Folder Naming
In contrast to manual installation which commonly extracts zipped folders containing messy titles, the installer automatically names the destination folders based on a cleaned combination of the addon title and its version. 
For example, `WAILA.v5.1.1.r4isen1920.mcaddon` installs as:
- `WAILA v5.1.1 BP`
- `WAILA v5.1.1 RP`

If two addons map to the same name, the installer auto-suffixes duplicates (e.g. `WAILA v5.1.1 BP 2`) to ensure no data is accidentally overwritten. 

### World/Template Import
World template manifests are metadata only and are not installed as BP/RP. A world is imported *only* when the archive contains a full world folder with `level.dat` and `levelname.txt`. 

### Uninstall Flow
Uninstall is a safe process. Addon folders and configurations are not deleted permanently by default. Instead they are moved into a centralized backup directory:
```
bdsAddonInstaller/.temp/backups/<server-name>/bp/
bdsAddonInstaller/.temp/backups/<server-name>/rp/
```
The installer removes the references from the active world's JSON files `world_behavior_packs.json` and `world_resource_packs.json` safely.

### Reorder Flow
The reorder UI merges matching BP and RP items into a single row to help you easily reorder addon priority correctly across both behaviour and resource boundaries at the same time. Saving will write to both `world_behavior_packs.json` and `world_resource_packs.json` transactionally.

### Install Transaction Safety
The installer provides atomic safety: Cancelled installations, failed operations, or disk conflicts correctly trigger roll-backs, undoing partially copied packs and rolling back JSON files to prevent server corruption.

## Standard Modes

**Dry-run mode (`--dry-run`)**
Preview actions, conflict scans, and destination paths without writing files to disk.

**Inspect mode (`--inspect`)**
Inspect an addon archive without installing it. Does not extract files to disk.

**Force Delete Uninstall (`--force-delete`)**
During the uninstall flow, skip moving to `.temp/` backups and permanently delete the folders instead.
