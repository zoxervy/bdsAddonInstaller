import io
import json
import os
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

PACKAGE_PARENT = Path(__file__).resolve().parents[2]
if str(PACKAGE_PARENT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_PARENT))

from bdsAddonInstaller import main as installer_main
from bdsAddonInstaller.core.archive import (
    ExtractionBudget, load_manifests_from_archive, process_nested_archives,
    safe_extract, safe_extract_tar, validate_install_manifest,
)
from bdsAddonInstaller.core.manifest import parse_json_string, validate_manifest_structure
from bdsAddonInstaller.core.transaction import rollback_path, write_text
from bdsAddonInstaller.core.world import (
    apply_world_pack_state, get_installed_addons, group_uninstall_candidates,
    read_pack_list, register_into_world, rollback_world_pack_updates,
    write_world_pack_updates, world_pack_removal_updates,
)


class TransactionTests(unittest.TestCase):
    def test_atomic_write_registers_backup_before_replace(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "packs.json"
            path.write_text("old", encoding="utf-8")
            prepared = []
            real_replace = os.replace

            def checked_replace(source, target):
                self.assertEqual(len(prepared), 1)
                self.assertEqual(prepared[0].read_text(encoding="utf-8"), "old")
                real_replace(source, target)

            with mock.patch("bdsAddonInstaller.core.transaction.os.replace", checked_replace):
                write_text(path, "new", on_prepared=prepared.append)
            self.assertEqual(path.read_text(encoding="utf-8"), "new")

    def test_failed_temp_write_preserves_original(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "packs.json"
            path.write_text("old", encoding="utf-8")
            with mock.patch(
                "bdsAddonInstaller.core.transaction.tempfile.NamedTemporaryFile",
                side_effect=OSError("disk full"),
            ):
                with self.assertRaises(OSError):
                    write_text(path, "new")
            self.assertEqual(path.read_text(encoding="utf-8"), "old")

    def test_missing_rollback_backup_does_not_delete_current_file(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "packs.json"
            missing = Path(temp) / "missing.bak"
            path.write_text("current", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                rollback_path(path, missing)
            self.assertEqual(path.read_text(encoding="utf-8"), "current")


class JsonTests(unittest.TestCase):
    def test_strict_pack_list_refuses_malformed_existing_file(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "world_behavior_packs.json"
            path.write_text("{broken", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                read_pack_list(path, strict=True)

    def test_trailing_comma_parser_preserves_string_contents(self):
        value = parse_json_string('{"text": ",}", "items": [1,],}')
        self.assertEqual(value, {"text": ",}", "items": [1]})

    def test_registration_deduplicates_input_uuid(self):
        with tempfile.TemporaryDirectory() as temp:
            world = Path(temp)
            pack_id = "11111111-1111-1111-1111-111111111111"
            packs = [
                {"kind": "bp", "pack_id": pack_id.upper(), "version": [1, 0, 0]},
                {"kind": "bp", "pack_id": pack_id, "version": [1, 0, 0]},
            ]
            register_into_world(world, packs)
            data = json.loads((world / "world_behavior_packs.json").read_text(encoding="utf-8"))
            self.assertEqual(len(data), 1)
            self.assertEqual(data[0]["pack_id"], pack_id)


class ArchiveTests(unittest.TestCase):
    def test_tar_link_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "bad.tar.gz"
            with tarfile.open(archive, "w:gz") as tar:
                info = tarfile.TarInfo("link")
                info.type = tarfile.SYMTYPE
                info.linkname = "../../outside"
                tar.addfile(info)
            with self.assertRaises(RuntimeError):
                safe_extract_tar(archive, Path(temp) / "out")

    def test_zip_backslash_directory_extracts_as_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "windows.zip"
            with zipfile.ZipFile(archive, "w") as zf:
                zf.writestr("folder\\", b"")
                zf.writestr("folder\\manifest.json", b"{}")
            target = Path(temp) / "out"
            safe_extract(archive, target)
            self.assertTrue((target / "folder").is_dir())
            self.assertEqual((target / "folder" / "manifest.json").read_bytes(), b"{}")

    def test_zip_windows_unsafe_name_is_rejected_before_extract(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "bad.zip"
            with zipfile.ZipFile(archive, "w") as zf:
                zf.writestr("CON.txt", b"bad")
            target = Path(temp) / "out"
            with self.assertRaises(RuntimeError):
                safe_extract(archive, target)
            self.assertFalse(target.exists())

    def test_zip_case_collision_is_rejected_before_extract(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "collision.zip"
            with zipfile.ZipFile(archive, "w") as zf:
                zf.writestr("Pack/manifest.json", b"{}")
                zf.writestr("pack/MANIFEST.json", b"{}")
            target = Path(temp) / "out"
            with self.assertRaises(RuntimeError):
                safe_extract(archive, target)
            self.assertFalse(target.exists())

    def test_nested_budget_is_shared(self):
        with tempfile.TemporaryDirectory() as temp:
            inner = io.BytesIO()
            with zipfile.ZipFile(inner, "w", zipfile.ZIP_STORED) as zf:
                zf.writestr("payload.bin", b"123456")
            outer = Path(temp) / "outer.zip"
            with zipfile.ZipFile(outer, "w", zipfile.ZIP_STORED) as zf:
                zf.writestr("inner.mcpack", inner.getvalue())
            target = Path(temp) / "out"
            budget = ExtractionBudget(limit_bytes=len(inner.getvalue()) + 5)
            safe_extract(outer, target, budget)
            with self.assertRaises(RuntimeError):
                safe_extract(target / "inner.mcpack", target / "nested", budget)

    def test_zip_directory_entries_count_against_budget(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "dirs.zip"
            with zipfile.ZipFile(archive, "w") as zf:
                zf.writestr("first/", b"")
                zf.writestr("second/", b"")
            target = Path(temp) / "out"
            with self.assertRaises(RuntimeError):
                safe_extract(archive, target, ExtractionBudget(max_files=1))
            self.assertFalse(target.exists())

    def test_tar_directory_entries_count_against_budget(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "dirs.tar"
            with tarfile.open(archive, "w") as tar:
                for name in ("first/", "second/"):
                    info = tarfile.TarInfo(name)
                    info.type = tarfile.DIRTYPE
                    tar.addfile(info)
            target = Path(temp) / "out"
            with self.assertRaises(RuntimeError):
                safe_extract_tar(archive, target, ExtractionBudget(max_files=1))
            self.assertFalse(target.exists())

    def test_tar_gz_high_compression_ratio_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "bomb.tar.gz"
            payload = b"0" * (1024 * 1024)
            with tarfile.open(archive, "w:gz") as tar:
                info = tarfile.TarInfo("payload.bin")
                info.size = len(payload)
                tar.addfile(info, io.BytesIO(payload))
            target = Path(temp) / "out"
            with self.assertRaises(RuntimeError):
                safe_extract_tar(archive, target)
            self.assertFalse(target.exists())

    def test_nested_archive_inside_user_extracted_directory_is_processed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "root"
            user_dir = root / "_extracted_user"
            user_dir.mkdir(parents=True)
            inner = user_dir / "inner.mcpack"
            with zipfile.ZipFile(inner, "w") as zf:
                zf.writestr("manifest.json", b"{}")
            process_nested_archives(root)
            self.assertFalse(inner.exists())
            extracted = list(user_dir.glob(".bds-addon-extract-*"))
            self.assertEqual(len(extracted), 1)
            self.assertTrue((extracted[0] / "manifest.json").exists())

    def test_tar_inspection_skips_corrupt_nested_archive(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "bundle.tar.gz"
            manifest = json.dumps({
                "header": {"uuid": "11111111-1111-1111-1111-111111111111", "version": [1, 0, 0]},
                "modules": [{"type": "data"}],
            }).encode()
            with tarfile.open(archive, "w:gz") as tar:
                info = tarfile.TarInfo("valid/manifest.json")
                info.size = len(manifest)
                tar.addfile(info, io.BytesIO(manifest))
                corrupt = b"not a zip archive"
                info = tarfile.TarInfo("broken.mcpack")
                info.size = len(corrupt)
                tar.addfile(info, io.BytesIO(corrupt))
            manifests = load_manifests_from_archive(archive)
            self.assertEqual(len(manifests), 1)
            self.assertEqual(manifests[0][0], "valid/manifest.json")


class ManifestTests(unittest.TestCase):
    def test_malformed_manifest_structure_is_rejected(self):
        with self.assertRaises(RuntimeError):
            validate_manifest_structure({"header": [], "modules": []})
        with self.assertRaises(RuntimeError):
            validate_manifest_structure({"header": {}, "modules": [{}], "dependencies": {}})

    def test_install_manifest_requires_bedrock_version(self):
        manifest = {
            "header": {"uuid": "11111111-1111-1111-1111-111111111111", "version": "1.0"},
            "modules": [{"type": "data"}],
        }
        with self.assertRaises(RuntimeError):
            validate_install_manifest(manifest, "test")


class WorldTransactionTests(unittest.TestCase):
    def test_toggle_rolls_back_first_json_when_second_write_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            world = Path(temp)
            bp = world / "world_behavior_packs.json"
            rp = world / "world_resource_packs.json"
            bp.write_text("[]\n", encoding="utf-8")
            rp.write_text("[]\n", encoding="utf-8")
            original_bp, original_rp = bp.read_bytes(), rp.read_bytes()
            real_write = write_text
            calls = []

            def fail_second(path, text, **kwargs):
                calls.append(path)
                if len(calls) == 2:
                    raise OSError("simulated write failure")
                return real_write(path, text, **kwargs)

            packs = [
                {"kind": "bp", "pack_id": "11111111-1111-1111-1111-111111111111", "version": [1, 0, 0]},
                {"kind": "rp", "pack_id": "22222222-2222-2222-2222-222222222222", "version": [1, 0, 0]},
            ]
            with mock.patch("bdsAddonInstaller.core.world.write_text", fail_second):
                with self.assertRaises(OSError):
                    apply_world_pack_state(world, packs, set())
            self.assertEqual(bp.read_bytes(), original_bp)
            self.assertEqual(rp.read_bytes(), original_rp)

    def test_removal_clears_stale_version_by_uuid(self):
        with tempfile.TemporaryDirectory() as temp:
            server = Path(temp) / "server"
            world = server / "worlds" / "world"
            world.mkdir(parents=True)
            pack_id = "11111111-1111-1111-1111-111111111111"
            path = world / "world_behavior_packs.json"
            path.write_text(json.dumps([{"pack_id": pack_id, "version": [1, 0, 0]}]), encoding="utf-8")
            pack = {"pack_id": pack_id, "kind": "bp", "path": server / "behavior_packs" / "removed"}
            updates = world_pack_removal_updates([world], [pack], server, [pack["path"]])
            self.assertEqual(updates[path], [])

    def test_local_pack_in_other_world_does_not_preserve_reference(self):
        with tempfile.TemporaryDirectory() as temp:
            server = Path(temp) / "server"
            world_a = server / "worlds" / "a"
            world_b = server / "worlds" / "b"
            local_pack = world_a / "behavior_packs" / "local"
            local_pack.mkdir(parents=True)
            pack_id = "11111111-1111-1111-1111-111111111111"
            (local_pack / "manifest.json").write_text(
                json.dumps({"header": {"uuid": pack_id}}), encoding="utf-8"
            )
            world_b.mkdir(parents=True)
            path = world_b / "world_behavior_packs.json"
            path.write_text(json.dumps([{"pack_id": pack_id, "version": [1, 0, 0]}]), encoding="utf-8")
            pack = {"pack_id": pack_id, "kind": "bp", "path": server / "behavior_packs" / "removed"}
            updates = world_pack_removal_updates([world_a, world_b], [pack], server, [pack["path"]])
            self.assertEqual(updates[path], [])

    def test_local_duplicate_sources_are_independent_uninstall_groups(self):
        with tempfile.TemporaryDirectory() as temp:
            server = Path(temp) / "server"
            pack_id = "11111111-1111-1111-1111-111111111111"
            for world_name in ("a", "b"):
                pack_dir = server / "worlds" / world_name / "behavior_packs" / "same"
                pack_dir.mkdir(parents=True)
                (pack_dir / "manifest.json").write_text(json.dumps({
                    "header": {"uuid": pack_id, "version": [1, 0, 0], "name": "Same"},
                    "modules": [{"type": "data"}],
                }), encoding="utf-8")
            local = [pack for pack in get_installed_addons(server) if pack.get("world_dir")]
            groups = group_uninstall_candidates(local)
            self.assertEqual(len(local), 2)
            self.assertEqual(len(groups), 2)
            self.assertTrue(all(len(group["packs"]) == 1 for group in groups))

    def test_local_removal_keeps_reference_when_global_source_remains(self):
        with tempfile.TemporaryDirectory() as temp:
            server = Path(temp) / "server"
            world = server / "worlds" / "world"
            pack_id = "11111111-1111-1111-1111-111111111111"
            global_pack = server / "behavior_packs" / "global"
            local_pack = world / "behavior_packs" / "local"
            for pack_dir in (global_pack, local_pack):
                pack_dir.mkdir(parents=True)
                (pack_dir / "manifest.json").write_text(json.dumps({"header": {"uuid": pack_id}}), encoding="utf-8")
            config = world / "world_behavior_packs.json"
            config.write_text(json.dumps([{"pack_id": pack_id, "version": [1, 0, 0]}]), encoding="utf-8")
            local = {"pack_id": pack_id, "kind": "bp", "path": local_pack, "world_dir": world}
            updates = world_pack_removal_updates([world], [local], server, [local_pack])
            self.assertEqual(updates, {})


class ForceDeleteTests(unittest.TestCase):
    def test_delete_failure_keeps_world_reference_removed(self):
        with tempfile.TemporaryDirectory() as temp:
            server = Path(temp) / "server"
            world = server / "worlds" / "world"
            pack_path = server / "behavior_packs" / "pack"
            world.mkdir(parents=True)
            pack_path.mkdir(parents=True)
            pack_id = "11111111-1111-1111-1111-111111111111"
            config = world / "world_behavior_packs.json"
            config.write_text(json.dumps([{"pack_id": pack_id, "version": [1, 0, 0]}]), encoding="utf-8")
            pack = {"name": "Pack", "pack_id": pack_id, "kind": "bp", "path": pack_path}
            group = {"name": "Pack", "items": {"bp": pack}, "packs": [pack], "order": 0}

            def write_updates(updates, dry_run):
                self.assertEqual(updates, {config: []})
                config.write_text("[]\n", encoding="utf-8")
                return [(config, None)]

            with mock.patch("builtins.print"), \
                 mock.patch.object(installer_main, "get_installed_addons", return_value=[pack]), \
                 mock.patch.object(installer_main.sys.stdin, "isatty", return_value=False), \
                 mock.patch.object(installer_main, "sort_addons_for_uninstall", return_value=[pack]), \
                 mock.patch.object(installer_main, "group_uninstall_candidates", return_value=[group]), \
                 mock.patch("bdsAddonInstaller.ui.pickers.choose_addons_text", return_value=[group]), \
                 mock.patch.object(installer_main, "visible_folders", return_value=[world]), \
                 mock.patch.object(installer_main, "world_pack_removal_updates", return_value={config: []}), \
                 mock.patch.object(installer_main, "write_world_pack_updates", side_effect=write_updates), \
                 mock.patch.object(installer_main, "ask", return_value="DELETE"), \
                 mock.patch.object(installer_main.shutil, "rmtree", side_effect=OSError("locked")):
                with self.assertRaises(OSError):
                    installer_main.uninstall_addon_flow(server, world, force_delete=True)

            self.assertTrue(pack_path.exists())
            self.assertEqual(json.loads(config.read_text(encoding="utf-8")), [])


if __name__ == "__main__":
    unittest.main()
