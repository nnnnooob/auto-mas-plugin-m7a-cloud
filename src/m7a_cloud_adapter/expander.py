"""L3 UserExpander for March7th Cloud Multi-Account adapter."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from auto_mas_core import DeviceHandle, ScriptSkip, UserExpander
from auto_mas_core.host.utils import get_logger

from .config import M7ACloudConfig
from .runner import find_m7a_cli

logger = get_logger("三月七云多号调度")


def now_iso() -> str:
    return datetime.now(UTC).astimezone().isoformat(timespec="seconds")


class M7ACloudExpander(UserExpander[M7ACloudConfig]):
    """Serializes per-account Cloud HSR runs over a single March7th installation."""

    def __init__(self, script, config, *, device: DeviceHandle | None = None):
        super().__init__(script, config, device=device)
        self.begin_time = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")

    def stop_requested(self) -> bool:
        return self.cancelled or self.task_info.info.status == "cancelled"

    def build_worker(self, user, config, *, device: DeviceHandle | None = None):
        from .worker import M7ACloudWorker

        return M7ACloudWorker(self, user, config, device=device)

    async def check(self) -> str | ScriptSkip | None:
        install_path = self.script_config.info.path
        if install_path is None:
            return "尚未配置三月七安装目录"
        root = Path(install_path)
        if not root.is_dir():
            return f"三月七安装目录不存在：{root}"
        try:
            find_m7a_cli(root)
        except FileNotFoundError as exc:
            return str(exc)
        return None

    async def prepare(self) -> None:
        self.script_config.require_install_root()

    async def finish(self) -> None:
        return None
