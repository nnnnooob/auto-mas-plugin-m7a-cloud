"""L4 AutoProxyWorker: activates per-account config.yaml + Cloud HSR browser profile, runs m7a.exe, restores."""

from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime
from pathlib import Path
import time

from auto_mas_core import AutoProxyWorker, DeviceHandle, History, Plugin, UserEntry
from auto_mas_core.execution_session import is_worker
from auto_mas_core.host.models_schema import HistoryAttachmentInput, HistoryWrite
from auto_mas_core.host.utils import get_logger

from .config import M7ACloudUserConfig
from .expander import M7ACloudExpander, now_iso
from .notify import send_result
from .profile_store import (
    ProfileOverlayError,
    activate_account_profile,
    profile_paths,
)
from .runner import (
    EXIT_BUSY,
    RunResult,
    RunTarget,
    close_m7a_processes,
    is_retryable_exit,
    run_m7a_task,
)

logger = get_logger("三月七云多号账号")

BUSY_RETRY_DELAY_SECONDS = 20.0
FLUSH_INTERVAL_SECONDS = 1.0
LOG_WINDOW_LINES = 400


async def _save_history(record: HistoryWrite, *, replay: bool = False) -> None:
    if replay and record.status == "error" and not is_worker():
        try:
            save = Plugin.services.get("obs.save_replay")
            if save is not None:
                clip = await save()
                if clip is not None:
                    record.attachments.append(
                        HistoryAttachmentInput(
                            path=clip.path,
                            archive_mode=clip.archive_mode,
                            kind="video",
                            role="failure_replay",
                            display_name="失败回放",
                        )
                    )
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"失败回放不可用，继续保存历史：{exc}")
    try:
        await History.record(record)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"历史保存失败：{exc}")


class M7ACloudWorker(AutoProxyWorker):
    """Runs one account under its isolated March7th config.yaml + browser profile."""

    mark_user_cancelled = False

    def __init__(
        self,
        expander: M7ACloudExpander,
        user,
        config: UserEntry | M7ACloudUserConfig | None,
        *,
        device: DeviceHandle | None = None,
    ) -> None:
        super().__init__(expander, user, config, device=device)
        self.expander: M7ACloudExpander = expander
        self._started_at = datetime.now().astimezone()
        self._window: deque[str] = deque(maxlen=LOG_WINDOW_LINES)
        self._log_buffer: list[str] = []
        self._last_flush = 0.0
        self._last_message = ""

    def account(self) -> M7ACloudUserConfig:
        cfg = self.user_config
        assert isinstance(cfg, M7ACloudUserConfig), "账号配置类型错误"
        return cfg

    def _stopped(self) -> bool:
        return self.cancelled or self.expander.stop_requested()

    async def _write_window(self) -> None:
        try:
            await self.script_info.set_log("\n".join(self._window))
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"写入调度台日志失败：{exc}")

    async def _output_line(self, line: str) -> None:
        text = line.rstrip()
        if not text.strip():
            return
        self._log_buffer.append(text)
        now = time.monotonic()
        if now - self._last_flush >= FLUSH_INTERVAL_SECONDS:
            await self._flush_logs()

    async def _push_line(self, line: str) -> None:
        """Immediately flush a milestone log line to the scheduler console."""
        if self._log_buffer:
            self._window.extend(self._log_buffer)
            self._log_buffer.clear()
        self._window.append(line.rstrip())
        self._last_flush = time.monotonic()
        await self._write_window()

    async def _flush_logs(self) -> None:
        if not self._log_buffer:
            return
        self._window.extend(self._log_buffer)
        self._log_buffer.clear()
        self._last_flush = time.monotonic()
        await self._write_window()

    async def _settle(
        self,
        *,
        status: str,
        reason: str = "",
        target_label: str = "",
        result: RunResult | None = None,
        notify: bool = True,
    ) -> None:
        cfg = self.account()
        cfg.data.last_status = status
        cfg.data.last_error = reason if status == "异常" else ""
        cfg.data.last_finished_at = now_iso()
        self._last_message = reason or status
        try:
            await cfg.commit()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"保存账号状态失败：{exc}")
        await self.expander.record_user_state(
            self.user_info,
            status=status,
            reason=reason or ("完成" if status == "完成" else status),
        )
        if notify:
            await send_result(
                user_config=cfg,
                task_info=self.task_info,
                account_name=cfg.info.name,
                target=target_label or "三月七云多号",
                result=result,
                status=status,
                reason=reason or status,
            )

    async def main_logic(self) -> None:
        cfg = self.account()
        script_cfg = self.expander.script_config
        root = Path(script_cfg.info.path)  # type: ignore[arg-type]
        script_uid = str(getattr(script_cfg, "uid", "") or "script")
        user_uid = str(getattr(cfg, "uid", "") or cfg.info.name or "account")
        profile = profile_paths(script_uid, user_uid)

        target = RunTarget(
            kind=cfg.info.target_kind,
            task=cfg.info.task,
            workflow=cfg.info.workflow,
        )
        run_cfg = script_cfg.run
        attempts = max(1, int(run_cfg.run_times_limit))
        attempt_timeout = float(run_cfg.run_time_limit) * 60.0
        hard_deadline = time.monotonic() + float(run_cfg.hard_time_limit) * 60.0

        await self._push_line(
            f"[M7ACloud] 账号「{cfg.info.name}」准备切入独立配置与云游戏浏览器目录（{profile.root}）"
        )
        closed = await asyncio.to_thread(close_m7a_processes, root, [profile.browser_dir])
        if closed:
            await self._push_line(f"[M7ACloud] 覆写配置前已关闭 {closed} 个残留三月七/云浏览器进程")

        last: RunResult | None = None
        try:
            with activate_account_profile(
                root,
                profile,
                force_cloud=cfg.info.force_cloud,
                headless=cfg.info.headless,
                save_back=True,
                preserve_overrides=True,
            ):
                await self._push_line(
                    f"[M7ACloud] 已覆写 config.yaml 并挂载云游戏浏览器目录，开始执行{target.describe()}"
                )
                for attempt in range(1, attempts + 1):
                    if self._stopped():
                        break
                    remaining = hard_deadline - time.monotonic()
                    if remaining <= 0:
                        await self._push_line("[M7ACloud] 已到达单账号总时限，停止重试")
                        break
                    if attempt > 1:
                        await self._push_line(
                            f"[M7ACloud] 第 {attempt}/{attempts} 次尝试：{target.describe()}"
                        )
                    timeout = min(attempt_timeout, remaining)
                    last = await run_m7a_task(
                        root,
                        target,
                        timeout_seconds=timeout,
                        on_line=self._output_line,
                        stop_check=self._stopped,
                        browser_dirs=[profile.browser_dir],
                    )
                    await self._flush_logs()
                    if last.success or last.stopped or last.timed_out:
                        break
                    if not is_retryable_exit(last.returncode) or attempt >= attempts:
                        break
                    if last.returncode == EXIT_BUSY:
                        await self._push_line(
                            f"[M7ACloud] 上游忙碌，{int(BUSY_RETRY_DELAY_SECONDS)} 秒后重试…"
                        )
                        await asyncio.sleep(BUSY_RETRY_DELAY_SECONDS)
        except ProfileOverlayError as exc:
            await self._push_line(f"[M7ACloud] 配置覆写/还原异常：{exc}")
            await self._settle(status="异常", reason=str(exc), target_label=target.describe())
            return
        except asyncio.CancelledError:
            await self._push_line("[M7ACloud] 任务已取消，已关闭云游戏浏览器并还原原配置")
            await self._settle(status="已取消", reason="用户停止", target_label=target.describe())
            raise
        finally:
            await self._flush_logs()

        if last is not None and last.success:
            await self._push_line("[M7ACloud] 运行完成，已关闭云游戏浏览器并还原原配置")
            await self._settle(status="完成", reason="完成", target_label=target.describe(), result=last)
            return

        if self._stopped() or (last is not None and last.stopped):
            await self._push_line("[M7ACloud] 已停止，已关闭云游戏浏览器并还原原配置")
            await self._settle(status="已取消", reason="用户停止", target_label=target.describe(), result=last)
            return

        error_msg = last.message if last is not None else "任务未正常完成"
        await self._push_line(f"[M7ACloud] 运行失败：{error_msg}")
        await self._settle(status="异常", reason=error_msg, target_label=target.describe(), result=last)

    async def final_task(self) -> None:
        await super().final_task()
        if (
            not self._entered
            and self._stopped()
            and self.user_info.status in ("等待", "运行")
        ):
            await self.user_info.set_state(status="已取消")

    async def finish(self) -> None:
        if self._stopped() and self.user_info.status == "运行":
            await self.user_info.set_state(status="已取消")

        state = self.user_info.status
        status = {"完成": "success", "已取消": "cancelled", "跳过": "skipped"}.get(
            state, "error"
        )
        await _save_history(
            HistoryWrite(
                time=self._started_at,
                username=self.user_info.info.name,
                script_name=self.script_info.info.name,
                status=status,
                message=self._last_message or (self._window[-1] if self._window else state),
                logs="\n".join(self._window),
            ),
            replay=self.expander.script_config.run.failure_replay_enabled,
        )
