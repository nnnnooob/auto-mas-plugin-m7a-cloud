"""Transactional per-account config.yaml and Cloud HSR browser profile overlay for March7thAssistant."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import threading
import time
from typing import Literal

import yaml

_LOCKS_GUARD = threading.Lock()
_INSTALL_LOCKS: dict[str, threading.Lock] = {}

STASH_DIR_NAME = ".m7a_cloud_stash"
STASH_META_NAME = "meta.json"
LOCK_FILE_NAME = ".m7a_cloud_overlay.lock"


class ProfileOverlayError(RuntimeError):
    """Raised when overlaying or restoring March7th config/browser state fails."""


@dataclass(frozen=True)
class M7ALayout:
    """Resolved file paths for a March7thAssistant installation."""

    root: Path
    mode: Literal["userdata", "legacy"]
    config_file: Path
    browser_dir: Path
    stash_dir: Path


@dataclass(frozen=True)
class AccountProfilePaths:
    """Per-account storage paths managed by the plugin."""

    root: Path
    config_file: Path
    browser_dir: Path


def detect_m7a_layout(m7a_root: Path) -> M7ALayout:
    """Detect whether March7th uses the modern ``userdata/`` layout or legacy root layout."""
    root = Path(m7a_root).resolve()
    userdata = root / "userdata"
    if userdata.is_dir() or (userdata / "config.yaml").exists():
        return M7ALayout(
            root=root,
            mode="userdata",
            config_file=userdata / "config.yaml",
            browser_dir=userdata / "browser",
            stash_dir=userdata / STASH_DIR_NAME,
        )
    return M7ALayout(
        root=root,
        mode="legacy",
        config_file=root / "config.yaml",
        browser_dir=root / "3rdparty" / "WebBrowser" / "UserProfile",
        stash_dir=root / STASH_DIR_NAME,
    )


def default_profiles_base() -> Path:
    """Root directory under AUTO-MAS data_path for storing per-account profiles."""
    try:
        from auto_mas_core import Config as HostConfig

        data_path = getattr(HostConfig, "data_path", None)
        if data_path:
            return Path(data_path) / "m7a_cloud_profiles"
    except Exception:
        pass
    return Path.cwd() / "data" / "m7a_cloud_profiles"


def _safe_segment(value: str) -> str:
    raw = str(value or "").strip()
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("._")
    if cleaned:
        return cleaned
    if raw:
        return "id_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    return "default"


def profile_paths(
    script_uid: str,
    user_uid: str,
    *,
    base_dir: Path | None = None,
) -> AccountProfilePaths:
    """Return paths for an account's isolated ``config.yaml`` and ``browser/`` directory."""
    root = (base_dir or default_profiles_base()) / _safe_segment(script_uid) / _safe_segment(user_uid)
    return AccountProfilePaths(
        root=root,
        config_file=root / "config.yaml",
        browser_dir=root / "browser",
    )


def _set_yaml_scalar(yaml_text: str, key: str, value: str) -> str:
    """Update a top-level YAML key in place while preserving comments, or append if absent."""
    pattern = re.compile(
        rf"^([ \t]*#?[ \t]*{re.escape(key)}[ \t]*:)[ \t]*([^#\r\n]*)(#.*)?$",
        re.MULTILINE,
    )
    active_pattern = re.compile(
        rf"^({re.escape(key)}[ \t]*:)[ \t]*([^#\r\n]*)(#.*)?$",
        re.MULTILINE,
    )

    def _replace(match: re.Match[str]) -> str:
        comment = match.group(3) or ""
        suffix = f" {comment.strip()}" if comment.strip() else ""
        return f"{key}: {value}{suffix}"

    if active_pattern.search(yaml_text):
        return active_pattern.sub(_replace, yaml_text, count=1)
    if pattern.search(yaml_text):
        return pattern.sub(_replace, yaml_text, count=1)
    sep = "" if not yaml_text or yaml_text.endswith("\n") else "\n"
    return f"{yaml_text}{sep}{key}: {value}\n"


def _read_yaml_scalar_raw(yaml_text: str, key: str) -> str | None:
    """Read the raw value of an active top-level YAML key (excluding trailing comment)."""
    active_pattern = re.compile(
        rf"^{re.escape(key)}[ \t]*:[ \t]*([^#\r\n]*)(?:#.*)?$",
        re.MULTILINE,
    )
    match = active_pattern.search(yaml_text)
    if not match:
        return None
    val = match.group(1).strip()
    return val if val else None


def _is_valid_yaml_mapping(yaml_text: str) -> bool:
    if not yaml_text or not yaml_text.strip():
        return False
    try:
        parsed = yaml.safe_load(yaml_text)
    except yaml.YAMLError:
        return False
    return isinstance(parsed, dict) and len(parsed) > 0


def _prepare_save_back_yaml(
    live_text: str,
    original_profile_text: str,
    *,
    preserve_keys: tuple[str, ...] = (),
) -> str | None:
    """Validate live config.yaml and restore any temporary per-run overrides before saving back."""
    if not _is_valid_yaml_mapping(live_text):
        return None
    out = live_text
    for key in preserve_keys:
        orig_val = _read_yaml_scalar_raw(original_profile_text, key)
        if orig_val is not None:
            out = _set_yaml_scalar(out, key, orig_val)
    return out


def patch_cloud_config(
    yaml_text: str,
    *,
    force_cloud: bool = True,
    headless: Literal["inherit", "true", "false"] = "inherit",
) -> str:
    """Ensure Cloud HSR + persistent browser profile flags in March7th's config.yaml."""
    out = yaml_text
    if force_cloud:
        out = _set_yaml_scalar(out, "cloud_game_enable", "true")
        out = _set_yaml_scalar(out, "browser_persistent_enable", "true")
    if headless in ("true", "false"):
        out = _set_yaml_scalar(out, "browser_headless_enable", headless)
    return out


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _is_reparse_or_link(path: Path) -> bool:
    if path.is_symlink():
        return True
    if sys.platform == "win32":
        try:
            st = os.lstat(path)
            return bool(getattr(st, "st_reparse_tag", 0))
        except OSError:
            return False
    return False


def _detect_browser_kind(path: Path) -> Literal["none", "dir", "junction", "symlink"]:
    if path.is_symlink():
        return "symlink"
    if _is_reparse_or_link(path):
        return "junction"
    if path.exists():
        return "dir"
    return "none"


def _read_link_target(path: Path) -> str:
    raw = os.readlink(path)
    if sys.platform == "win32" and raw.startswith("\\\\?\\"):
        if raw.startswith("\\\\?\\UNC\\"):
            return "\\\\" + raw[8:]
        return raw[4:]
    return raw


def _same_resolved_path(path_a: str | Path, path_b: str | Path) -> bool:
    if not path_a or not path_b:
        return False
    try:
        return os.path.normcase(str(Path(path_a).resolve())) == os.path.normcase(
            str(Path(path_b).resolve())
        )
    except OSError:
        return os.path.normcase(str(path_a)) == os.path.normcase(str(path_b))


def _restore_browser_link(
    live_browser: Path,
    target: str,
    kind: Literal["junction", "symlink"],
) -> None:
    live_browser.parent.mkdir(parents=True, exist_ok=True)
    if kind == "junction" and sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(target, str(live_browser))
        return
    os.symlink(target, str(live_browser), target_is_directory=True)


def _write_stash_meta(stash: Path, meta: dict[str, object]) -> None:
    _atomic_write_text(stash / STASH_META_NAME, json.dumps(meta, ensure_ascii=False))


def _remove_link_only(link_path: Path) -> None:
    """Remove a junction or symlink without touching any files inside its target."""
    if not link_path.exists() and not _is_reparse_or_link(link_path):
        return
    if not _is_reparse_or_link(link_path):
        raise ProfileOverlayError(f"拒绝删除非链接目录：{link_path}")
    if sys.platform == "win32":
        # On Windows, os.rmdir removes a directory junction reparse point safely.
        try:
            os.rmdir(link_path)
            return
        except OSError:
            os.unlink(link_path)
            return
    os.unlink(link_path)


def _try_link_browser_dir(
    live_browser: Path,
    account_browser: Path,
) -> Literal["junction", "symlink"] | None:
    """Try to mount account_browser at live_browser via NTFS junction or symlink."""
    account_browser.mkdir(parents=True, exist_ok=True)
    live_browser.parent.mkdir(parents=True, exist_ok=True)

    if sys.platform == "win32":
        try:
            import _winapi

            _winapi.CreateJunction(str(account_browser), str(live_browser))
            return "junction"
        except OSError:
            return None
    try:
        os.symlink(str(account_browser), str(live_browser), target_is_directory=True)
        return "symlink"
    except OSError:
        return None


def _mount_browser_dir(live_browser: Path, account_browser: Path) -> Literal["junction", "symlink", "move"]:
    """Mount account_browser at live_browser, preferring zero-copy NTFS junction on Windows."""
    linked = _try_link_browser_dir(live_browser, account_browser)
    if linked is not None:
        return linked

    # Fallback when junctions/symlinks are unavailable (e.g., FAT32/exFAT): copy/move.
    shutil.move(str(account_browser), str(live_browser))
    return "move"


def _unmount_browser_dir(
    live_browser: Path,
    account_browser: Path,
    mount_kind: Literal["junction", "symlink", "move"],
) -> None:
    if mount_kind in ("junction", "symlink"):
        if _is_reparse_or_link(live_browser):
            _remove_link_only(live_browser)
        return
    # Fallback move mode: move live_browser back into account_browser.
    if live_browser.exists():
        if account_browser.exists():
            shutil.rmtree(account_browser)
        shutil.move(str(live_browser), str(account_browser))


def _get_thread_lock(m7a_root: Path) -> threading.Lock:
    key = str(m7a_root.resolve()).casefold()
    with _LOCKS_GUARD:
        lock = _INSTALL_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _INSTALL_LOCKS[key] = lock
        return lock


@contextmanager
def _exclusive_install_lock(m7a_root: Path, timeout: float = 0.5) -> Iterator[None]:
    """Serialize access to a March7th installation across threads and processes."""
    tlock = _get_thread_lock(m7a_root)
    if not tlock.acquire(timeout=timeout):
        raise ProfileOverlayError("三月七安装目录正被其他账号或配置会话占用，请稍后重试")
    lock_file = m7a_root / LOCK_FILE_NAME
    fh = None
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fh = open(lock_file, "a+b")
                if sys.platform == "win32":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if fh is not None:
                    try:
                        fh.close()
                    except OSError:
                        pass
                    fh = None
                if time.monotonic() >= deadline:
                    raise ProfileOverlayError("三月七安装目录锁被占用，请确认没有其他任务或配置窗口未关闭") from exc
                time.sleep(0.1)
        yield
    finally:
        if fh is not None:
            try:
                if sys.platform == "win32":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                fh.close()
            except OSError:
                pass
        tlock.release()


def recover_stale_stash(layout: M7ALayout) -> bool:
    """Restore original March7th config/browser if a previous run crashed mid-overlay.

    Uses the write-ahead transactional journal in ``meta.json`` together with
    live path identity verification to undo every started or completed mutation.
    Each completed recovery step is persisted back to ``meta.json`` so recovery
    remains safely retryable after resolving a conflict. If state is ambiguous
    or a target conflicts with an unexpected real file/directory, this function
    preserves both the live path and the stash backup and raises
    ``ProfileOverlayError``.
    """
    stash = layout.stash_dir
    meta_path = stash / STASH_META_NAME
    if not stash.exists():
        return False

    if not meta_path.is_file():
        entries = list(stash.iterdir())
        if not entries:
            stash.rmdir()
            return True
        raise ProfileOverlayError(
            f"检测到无事务记录的非空备份目录，已停止自动恢复以保护原数据：{stash}"
        )

    try:
        loaded = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ProfileOverlayError(
            f"事务记录损坏，已停止自动恢复以保护原数据：{meta_path}"
        ) from exc

    if not isinstance(loaded, dict):
        raise ProfileOverlayError(f"事务记录格式无效，已停止自动恢复：{meta_path}")
    meta: dict[str, object] = dict(loaded)

    version = meta.get("version", 1)
    if version == 2:
        had_config = bool(meta.get("had_config", False))
        config_moved = bool(meta.get("config_moved", False))
        config_move_intent = bool(meta.get("config_move_intent", False))
        config_written = bool(meta.get("config_written", False))
        config_write_intent = bool(meta.get("config_write_intent", False))
        had_browser = bool(meta.get("had_browser", False))
        browser_kind = str(meta.get("browser_kind", "none"))
        browser_moved = bool(meta.get("browser_moved", False))
        browser_move_intent = bool(meta.get("browser_move_intent", False))
        original_browser_target = str(meta.get("original_browser_target", ""))
        mount_kind_raw = meta.get("mount_kind")
        mount_kind = str(mount_kind_raw) if mount_kind_raw else ""
        browser_mounted = bool(meta.get("browser_mounted", False))
        browser_mount_intent = bool(meta.get("browser_mount_intent", False))
        account_browser_str = str(meta.get("account_browser", ""))
    else:
        if "had_config" not in meta or "had_browser" not in meta:
            raise ProfileOverlayError(
                f"旧版事务记录缺少关键字段，已停止自动恢复以保护原数据：{meta_path}"
            )
        had_config = bool(meta["had_config"])
        config_moved = had_config and (stash / "config.yaml").is_file()
        config_move_intent = False
        mount_kind_raw = meta.get("mount_kind")
        mount_kind = str(mount_kind_raw) if mount_kind_raw else ""
        config_written = (not had_config) and bool(mount_kind)
        config_write_intent = False
        had_browser = bool(meta["had_browser"])
        browser_kind = "dir" if had_browser else "none"
        browser_moved = had_browser and (stash / "browser").exists()
        browser_move_intent = False
        original_browser_target = ""
        browser_mounted = bool(mount_kind)
        browser_mount_intent = False
        account_browser_str = str(meta.get("account_browser", ""))

    def _persist_progress() -> None:
        updated: dict[str, object] = {
            "version": 2,
            "phase": "recovering",
            "had_config": had_config,
            "config_moved": config_moved,
            "config_move_intent": config_move_intent,
            "config_written": config_written,
            "config_write_intent": config_write_intent,
            "had_browser": had_browser,
            "browser_kind": browser_kind,
            "browser_moved": browser_moved,
            "browser_move_intent": browser_move_intent,
            "original_browser_target": original_browser_target,
            "mount_kind": mount_kind or None,
            "browser_mounted": browser_mounted,
            "browser_mount_intent": browser_mount_intent,
            "account_browser": account_browser_str,
        }
        _write_stash_meta(stash, updated)

    errors: list[str] = []

    # 1. Unmount live browser mount if we mounted or intended to mount one
    if browser_mounted or browser_mount_intent:
        try:
            if _is_reparse_or_link(layout.browser_dir):
                live_target = _read_link_target(layout.browser_dir)
                if account_browser_str and _same_resolved_path(live_target, account_browser_str):
                    _remove_link_only(layout.browser_dir)
                    browser_mounted = False
                    browser_mount_intent = False
                    mount_kind = ""
                    _persist_progress()
                elif (
                    had_browser
                    and browser_kind in ("junction", "symlink")
                    and original_browser_target
                    and _same_resolved_path(live_target, original_browser_target)
                ):
                    # Original link is still in place (crash happened before replacement)
                    browser_mounted = False
                    browser_mount_intent = False
                    mount_kind = ""
                    _persist_progress()
                elif not account_browser_str and browser_mounted and mount_kind in ("junction", "symlink"):
                    # Legacy v1 meta without account_browser recorded
                    _remove_link_only(layout.browser_dir)
                    browser_mounted = False
                    browser_mount_intent = False
                    mount_kind = ""
                    _persist_progress()
                else:
                    errors.append(
                        f"浏览器挂载位置的联接目标未知（{live_target}），已停止恢复以保护数据"
                    )
            elif layout.browser_dir.exists():
                if mount_kind == "move":
                    if not account_browser_str:
                        errors.append("缺少账号浏览器目标路径，无法回收 move 挂载目录")
                    else:
                        target = Path(account_browser_str)
                        if target.exists():
                            errors.append(
                                f"账号浏览器目标目录已存在，拒绝覆盖：{target}"
                            )
                        else:
                            target.parent.mkdir(parents=True, exist_ok=True)
                            shutil.move(str(layout.browser_dir), str(target))
                            browser_mounted = False
                            browser_mount_intent = False
                            mount_kind = ""
                            _persist_progress()
                else:
                    errors.append(
                        f"浏览器挂载位置已被普通目录占用，拒绝移除以保护数据：{layout.browser_dir}"
                    )
            else:
                # Mount was never created or was already removed
                browser_mounted = False
                browser_mount_intent = False
                mount_kind = ""
                _persist_progress()
        except Exception as exc:  # noqa: BLE001
            errors.append(f"卸载浏览器目录联接失败：{exc}")

    # 2. Restore original browser dir or original junction/symlink
    if had_browser and (browser_moved or browser_move_intent):
        try:
            if browser_kind == "dir":
                stashed_browser = stash / "browser"
                if stashed_browser.exists():
                    if layout.browser_dir.exists() or _is_reparse_or_link(layout.browser_dir):
                        errors.append(
                            f"浏览器目标位置已被占用，已保留原备份于：{stashed_browser}"
                        )
                    else:
                        shutil.move(str(stashed_browser), str(layout.browser_dir))
                        browser_moved = False
                        browser_move_intent = False
                        _persist_progress()
                elif (
                    browser_move_intent
                    and not browser_moved
                    and layout.browser_dir.exists()
                    and not _is_reparse_or_link(layout.browser_dir)
                ):
                    # Crash occurred before moving original browser dir
                    browser_move_intent = False
                    _persist_progress()
                else:
                    errors.append(f"原浏览器备份缺失：{stashed_browser}")
            elif browser_kind in ("junction", "symlink"):
                if not original_browser_target:
                    errors.append("原浏览器目录联接目标缺失，无法还原原联接")
                elif _is_reparse_or_link(layout.browser_dir) and _same_resolved_path(
                    _read_link_target(layout.browser_dir), original_browser_target
                ):
                    # Original link is already in place
                    browser_moved = False
                    browser_move_intent = False
                    _persist_progress()
                elif layout.browser_dir.exists() or _is_reparse_or_link(layout.browser_dir):
                    errors.append(
                        f"浏览器目标位置已被占用，无法还原原目录联接：{layout.browser_dir}"
                    )
                else:
                    _restore_browser_link(
                        layout.browser_dir,
                        original_browser_target,
                        "junction" if browser_kind == "junction" else "symlink",
                    )
                    browser_moved = False
                    browser_move_intent = False
                    _persist_progress()
        except Exception as exc:  # noqa: BLE001
            errors.append(f"还原原浏览器目录失败：{exc}")

    # 3. Restore original config.yaml (never delete user's untouched config)
    stashed_config = stash / "config.yaml"
    try:
        if had_config and (config_moved or config_move_intent):
            if stashed_config.is_file():
                if not (config_written or config_write_intent) and layout.config_file.exists():
                    errors.append(
                        f"目标配置位置已存在未预期文件，已保留原备份于：{stashed_config}"
                    )
                else:
                    layout.config_file.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(stashed_config), str(layout.config_file))
                    config_moved = False
                    config_move_intent = False
                    config_written = False
                    config_write_intent = False
                    _persist_progress()
            elif config_move_intent and not config_moved and layout.config_file.is_file():
                # Crash occurred before moving original config.yaml
                config_move_intent = False
                _persist_progress()
            else:
                errors.append(f"原配置备份缺失：{stashed_config}")
        elif not had_config and (config_written or config_write_intent):
            layout.config_file.unlink(missing_ok=True)
            config_written = False
            config_write_intent = False
            _persist_progress()
    except Exception as exc:  # noqa: BLE001
        errors.append(f"还原原 config.yaml 失败：{exc}")

    if errors:
        raise ProfileOverlayError("；".join(errors))

    still_pending = (
        browser_mounted
        or browser_mount_intent
        or browser_moved
        or browser_move_intent
        or config_moved
        or config_move_intent
        or config_written
        or config_write_intent
    )
    if still_pending or (stash / "config.yaml").exists() or (stash / "browser").exists():
        raise ProfileOverlayError(f"备份目录仍有未完成恢复的状态或文件，已保留：{stash}")

    shutil.rmtree(stash, ignore_errors=True)
    return True


def seed_account_profile(
    m7a_root: Path,
    profile: AccountProfilePaths,
    *,
    force_cloud: bool = True,
    overwrite: bool = False,
) -> None:
    """Ensure ``profile.config_file`` and ``profile.browser_dir`` exist, seeding from March7th if needed."""
    layout = detect_m7a_layout(m7a_root)
    profile.root.mkdir(parents=True, exist_ok=True)
    profile.browser_dir.mkdir(parents=True, exist_ok=True)

    if profile.config_file.is_file() and not overwrite:
        return

    candidates = [
        layout.config_file,
        layout.root / "assets" / "config" / "config.example.yaml",
    ]
    source_text = ""
    for candidate in candidates:
        if candidate.is_file():
            source_text = candidate.read_text(encoding="utf-8", errors="replace")
            break
    patched = patch_cloud_config(source_text, force_cloud=force_cloud)
    _atomic_write_text(profile.config_file, patched)


def import_current_to_profile(
    m7a_root: Path,
    profile: AccountProfilePaths,
    *,
    force_cloud: bool = True,
    include_browser: bool = False,
) -> None:
    """Import March7th's current live config.yaml (and optionally browser dir) into the account snapshot."""
    root = Path(m7a_root).resolve()
    layout = detect_m7a_layout(root)
    with _exclusive_install_lock(root):
        recover_stale_stash(layout)
        if not layout.config_file.is_file():
            raise ProfileOverlayError(f"未找到三月七配置文件：{layout.config_file}")
        seed_account_profile(root, profile, force_cloud=force_cloud, overwrite=True)
        if include_browser and layout.browser_dir.is_dir() and not _is_reparse_or_link(layout.browser_dir):
            if profile.browser_dir.exists():
                shutil.rmtree(profile.browser_dir)
            shutil.copytree(layout.browser_dir, profile.browser_dir, dirs_exist_ok=True)


def reset_browser_profile(profile: AccountProfilePaths) -> None:
    """Clear an account's isolated browser session while keeping its config.yaml intact."""
    if profile.browser_dir.exists():
        shutil.rmtree(profile.browser_dir)
    profile.browser_dir.mkdir(parents=True, exist_ok=True)


def describe_profile_status(profile: AccountProfilePaths) -> str:
    """Human-readable summary of whether this account has config + browser login data."""
    has_cfg = profile.config_file.is_file()
    has_browser = profile.browser_dir.is_dir() and any(profile.browser_dir.iterdir())
    if has_cfg and has_browser:
        return "已配置（含云游戏登录态）"
    if has_cfg:
        return "已生成配置（待登录云游戏）"
    return "未初始化（首次运行或配置时自动创建）"


@contextmanager
def activate_account_profile(
    m7a_root: Path,
    profile: AccountProfilePaths,
    *,
    force_cloud: bool = True,
    headless: Literal["inherit", "true", "false"] = "inherit",
    save_back: bool = False,
    preserve_overrides: bool = False,
) -> Iterator[M7ALayout]:
    """Overlay an account's config.yaml + isolated browser directory onto March7th, then restore cleanly.

    - ``save_back=True, preserve_overrides=False``: saves the modified live ``config.yaml`` back to
      ``profile.config_file`` on exit (used during interactive configuration sessions).
    - ``save_back=True, preserve_overrides=True``: saves runtime state updates (e.g., weekly/monthly
      task timestamps written by March7th) back to ``profile.config_file`` after YAML validation, while
      restoring any temporary per-run overrides (``headless`` / ``force_cloud``) to their original values.
    - ``save_back=False``: keeps ``profile.config_file`` unchanged while browser cookies written via the
      junction persist directly in ``profile.browser_dir``.
    """
    root = Path(m7a_root).resolve()
    layout = detect_m7a_layout(root)

    with _exclusive_install_lock(root):
        recover_stale_stash(layout)
        seed_account_profile(root, profile, force_cloud=force_cloud, overwrite=False)

        stash = layout.stash_dir
        stash.mkdir(parents=True, exist_ok=True)
        had_config = layout.config_file.is_file()
        browser_kind = _detect_browser_kind(layout.browser_dir)
        had_browser = browser_kind != "none"
        original_browser_target = (
            _read_link_target(layout.browser_dir)
            if browser_kind in ("junction", "symlink")
            else ""
        )
        meta: dict[str, object] = {
            "version": 2,
            "phase": "prepared",
            "had_config": had_config,
            "config_moved": False,
            "config_move_intent": False,
            "config_written": False,
            "config_write_intent": False,
            "had_browser": had_browser,
            "browser_kind": browser_kind,
            "browser_moved": False,
            "browser_move_intent": False,
            "original_browser_target": original_browser_target,
            "mount_kind": None,
            "browser_mounted": False,
            "browser_mount_intent": False,
            "account_browser": str(profile.browser_dir),
        }
        _write_stash_meta(stash, meta)

        try:
            if had_config:
                meta["config_move_intent"] = True
                _write_stash_meta(stash, meta)
                shutil.move(str(layout.config_file), str(stash / "config.yaml"))
                meta["config_moved"] = True
                meta["config_move_intent"] = False
                _write_stash_meta(stash, meta)

            if had_browser:
                meta["browser_move_intent"] = True
                _write_stash_meta(stash, meta)
                if browser_kind in ("junction", "symlink"):
                    _remove_link_only(layout.browser_dir)
                else:
                    shutil.move(str(layout.browser_dir), str(stash / "browser"))
                meta["browser_moved"] = True
                meta["browser_move_intent"] = False
                meta["phase"] = "stashed"
                _write_stash_meta(stash, meta)

            meta["browser_mount_intent"] = True
            _write_stash_meta(stash, meta)
            linked = _try_link_browser_dir(layout.browser_dir, profile.browser_dir)
            if linked is not None:
                mount_kind: Literal["junction", "symlink", "move"] = linked
            else:
                meta["mount_kind"] = "move"
                _write_stash_meta(stash, meta)
                shutil.move(str(profile.browser_dir), str(layout.browser_dir))
                mount_kind = "move"
            meta["mount_kind"] = mount_kind
            meta["browser_mounted"] = True
            meta["browser_mount_intent"] = False
            meta["phase"] = "mounted"
            _write_stash_meta(stash, meta)

            account_yaml = profile.config_file.read_text(encoding="utf-8", errors="replace")
            patched_yaml = patch_cloud_config(
                account_yaml,
                force_cloud=force_cloud,
                headless=headless,
            )
            meta["config_write_intent"] = True
            _write_stash_meta(stash, meta)
            _atomic_write_text(layout.config_file, patched_yaml)
            meta["config_written"] = True
            meta["config_write_intent"] = False
            meta["phase"] = "active"
            _write_stash_meta(stash, meta)

            yield layout
        finally:
            restore_errors: list[str] = []
            try:
                if save_back and meta["config_written"] and layout.config_file.is_file():
                    edited = layout.config_file.read_text(encoding="utf-8", errors="replace")
                    override_keys: list[str] = []
                    if preserve_overrides:
                        if force_cloud:
                            override_keys.extend(
                                ["cloud_game_enable", "browser_persistent_enable"]
                            )
                        if headless in ("true", "false"):
                            override_keys.append("browser_headless_enable")
                    prepared = _prepare_save_back_yaml(
                        edited,
                        account_yaml,
                        preserve_keys=tuple(override_keys),
                    )
                    if prepared is not None:
                        _atomic_write_text(profile.config_file, prepared)
            except Exception as exc:  # noqa: BLE001
                restore_errors.append(f"保存账号配置失败：{exc}")

            try:
                recover_stale_stash(layout)
            except Exception as exc:  # noqa: BLE001
                restore_errors.append(str(exc))

            if restore_errors:
                raise ProfileOverlayError("；".join(restore_errors))
