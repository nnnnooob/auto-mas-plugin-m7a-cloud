"""Unit tests for m7a_cloud_adapter.profile_store and runner helpers."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

PKG_DIR = Path(__file__).resolve().parents[1] / "src" / "m7a_cloud_adapter"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


profile_store = _load_module("profile_store", PKG_DIR / "profile_store.py")
runner = _load_module("runner", PKG_DIR / "runner.py")

ProfileOverlayError = profile_store.ProfileOverlayError
STASH_META_NAME = profile_store.STASH_META_NAME
activate_account_profile = profile_store.activate_account_profile
describe_profile_status = profile_store.describe_profile_status
detect_m7a_layout = profile_store.detect_m7a_layout
import_current_to_profile = profile_store.import_current_to_profile
patch_cloud_config = profile_store.patch_cloud_config
profile_paths = profile_store.profile_paths
recover_stale_stash = profile_store.recover_stale_stash
reset_browser_profile = profile_store.reset_browser_profile
RunTarget = runner.RunTarget

SAMPLE_YAML = """# March7th config
cloud_game_enable: false # 是否启动云游戏
browser_headless_enable: false # 无窗口
browser_persistent_enable: false # 保存浏览器数据
instance_name: 原始副本
"""


class TestProfileStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.m7a_dir = self.root / "March7th"
        self.userdata = self.m7a_dir / "userdata"
        self.userdata.mkdir(parents=True)
        (self.userdata / "config.yaml").write_text(SAMPLE_YAML, encoding="utf-8")
        (self.userdata / "browser").mkdir()
        (self.userdata / "browser" / "cookies.txt").write_text("ORIG_COOKIE", encoding="utf-8")
        self.profiles_base = self.root / "profiles"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_detect_layout_userdata_and_legacy(self) -> None:
        layout = detect_m7a_layout(self.m7a_dir)
        self.assertEqual(layout.mode, "userdata")
        self.assertEqual(layout.config_file, self.userdata / "config.yaml")
        self.assertEqual(layout.browser_dir, self.userdata / "browser")

        legacy_dir = self.root / "LegacyM7A"
        legacy_dir.mkdir()
        (legacy_dir / "config.yaml").write_text("cloud_game_enable: false\n", encoding="utf-8")
        legacy = detect_m7a_layout(legacy_dir)
        self.assertEqual(legacy.mode, "legacy")
        self.assertEqual(legacy.config_file, legacy_dir / "config.yaml")
        self.assertEqual(legacy.browser_dir, legacy_dir / "3rdparty" / "WebBrowser" / "UserProfile")

    def test_patch_cloud_config_preserves_comments(self) -> None:
        patched = patch_cloud_config(SAMPLE_YAML, force_cloud=True, headless="true")
        self.assertIn("cloud_game_enable: true # 是否启动云游戏", patched)
        self.assertIn("browser_persistent_enable: true # 保存浏览器数据", patched)
        self.assertIn("browser_headless_enable: true # 无窗口", patched)
        self.assertIn("instance_name: 原始副本", patched)

    def test_multi_account_isolation_and_save_back(self) -> None:
        acc_a = profile_paths("script1", "acc_a", base_dir=self.profiles_base)
        acc_b = profile_paths("script1", "acc_b", base_dir=self.profiles_base)

        # Configure Account A interactively (save_back=True)
        with activate_account_profile(self.m7a_dir, acc_a, save_back=True) as layout:
            txt = layout.config_file.read_text(encoding="utf-8")
            self.assertIn("cloud_game_enable: true", txt)
            layout.config_file.write_text(txt.replace("原始副本", "大号副本"), encoding="utf-8")
            (layout.browser_dir / "cookies.txt").write_text("COOKIE_A", encoding="utf-8")

        # Original March7th state must be completely restored
        self.assertIn("instance_name: 原始副本", (self.userdata / "config.yaml").read_text(encoding="utf-8"))
        self.assertEqual((self.userdata / "browser" / "cookies.txt").read_text(encoding="utf-8"), "ORIG_COOKIE")

        # Configure Account B interactively (save_back=True)
        with activate_account_profile(self.m7a_dir, acc_b, save_back=True) as layout:
            txt = layout.config_file.read_text(encoding="utf-8")
            layout.config_file.write_text(txt.replace("原始副本", "小号副本"), encoding="utf-8")
            (layout.browser_dir / "cookies.txt").write_text("COOKIE_B", encoding="utf-8")

        # Verify A and B profiles are completely isolated
        self.assertIn("大号副本", acc_a.config_file.read_text(encoding="utf-8"))
        self.assertEqual((acc_a.browser_dir / "cookies.txt").read_text(encoding="utf-8"), "COOKIE_A")
        self.assertIn("小号副本", acc_b.config_file.read_text(encoding="utf-8"))
        self.assertEqual((acc_b.browser_dir / "cookies.txt").read_text(encoding="utf-8"), "COOKIE_B")
        self.assertEqual(describe_profile_status(acc_a), "已配置（含云游戏登录态）")

    def test_scheduled_run_persists_cookies_and_restores_on_exception(self) -> None:
        acc_a = profile_paths("script1", "acc_a", base_dir=self.profiles_base)
        with activate_account_profile(self.m7a_dir, acc_a, save_back=True) as layout:
            layout.config_file.write_text(
                layout.config_file.read_text(encoding="utf-8").replace("原始副本", "定时号"),
                encoding="utf-8",
            )

        with self.assertRaises(RuntimeError):
            with activate_account_profile(self.m7a_dir, acc_a, save_back=False) as layout:
                self.assertIn("定时号", layout.config_file.read_text(encoding="utf-8"))
                # Simulate runtime temp edit to config.yaml (should NOT overwrite saved profile)
                layout.config_file.write_text("temp_runtime_mutation: true\n", encoding="utf-8")
                # Simulate Chromium refreshing cookie (MUST persist to acc_a.browser_dir)
                (layout.browser_dir / "cookies.txt").write_text("REFRESHED_COOKIE_A", encoding="utf-8")
                raise RuntimeError("simulated run failure")

        # Original March7th restored
        self.assertIn("原始副本", (self.userdata / "config.yaml").read_text(encoding="utf-8"))
        self.assertEqual((self.userdata / "browser" / "cookies.txt").read_text(encoding="utf-8"), "ORIG_COOKIE")
        # Account A saved config preserved, refreshed cookie persisted
        self.assertIn("定时号", acc_a.config_file.read_text(encoding="utf-8"))
        self.assertEqual((acc_a.browser_dir / "cookies.txt").read_text(encoding="utf-8"), "REFRESHED_COOKIE_A")

    def test_stale_stash_recovery(self) -> None:
        layout = detect_m7a_layout(self.m7a_dir)
        layout.stash_dir.mkdir(parents=True)
        (layout.stash_dir / "config.yaml").write_text("restored: true\n", encoding="utf-8")
        (layout.stash_dir / "browser").mkdir()
        (layout.stash_dir / "browser" / "cookies.txt").write_text("RECOVERED_ORIG", encoding="utf-8")
        (layout.stash_dir / STASH_META_NAME).write_text(
            json.dumps({"had_config": True, "had_browser": True, "mount_kind": "junction"}),
            encoding="utf-8",
        )
        # Remove live files as if crashed mid-swap
        layout.config_file.unlink()
        (layout.browser_dir / "cookies.txt").unlink()
        layout.browser_dir.rmdir()

        recovered = recover_stale_stash(layout)
        self.assertTrue(recovered)
        self.assertEqual(layout.config_file.read_text(encoding="utf-8"), "restored: true\n")
        self.assertEqual((layout.browser_dir / "cookies.txt").read_text(encoding="utf-8"), "RECOVERED_ORIG")
        self.assertFalse(layout.stash_dir.exists())

    def test_recover_empty_stash_preserves_original_config_and_browser(self) -> None:
        layout = detect_m7a_layout(self.m7a_dir)
        # Simulate crash immediately after creating empty stash_dir, before moving anything
        layout.stash_dir.mkdir(parents=True)

        recovered = recover_stale_stash(layout)
        self.assertTrue(recovered)
        self.assertFalse(layout.stash_dir.exists())
        self.assertIn("instance_name: 原始副本", layout.config_file.read_text(encoding="utf-8"))
        self.assertEqual((layout.browser_dir / "cookies.txt").read_text(encoding="utf-8"), "ORIG_COOKIE")

    def test_recover_occupied_browser_target_preserves_backup_and_target(self) -> None:
        layout = detect_m7a_layout(self.m7a_dir)
        layout.stash_dir.mkdir(parents=True)
        (layout.stash_dir / "browser").mkdir()
        (layout.stash_dir / "browser" / "cookies.txt").write_text("STASHED_ORIG", encoding="utf-8")
        (layout.stash_dir / "config.yaml").write_text("restored: true\n", encoding="utf-8")
        (layout.stash_dir / STASH_META_NAME).write_text(
            json.dumps(
                {
                    "version": 2,
                    "phase": "active",
                    "had_config": True,
                    "config_moved": True,
                    "config_written": True,
                    "had_browser": True,
                    "browser_kind": "dir",
                    "browser_moved": True,
                    "original_browser_target": "",
                    "mount_kind": "junction",
                    "browser_mounted": True,
                    "account_browser": str(self.profiles_base / "acc_a" / "browser"),
                }
            ),
            encoding="utf-8",
        )
        # Target browser_dir is already occupied by a normal directory (not a junction)
        (layout.browser_dir / "cookies.txt").write_text("OCCUPIED_DIR_DATA", encoding="utf-8")

        with self.assertRaises(ProfileOverlayError):
            recover_stale_stash(layout)

        # Both the occupied live directory and the stashed original backup MUST be preserved
        self.assertEqual((layout.browser_dir / "cookies.txt").read_text(encoding="utf-8"), "OCCUPIED_DIR_DATA")
        self.assertTrue((layout.stash_dir / "browser" / "cookies.txt").is_file())
        self.assertEqual(
            (layout.stash_dir / "browser" / "cookies.txt").read_text(encoding="utf-8"),
            "STASHED_ORIG",
        )

    def test_recover_nonempty_stash_without_meta_stops_without_deleting(self) -> None:
        layout = detect_m7a_layout(self.m7a_dir)
        layout.stash_dir.mkdir(parents=True)
        (layout.stash_dir / "browser").mkdir()
        (layout.stash_dir / "browser" / "cookies.txt").write_text("UNKNOWN_BACKUP", encoding="utf-8")

        with self.assertRaises(ProfileOverlayError):
            recover_stale_stash(layout)

        self.assertIn("instance_name: 原始副本", layout.config_file.read_text(encoding="utf-8"))
        self.assertEqual((layout.browser_dir / "cookies.txt").read_text(encoding="utf-8"), "ORIG_COOKIE")
        self.assertEqual(
            (layout.stash_dir / "browser" / "cookies.txt").read_text(encoding="utf-8"),
            "UNKNOWN_BACKUP",
        )

    def test_original_browser_junction_is_preserved_and_restored(self) -> None:
        # Replace default browser dir with an external junction/symlink
        external_browser = self.root / "external_browser"
        external_browser.mkdir()
        (external_browser / "cookies.txt").write_text("EXTERNAL_ORIG", encoding="utf-8")
        (self.userdata / "browser" / "cookies.txt").unlink()
        (self.userdata / "browser").rmdir()

        if sys.platform == "win32":
            import _winapi

            _winapi.CreateJunction(str(external_browser), str(self.userdata / "browser"))
        else:
            import os

            os.symlink(str(external_browser), str(self.userdata / "browser"), target_is_directory=True)

        acc_a = profile_paths("script1", "acc_junc", base_dir=self.profiles_base)
        with activate_account_profile(self.m7a_dir, acc_a, save_back=True) as layout:
            (layout.browser_dir / "cookies.txt").write_text("ACC_COOKIE", encoding="utf-8")

        # Original junction/symlink must be restored pointing back to external_browser
        self.assertTrue(profile_store._is_reparse_or_link(self.userdata / "browser"))
        self.assertEqual(
            Path(profile_store._read_link_target(self.userdata / "browser")).resolve(),
            external_browser.resolve(),
        )
        self.assertEqual((self.userdata / "browser" / "cookies.txt").read_text(encoding="utf-8"), "EXTERNAL_ORIG")
        self.assertEqual((acc_a.browser_dir / "cookies.txt").read_text(encoding="utf-8"), "ACC_COOKIE")

    def test_crash_after_removing_original_link_before_logging_moved(self) -> None:
        """Crash window: original browser link removed, but meta.json still has browser_moved=False."""
        external_browser = self.root / "external_orig_link"
        external_browser.mkdir()
        (external_browser / "cookies.txt").write_text("EXT_LINK_DATA", encoding="utf-8")
        (self.userdata / "browser" / "cookies.txt").unlink()
        (self.userdata / "browser").rmdir()

        layout = detect_m7a_layout(self.m7a_dir)
        layout.stash_dir.mkdir(parents=True)
        (layout.stash_dir / "config.yaml").write_text("orig_cfg: true\n", encoding="utf-8")
        layout.config_file.unlink()
        link_kind = "junction" if sys.platform == "win32" else "symlink"
        # Intent was logged BEFORE removing the original link; process crashed before browser_moved=True
        (layout.stash_dir / STASH_META_NAME).write_text(
            json.dumps(
                {
                    "version": 2,
                    "phase": "prepared",
                    "had_config": True,
                    "config_moved": True,
                    "config_move_intent": False,
                    "config_written": False,
                    "config_write_intent": False,
                    "had_browser": True,
                    "browser_kind": link_kind,
                    "browser_moved": False,
                    "browser_move_intent": True,
                    "original_browser_target": str(external_browser),
                    "mount_kind": None,
                    "browser_mounted": False,
                    "browser_mount_intent": False,
                    "account_browser": str(self.profiles_base / "acc_a" / "browser"),
                }
            ),
            encoding="utf-8",
        )

        recovered = recover_stale_stash(layout)
        self.assertTrue(recovered)
        self.assertFalse(layout.stash_dir.exists())
        self.assertEqual(layout.config_file.read_text(encoding="utf-8"), "orig_cfg: true\n")
        self.assertTrue(profile_store._is_reparse_or_link(layout.browser_dir))
        self.assertEqual(
            Path(profile_store._read_link_target(layout.browser_dir)).resolve(),
            external_browser.resolve(),
        )
        self.assertEqual((layout.browser_dir / "cookies.txt").read_text(encoding="utf-8"), "EXT_LINK_DATA")

    def test_crash_after_mounting_account_link_before_logging_mounted(self) -> None:
        """Crash window: had_browser=False, account link created, crashed before browser_mounted=True."""
        (self.userdata / "browser" / "cookies.txt").unlink()
        (self.userdata / "browser").rmdir()

        acc_a = profile_paths("script1", "acc_leak_check", base_dir=self.profiles_base)
        acc_a.browser_dir.mkdir(parents=True)
        (acc_a.browser_dir / "cookies.txt").write_text("ACC_A_SECRET", encoding="utf-8")

        layout = detect_m7a_layout(self.m7a_dir)
        layout.stash_dir.mkdir(parents=True)
        (layout.stash_dir / "config.yaml").write_text("orig_cfg: true\n", encoding="utf-8")
        layout.config_file.unlink()
        # Mount intent logged BEFORE link creation; link succeeds; crash before browser_mounted=True
        (layout.stash_dir / STASH_META_NAME).write_text(
            json.dumps(
                {
                    "version": 2,
                    "phase": "stashed",
                    "had_config": True,
                    "config_moved": True,
                    "config_move_intent": False,
                    "config_written": False,
                    "config_write_intent": False,
                    "had_browser": False,
                    "browser_kind": "none",
                    "browser_moved": False,
                    "browser_move_intent": False,
                    "original_browser_target": "",
                    "mount_kind": None,
                    "browser_mounted": False,
                    "browser_mount_intent": True,
                    "account_browser": str(acc_a.browser_dir),
                }
            ),
            encoding="utf-8",
        )
        linked = profile_store._try_link_browser_dir(layout.browser_dir, acc_a.browser_dir)
        self.assertIsNotNone(linked)

        recovered = recover_stale_stash(layout)
        self.assertTrue(recovered)
        self.assertFalse(layout.stash_dir.exists())
        # Account A's link MUST be unmounted so live browser_dir does not leak Account A's session
        self.assertFalse(layout.browser_dir.exists())
        self.assertFalse(profile_store._is_reparse_or_link(layout.browser_dir))
        # Account A's own stored cookies remain untouched
        self.assertEqual((acc_a.browser_dir / "cookies.txt").read_text(encoding="utf-8"), "ACC_A_SECRET")
        self.assertEqual(layout.config_file.read_text(encoding="utf-8"), "orig_cfg: true\n")

    def test_recover_retry_succeeds_after_browser_conflict_resolved(self) -> None:
        """Recovery must persist completed steps so retrying after resolving a conflict succeeds."""
        layout = detect_m7a_layout(self.m7a_dir)
        layout.stash_dir.mkdir(parents=True)
        (layout.stash_dir / "browser").mkdir()
        (layout.stash_dir / "browser" / "cookies.txt").write_text("STASHED_ORIG", encoding="utf-8")
        (layout.stash_dir / "config.yaml").write_text("restored_cfg: true\n", encoding="utf-8")
        (layout.stash_dir / STASH_META_NAME).write_text(
            json.dumps(
                {
                    "version": 2,
                    "phase": "active",
                    "had_config": True,
                    "config_moved": True,
                    "config_move_intent": False,
                    "config_written": True,
                    "config_write_intent": False,
                    "had_browser": True,
                    "browser_kind": "dir",
                    "browser_moved": True,
                    "browser_move_intent": False,
                    "original_browser_target": "",
                    "mount_kind": "junction",
                    "browser_mounted": True,
                    "browser_mount_intent": False,
                    "account_browser": str(self.profiles_base / "acc_a" / "browser"),
                }
            ),
            encoding="utf-8",
        )
        # First attempt hits an occupying normal directory at layout.browser_dir
        (layout.browser_dir / "cookies.txt").write_text("OCCUPYING_DIR", encoding="utf-8")

        with self.assertRaises(ProfileOverlayError):
            recover_stale_stash(layout)

        # Config was restored and persisted; browser backup & occupying dir are both intact
        self.assertEqual(layout.config_file.read_text(encoding="utf-8"), "restored_cfg: true\n")
        self.assertTrue((layout.stash_dir / "browser" / "cookies.txt").is_file())
        self.assertEqual((layout.browser_dir / "cookies.txt").read_text(encoding="utf-8"), "OCCUPYING_DIR")

        # User resolves the conflict by removing the occupying directory, then retries recovery
        (layout.browser_dir / "cookies.txt").unlink()
        layout.browser_dir.rmdir()

        recovered = recover_stale_stash(layout)
        self.assertTrue(recovered)
        self.assertFalse(layout.stash_dir.exists())
        self.assertEqual((layout.browser_dir / "cookies.txt").read_text(encoding="utf-8"), "STASHED_ORIG")
        self.assertEqual(layout.config_file.read_text(encoding="utf-8"), "restored_cfg: true\n")

    def test_scheduled_run_save_back_persists_timestamps_and_preserves_overrides(self) -> None:
        """Scheduled runs must persist March7th weekly/monthly timestamps without polluting temp overrides."""
        acc = profile_paths("script1", "acc_weekly", base_dir=self.profiles_base)
        acc.root.mkdir(parents=True, exist_ok=True)
        acc.browser_dir.mkdir(parents=True, exist_ok=True)
        acc.config_file.write_text(
            (
                "cloud_game_enable: false # 云游戏\n"
                "browser_persistent_enable: false # 持久化\n"
                "browser_headless_enable: false # 无窗口\n"
                "echo_of_war_timestamp: 0 # 历战余响\n"
                "asset_ember_special_pass_timestamp: 0 # 星轨专票\n"
            ),
            encoding="utf-8",
        )

        with activate_account_profile(
            self.m7a_dir,
            acc,
            force_cloud=True,
            headless="true",
            save_back=True,
            preserve_overrides=True,
        ) as layout:
            live = layout.config_file.read_text(encoding="utf-8")
            self.assertIn("cloud_game_enable: true", live)
            self.assertIn("browser_persistent_enable: true", live)
            self.assertIn("browser_headless_enable: true", live)
            # Simulate March7th updating weekly & monthly task timestamps during run
            updated = live.replace("echo_of_war_timestamp: 0", "echo_of_war_timestamp: 1798600000").replace(
                "asset_ember_special_pass_timestamp: 0",
                "asset_ember_special_pass_timestamp: 1798600001",
            )
            layout.config_file.write_text(updated, encoding="utf-8")

        # Original March7th config restored
        self.assertIn("instance_name: 原始副本", (self.userdata / "config.yaml").read_text(encoding="utf-8"))
        # Account snapshot keeps updated timestamps AND original pre-override switches
        saved = acc.config_file.read_text(encoding="utf-8")
        self.assertIn("echo_of_war_timestamp: 1798600000", saved)
        self.assertIn("asset_ember_special_pass_timestamp: 1798600001", saved)
        self.assertIn("browser_headless_enable: false", saved)
        self.assertIn("cloud_game_enable: false", saved)
        self.assertIn("browser_persistent_enable: false", saved)

    def test_save_back_ignores_corrupt_or_empty_live_config(self) -> None:
        """Corrupt or empty live config.yaml on crash must not overwrite a valid account snapshot."""
        acc = profile_paths("script1", "acc_corrupt", base_dir=self.profiles_base)
        acc.root.mkdir(parents=True, exist_ok=True)
        acc.browser_dir.mkdir(parents=True, exist_ok=True)
        acc.config_file.write_text("echo_of_war_timestamp: 12345\n", encoding="utf-8")

        with activate_account_profile(
            self.m7a_dir,
            acc,
            force_cloud=True,
            save_back=True,
            preserve_overrides=True,
        ) as layout:
            layout.config_file.write_text("", encoding="utf-8")

        self.assertEqual(acc.config_file.read_text(encoding="utf-8"), "echo_of_war_timestamp: 12345\n")

        with activate_account_profile(
            self.m7a_dir,
            acc,
            force_cloud=True,
            save_back=True,
            preserve_overrides=True,
        ) as layout:
            layout.config_file.write_text(":::invalid_yaml: [unclosed\n", encoding="utf-8")

        self.assertEqual(acc.config_file.read_text(encoding="utf-8"), "echo_of_war_timestamp: 12345\n")

    def test_import_and_reset_browser(self) -> None:
        acc = profile_paths("script1", "acc_imp", base_dir=self.profiles_base)
        import_current_to_profile(self.m7a_dir, acc, force_cloud=True, include_browser=True)
        self.assertTrue(acc.config_file.is_file())
        self.assertIn("cloud_game_enable: true", acc.config_file.read_text(encoding="utf-8"))
        self.assertEqual((acc.browser_dir / "cookies.txt").read_text(encoding="utf-8"), "ORIG_COOKIE")

        reset_browser_profile(acc)
        self.assertTrue(acc.browser_dir.is_dir())
        self.assertEqual(list(acc.browser_dir.iterdir()), [])
        self.assertTrue(acc.config_file.is_file())

    def test_run_target_cli_args(self) -> None:
        self.assertEqual(
            RunTarget(kind="Task", task="routine").cli_args(),
            ["routine", "--after-finish", "None", "--non-interactive", "--json"],
        )
        self.assertEqual(
            RunTarget(kind="Workflow", workflow="周常流程").cli_args(),
            ["--workflow-name", "周常流程", "--after-finish", "None", "--non-interactive", "--json"],
        )

    def test_read_browser_type_and_find_integrated_chrome(self) -> None:
        cfg = self.userdata / "config.yaml"
        cfg.write_text("browser_type: edge # comment\n", encoding="utf-8")
        self.assertEqual(runner.read_browser_type(cfg), "edge")
        cfg.write_text("browser_type: integrated\n", encoding="utf-8")
        self.assertEqual(runner.read_browser_type(cfg), "integrated")

        fake_chrome = self.m7a_dir / "3rdparty" / "WebBrowser" / "chrome" / "win64" / "140.0.7339.207" / "chrome.exe"
        fake_chrome.parent.mkdir(parents=True)
        fake_chrome.write_bytes(b"MZ")
        self.assertEqual(runner.find_cloud_browser_exe(self.m7a_dir, "integrated"), fake_chrome)


if __name__ == "__main__":
    unittest.main()
