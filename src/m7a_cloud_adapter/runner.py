"""Subprocess runner for March7thAssistant CLI (m7a.exe) and GUI launcher."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Literal

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_LAUNCH_RUN_ID_RE = re.compile(r"^\[m7a\].*运行编号\s*(\d{8}-\d{6}-[0-9a-f]{4})")
_M7A_BROWSER_TAG = "--march-7th-assistant-sr-cloud-game"
_M7A_PROCESS_NAMES = {
    "m7a.exe",
    "march7th assistant.exe",
    "march7th launcher.exe",
}
_BROWSER_PROCESS_NAMES = {
    "chrome.exe",
    "msedge.exe",
    "chromedriver.exe",
    "msedgedriver.exe",
    "chrome",
    "chromium",
}

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_FIRST_RUN = 3
EXIT_BUSY = 4
EXIT_ELEVATION = 5
EXIT_STOPPED = 6

EXIT_MESSAGES = {
    EXIT_OK: "任务完成",
    EXIT_FAILED: "任务执行失败",
    EXIT_USAGE: "参数或目标配置错误",
    EXIT_FIRST_RUN: "请先本人打开三月七图形界面并确认首次使用免责声明",
    EXIT_BUSY: "三月七当前已有任务正在运行",
    EXIT_ELEVATION: "未获得管理员权限，请在三月七「设置 → 高级」开启免 UAC 运行",
    EXIT_STOPPED: "任务已停止",
}


@dataclass(frozen=True)
class RunTarget:
    kind: Literal["Task", "Workflow"] = "Task"
    task: str = "main"
    workflow: str = ""

    def describe(self) -> str:
        if self.kind == "Workflow":
            return f"流程「{self.workflow}」"
        return f"任务「{self.task}」"

    def cli_args(self) -> list[str]:
        common = ["--after-finish", "None", "--non-interactive", "--json"]
        if self.kind == "Workflow":
            wf = self.workflow.strip()
            if not wf:
                raise ValueError("尚未填写三月七流程名称")
            return ["--workflow-name", wf, *common]
        task = self.task.strip() or "main"
        return [task, *common]


@dataclass
class RunResult:
    success: bool
    returncode: int
    status: str = ""
    message: str = ""
    tail: list[str] = field(default_factory=list)
    stopped: bool = False
    timed_out: bool = False
    record: dict[str, Any] = field(default_factory=dict)


def find_m7a_cli(m7a_root: Path) -> Path:
    root = Path(m7a_root)
    for name in ("m7a.exe", "March7th Assistant.exe"):
        candidate = root / name
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"未在目录中找到 m7a.exe：{root}")


def find_m7a_gui(m7a_root: Path) -> Path:
    root = Path(m7a_root)
    for name in ("March7th Launcher.exe", "March7th Assistant.exe"):
        candidate = root / name
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"未在目录中找到三月七图形界面程序：{root}")


def is_retryable_exit(returncode: int) -> bool:
    return returncode in (EXIT_FAILED, EXIT_BUSY)


def _extract_last_json(lines: list[str]) -> dict[str, Any]:
    for line in reversed(lines):
        stripped = line.strip()
        if not stripped.startswith("{"):
            continue
        try:
            obj = json.loads(stripped)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return {}


def _clean_env() -> dict[str, str]:
    env = os.environ.copy()
    env.pop("VIRTUAL_ENV", None)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


async def _query_active_run_id(cli_path: Path, m7a_root: Path) -> str:
    try:
        creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        proc = await asyncio.create_subprocess_exec(
            str(cli_path),
            "--status",
            "--json",
            cwd=str(m7a_root),
            env=_clean_env(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            creationflags=creationflags,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=10.0)
        text = stdout.decode("utf-8", errors="replace")
        for line in reversed(text.splitlines()):
            s = line.strip()
            if not s.startswith("{"):
                continue
            data = json.loads(s)
            if isinstance(data, dict):
                active = data.get("active_run")
                if isinstance(active, dict) and active.get("run_id"):
                    return str(active["run_id"])
    except Exception:
        pass
    return ""


async def _request_stop(cli_path: Path, m7a_root: Path, run_id: str) -> None:
    target_id = run_id or await _query_active_run_id(cli_path, m7a_root)
    if not target_id:
        return
    try:
        creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        proc = await asyncio.create_subprocess_exec(
            str(cli_path),
            "--control",
            target_id,
            "stop",
            cwd=str(m7a_root),
            env=_clean_env(),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            creationflags=creationflags,
        )
        await asyncio.wait_for(proc.wait(), timeout=20.0)
    except Exception:
        pass


def _path_markers(path: Path) -> set[str]:
    """Return both un-resolved (junction) and resolved normalized forms of a path."""
    out = {os.path.normcase(os.path.normpath(os.path.abspath(str(path))))}
    try:
        out.add(os.path.normcase(os.path.normpath(str(path.resolve()))))
    except OSError:
        pass
    return out


def _taskkill_pid(pid: int) -> None:
    if sys.platform != "win32":
        return
    try:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=5,
            check=False,
        )
    except Exception:
        pass


def cleanup_cloud_browsers(m7a_root: Path, extra_dirs: list[Path] | None = None) -> int:
    """Terminate all Cloud HSR browser / driver processes belonging to March7th.

    Matches by:
    1. March7th's official ``--march-7th-assistant-sr-cloud-game`` flag, OR
    2. Command-line reference to un-resolved or resolved ``userdata/browser``,
       ``3rdparty/WebBrowser``, or the account's isolated browser directory, OR
    3. Executable located inside ``<m7a_root>/3rdparty/WebBrowser``.
    """
    try:
        import psutil
    except ImportError:
        return 0

    markers: set[str] = set()
    for candidate in (
        m7a_root / "userdata" / "browser",
        m7a_root / "3rdparty" / "WebBrowser",
        *(extra_dirs or []),
    ):
        markers.update(_path_markers(candidate))
    wb_markers = _path_markers(m7a_root / "3rdparty" / "WebBrowser")

    victims = []
    seen_pids: set[int] = set()
    for proc in psutil.process_iter(["pid", "name", "cmdline", "exe"]):
        try:
            name = (proc.info.get("name") or "").lower()
            if name not in _BROWSER_PROCESS_NAMES:
                continue
            cmdline_list = proc.info.get("cmdline") or []
            cmdline = " ".join(cmdline_list)
            norm_cmd = os.path.normcase(cmdline.replace("/", os.sep))
            exe_str = os.path.normcase(os.path.normpath(proc.info.get("exe") or ""))

            matched = (
                _M7A_BROWSER_TAG in cmdline_list
                or _M7A_BROWSER_TAG in cmdline
                or any(m in norm_cmd for m in markers)
                or (exe_str and any(exe_str.startswith(w) for w in wb_markers))
            )
            if matched and proc.pid not in seen_pids:
                seen_pids.add(proc.pid)
                victims.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    if not victims:
        return 0

    # First ask browsers politely to exit so Chromium flushes cookies to disk
    for proc in victims:
        try:
            proc.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    _, alive = psutil.wait_procs(victims, timeout=4.0)
    for proc in alive:
        try:
            proc.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            _taskkill_pid(proc.pid)
    _, still_alive = psutil.wait_procs(alive, timeout=2.0)
    for proc in still_alive:
        _taskkill_pid(proc.pid)
    return len(victims)


def close_m7a_processes(m7a_root: Path, extra_dirs: list[Path] | None = None) -> int:
    """Close any running March7th processes (Launcher/Assistant/m7a) and its cloud browsers before config swap."""
    closed = 0
    try:
        import psutil
    except ImportError:
        return 0

    root_markers = _path_markers(m7a_root)
    victims = []
    seen_pids: set[int] = set()
    for proc in psutil.process_iter(["pid", "name", "exe", "cmdline"]):
        try:
            name = (proc.info.get("name") or "").lower()
            if name not in _M7A_PROCESS_NAMES:
                continue
            exe_str = os.path.normcase(os.path.normpath(proc.info.get("exe") or ""))
            cmdline = os.path.normcase(" ".join(proc.info.get("cmdline") or []).replace("/", os.sep))
            if any(exe_str.startswith(r) or r in cmdline for r in root_markers):
                if proc.pid not in seen_pids:
                    seen_pids.add(proc.pid)
                    victims.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    if victims:
        for proc in victims:
            try:
                proc.terminate()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        _, alive = psutil.wait_procs(victims, timeout=4.0)
        for proc in alive:
            try:
                proc.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                _taskkill_pid(proc.pid)
        _, still_alive = psutil.wait_procs(alive, timeout=2.0)
        for proc in still_alive:
            _taskkill_pid(proc.pid)
        closed += len(victims)

    closed += cleanup_cloud_browsers(m7a_root, extra_dirs)
    return closed


def _terminate_process_tree(pid: int) -> None:
    try:
        import psutil

        parent = psutil.Process(pid)
        children = parent.children(recursive=True)
        for child in children:
            try:
                child.terminate()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        try:
            parent.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
        _, alive = psutil.wait_procs([*children, parent], timeout=5.0)
        for p in alive:
            try:
                p.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
    except Exception:
        pass


async def run_m7a_task(
    m7a_root: Path,
    target: RunTarget,
    *,
    timeout_seconds: float,
    on_line: Callable[[str], Awaitable[None] | None] | None = None,
    stop_check: Callable[[], bool] | None = None,
    browser_dirs: list[Path] | None = None,
) -> RunResult:
    """Execute ``m7a.exe`` headlessly, streaming output and honoring timeout/cancellation."""
    cli = find_m7a_cli(m7a_root)
    args = target.cli_args()

    creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    proc = await asyncio.create_subprocess_exec(
        str(cli),
        *args,
        cwd=str(m7a_root),
        env=_clean_env(),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        creationflags=creationflags,
    )

    lines: list[str] = []
    timed_out = False
    stopped = False
    detected_run_id = ""
    deadline = asyncio.get_running_loop().time() + max(10.0, float(timeout_seconds))
    assert proc.stdout is not None

    try:
        while True:
            if stop_check is not None and stop_check():
                stopped = True
                await _request_stop(cli, m7a_root, detected_run_id)
                break
            if asyncio.get_running_loop().time() >= deadline:
                timed_out = True
                await _request_stop(cli, m7a_root, detected_run_id)
                break
            try:
                raw = await asyncio.wait_for(proc.stdout.readline(), timeout=1.0)
            except TimeoutError:
                if proc.returncode is not None:
                    break
                continue
            if not raw:
                break
            text = _ANSI_ESCAPE_RE.sub("", raw.decode("utf-8", errors="replace")).rstrip("\r\n")
            if not detected_run_id:
                m = _LAUNCH_RUN_ID_RE.match(text.strip())
                if m is not None:
                    detected_run_id = m.group(1)
            lines.append(text)
            if len(lines) > 200:
                del lines[:-200]
            if on_line is not None:
                res = on_line(text)
                if asyncio.iscoroutine(res):
                    await res
    except asyncio.CancelledError:
        stopped = True
        try:
            await asyncio.shield(_request_stop(cli, m7a_root, detected_run_id))
        except Exception:
            pass
        raise
    finally:
        if proc.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(), timeout=10.0)
            except (TimeoutError, asyncio.CancelledError):
                _terminate_process_tree(proc.pid)
                try:
                    proc.kill()
                except OSError:
                    pass
        # Always close any detached/elevated March7th worker processes FIRST and
        # then all Cloud HSR browser/driver processes synchronously in finally
        # (even under CancelledError and after normal account completion) so
        # nothing can relaunch Chrome or hold file locks on the junction.
        close_m7a_processes(m7a_root, browser_dirs)

    rc = proc.returncode if proc.returncode is not None else EXIT_FAILED
    record = _extract_last_json(lines)
    status = str(record.get("status", "")).strip().lower()

    if timed_out:
        return RunResult(
            success=False,
            returncode=rc,
            status="timeout",
            message="任务运行超时已中止",
            tail=lines[-40:],
            timed_out=True,
            record=record,
        )
    if stopped or rc == EXIT_STOPPED:
        return RunResult(
            success=False,
            returncode=rc,
            status="stopped",
            message=EXIT_MESSAGES[EXIT_STOPPED],
            tail=lines[-40:],
            stopped=True,
            record=record,
        )

    ok = rc == EXIT_OK and (not status or status == "success")
    msg = str(record.get("error") or record.get("message") or EXIT_MESSAGES.get(rc, f"退出码 {rc}"))
    return RunResult(
        success=ok,
        returncode=rc,
        status=status or ("success" if ok else "failed"),
        message="运行成功" if ok else msg,
        tail=lines[-40:],
        record=record,
    )


async def launch_gui_and_wait(m7a_root: Path, *, timeout_seconds: float = 1800.0) -> int:
    """Launch March7th GUI and wait until the user closes it."""
    gui = find_m7a_gui(m7a_root)
    proc = await asyncio.create_subprocess_exec(
        str(gui),
        cwd=str(m7a_root),
        env=_clean_env(),
    )
    try:
        return await asyncio.wait_for(proc.wait(), timeout=timeout_seconds)
    except TimeoutError:
        proc.terminate()
        raise


CLOUD_GAME_URL = "https://sr.mihoyo.com/cloud"


def read_browser_type(config_file: Path) -> str:
    """Read ``browser_type`` from a March7th config.yaml, defaulting to ``integrated``."""
    if not config_file.is_file():
        return "integrated"
    text = config_file.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"^[ \t]*browser_type[ \t]*:[ \t]*['\"]?([A-Za-z0-9_-]+)['\"]?", text, re.MULTILINE)
    if not m:
        return "integrated"
    val = m.group(1).strip().lower()
    return val if val in ("integrated", "chrome", "edge") else "integrated"


def find_cloud_browser_exe(m7a_root: Path, browser_type: str = "integrated") -> Path:
    """Locate the browser executable matching March7th's ``browser_type``."""
    btype = browser_type.strip().lower() or "integrated"
    env_browser = os.environ.get("MARCH7TH_BROWSER_PATH", "").strip()
    if env_browser and Path(env_browser).is_file():
        return Path(env_browser)

    def _find_integrated() -> Path | None:
        wb = Path(m7a_root) / "3rdparty" / "WebBrowser" / "chrome"
        if wb.is_dir():
            candidates = sorted(wb.rglob("chrome.exe" if sys.platform == "win32" else "chrome"), reverse=True)
            for c in candidates:
                if c.is_file():
                    return c
        return None

    def _find_system_chrome() -> Path | None:
        import shutil

        for name in ("chrome", "google-chrome", "chromium"):
            hit = shutil.which(name)
            if hit:
                return Path(hit)
        if sys.platform == "win32":
            for base in (
                os.environ.get("PROGRAMFILES", ""),
                os.environ.get("PROGRAMFILES(X86)", ""),
                os.environ.get("LOCALAPPDATA", ""),
            ):
                if not base:
                    continue
                p = Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe"
                if p.is_file():
                    return p
        return None

    def _find_system_edge() -> Path | None:
        import shutil

        hit = shutil.which("msedge")
        if hit:
            return Path(hit)
        if sys.platform == "win32":
            for base in (
                os.environ.get("PROGRAMFILES(X86)", ""),
                os.environ.get("PROGRAMFILES", ""),
                os.environ.get("LOCALAPPDATA", ""),
            ):
                if not base:
                    continue
                p = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
                if p.is_file():
                    return p
        return None

    if btype == "edge":
        found = _find_system_edge() or _find_integrated() or _find_system_chrome()
    elif btype == "chrome":
        found = _find_system_chrome() or _find_integrated() or _find_system_edge()
    else:
        found = _find_integrated() or _find_system_chrome() or _find_system_edge()

    if found is None:
        raise FileNotFoundError(
            "未找到可用的云游戏浏览器（3rdparty/WebBrowser 尚未下载集成 Chrome，且系统未检测到 Chrome/Edge）。"
            "请先在三月七中下载集成浏览器，或安装 Chrome / Edge。"
        )
    return found


async def launch_cloud_login_and_wait(
    m7a_root: Path,
    account_browser_dir: Path,
    *,
    browser_type: str = "integrated",
    timeout_seconds: float = 600.0,
) -> int:
    """Open March7th's cloud browser directly to sr.mihoyo.com/cloud with this account's exact profile dir."""
    exe = find_cloud_browser_exe(m7a_root, browser_type)
    # Match March7th module/game/cloud.py: <browser_dir>/<browser_type.capitalize()>/Default
    user_data_dir = account_browser_dir / browser_type.capitalize()
    user_data_dir.mkdir(parents=True, exist_ok=True)

    args = [
        _M7A_BROWSER_TAG,
        f"--user-data-dir={user_data_dir}",
        "--profile-directory=Default",
        "--no-first-run",
        "--no-default-browser-check",
        "--window-size=1280,820",
        CLOUD_GAME_URL,
    ]
    proc = await asyncio.create_subprocess_exec(
        str(exe),
        *args,
        cwd=str(m7a_root),
        env=_clean_env(),
    )
    try:
        return await asyncio.wait_for(proc.wait(), timeout=timeout_seconds)
    except TimeoutError:
        await asyncio.to_thread(_terminate_process_tree, proc.pid)
        raise
