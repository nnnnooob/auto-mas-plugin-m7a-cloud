"""AUTO-MAS ScriptEntry and UserEntry models for March7th Cloud Multi-Account adapter."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated, ClassVar, Literal

from auto_mas_core import (
    STANDARD_BLOCKED_DIRS,
    ConfigCollection,
    ConfigGroup,
    PluginError,
    ScriptEntry,
    TagItem,
    Trigger,
    UiVisibility,
    UserEntry,
    Virtual,
    collection,
    path_policy,
    trigger,
    trigger_field,
    ui,
    ui_visibility,
    virtual_field,
)
from auto_mas_core.host.models_config_shared import none_as
from pydantic import Field

from .profile_store import (
    AccountProfilePaths,
    ProfileOverlayError,
    activate_account_profile,
    describe_profile_status,
    import_current_to_profile,
    profile_paths,
    reset_browser_profile,
    seed_account_profile,
)
from .runner import (
    cleanup_cloud_browsers,
    close_m7a_processes,
    find_m7a_cli,
    launch_cloud_login_and_wait,
    launch_gui_and_wait,
    read_browser_type,
)

InstallFolder = Annotated[
    Path | None,
    path_policy(kind="folder", must_exist=True, blocked_dirs=STANDARD_BLOCKED_DIRS),
]

TASK_CHOICES = Literal[
    "main",
    "routine",
    "daily",
    "power",
    "divergent",
    "currencywars",
    "universe",
    "fight",
]


def _tag(text: str, color: str) -> TagItem:
    return TagItem(text=text, color=color)


def _remained_day_tag(remained_day: int) -> TagItem:
    if remained_day == -1:
        color = "default"
    elif remained_day == 0:
        color = "red"
    elif remained_day <= 3:
        color = "orange"
    elif remained_day <= 7:
        color = "yellow"
    elif remained_day <= 30:
        color = "blue"
    else:
        color = "green"
    text = f"剩余天数：{remained_day}天" if remained_day >= 0 else "剩余天数：无期限"
    return _tag(text, color)


def _resolve_ids(user_entry: M7ACloudUserConfig) -> tuple[Path, AccountProfilePaths]:
    users = user_entry.parent
    script = users.parent if users is not None else None
    if not isinstance(script, M7ACloudConfig):
        raise PluginError("未找到所属的三月七云游戏托管配置")
    install_path = script.info.path
    if install_path is None:
        raise PluginError("请先在托管页填写并保存三月七安装目录")
    root = Path(install_path)
    if not root.is_dir():
        raise PluginError(f"三月七安装目录不存在：{root}")
    script_uid = str(getattr(script, "uid", "") or "script")
    user_uid = str(getattr(user_entry, "uid", "") or user_entry.info.name or "account")
    return root, profile_paths(script_uid, user_uid)


class M7ACloudUserConfig(UserEntry):
    """Per-account March7th Cloud HSR configuration with isolated config.yaml and browser profile."""

    ui_auto_save: ClassVar[bool] = True
    related_config: ClassVar = {}

    class InfoFields(UserEntry.Info):
        remained_day: Annotated[int, Field(ge=-1, le=9999)] = Field(
            default=-1, description="剩余天数，-1 表示不限制"
        )
        notes: str = Field(default="无", description="备注")
        target_kind: Literal["Task", "Workflow"] = Field(
            default="Task",
            description="运行三月七内置任务，或运行三月七「流程编排」里保存的流程",
        )
        task: TASK_CHOICES = Field(
            default="main",
            description="内置任务：main（完整运行）、routine（日常）、daily、power、divergent、currencywars 等",
        )
        workflow: str = Field(
            default="",
            description="三月七「流程编排」中保存的流程名称（仅当目标类型为 Workflow 时使用）",
        )
        force_cloud: bool = Field(
            default=True,
            description="覆写时强制开启 cloud_game_enable 与 browser_persistent_enable",
        )
        headless: Literal["inherit", "true", "false"] = Field(
            default="inherit",
            description="无窗口模式覆写：inherit 沿用该账号 config.yaml，true 强制无窗口，false 强制有窗口",
        )
        profile_status: Virtual[str] = Field(
            default="",
            description="当前账号的独立配置与云游戏浏览器目录状态",
        )

    info: InfoFields = Field(default_factory=InfoFields)  # pyright: ignore[reportIncompatibleVariableOverride]

    class ManageFields(ConfigGroup):
        cloud_login: Trigger = trigger(
            timeout=600,
            description="直接打开云·星穹铁道登录窗口（不跑任务），扫码登录该账号后关闭浏览器即自动保存登录态",
        )
        configure_account: Trigger = trigger(
            timeout=1800,
            description="切入该账号专属配置与云游戏浏览器目录并打开三月七界面；关闭三月七后自动保存并还原",
        )
        import_current: Trigger = trigger(
            timeout=60,
            description="将三月七当前 userdata/config.yaml 导入为此账号的独立配置快照",
        )
        reset_browser: Trigger = trigger(
            timeout=60,
            description="清空该账号专属云游戏浏览器目录（保留玩法配置，下次需重新扫码登录）",
        )

    manage: ManageFields = Field(default_factory=ManageFields)

    class DataFields(ConfigGroup):
        last_status: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = Field(
            default="", description="最近一次运行结果"
        )
        last_error: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = Field(
            default="", description="最近一次失败原因"
        )
        last_finished_at: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = Field(
            default="", description="最近一次结束时间"
        )

    data: DataFields = Field(default_factory=DataFields)

    class NotifyFields(UserEntry.Notify):
        if_send_statistic: bool = Field(default=False, description="是否发送统计信息")

    notify: NotifyFields = Field(default_factory=NotifyFields)

    @virtual_field("info.profile_status")
    def compute_profile_status(self) -> str:
        try:
            _, p = _resolve_ids(self)
            return describe_profile_status(p)
        except Exception:
            return "未关联托管目录"

    def _result_tags(self) -> list[TagItem]:
        tags: list[TagItem] = []
        status = (self.data.last_status or "").strip()
        if status:
            color = "green" if status == "完成" else "red" if status == "异常" else "gray"
            tags.append(_tag(f"上次：{status}", color))
        else:
            tags.append(_tag("尚未运行", "gray"))
        kind = "流程" if self.info.target_kind == "Workflow" else "任务"
        target = self.info.workflow if kind == "流程" else self.info.task
        if target:
            tags.append(_tag(f"{kind}：{target}", "blue"))
        tags.append(_remained_day_tag(self.info.remained_day))
        return tags

    @ui_visibility("game.game_id")
    def _hide_game(self) -> UiVisibility:
        return UiVisibility.HIDE

    @ui_visibility("info.tags")
    def _hide_tags(self) -> UiVisibility:
        return UiVisibility.HIDE

    @ui_visibility("info.plan_id")
    def _hide_plan_id(self) -> UiVisibility:
        return UiVisibility.HIDE

    @ui_visibility("info.config_path")
    def _hide_config_path(self) -> UiVisibility:
        return UiVisibility.HIDE

    @ui_visibility("info.mode")
    def _hide_mode(self) -> UiVisibility:
        return UiVisibility.HIDE

    @ui_visibility("info.if_quick_config")
    def _hide_if_quick_config(self) -> UiVisibility:
        return UiVisibility.HIDE

    @ui_visibility("info.proxy_status")
    def _hide_proxy_status(self) -> UiVisibility:
        return UiVisibility.HIDE

    @ui_visibility("info.last_result")
    def _hide_last_result(self) -> UiVisibility:
        return UiVisibility.HIDE

    @ui_visibility("info.task")
    def _task_visibility(self) -> UiVisibility:
        return UiVisibility.SHOW if self.info.target_kind == "Task" else UiVisibility.HIDE

    @ui_visibility("info.workflow")
    def _workflow_visibility(self) -> UiVisibility:
        return UiVisibility.SHOW if self.info.target_kind == "Workflow" else UiVisibility.HIDE

    @trigger_field("manage.cloud_login")
    async def _cloud_login(self) -> None:
        root, profile = _resolve_ids(self)
        try:
            await asyncio.to_thread(cleanup_cloud_browsers, root, [profile.browser_dir])
            await asyncio.to_thread(
                seed_account_profile,
                root,
                profile,
                force_cloud=self.info.force_cloud,
                overwrite=False,
            )
            browser_type = read_browser_type(profile.config_file)
            await launch_cloud_login_and_wait(
                root,
                profile.browser_dir,
                browser_type=browser_type,
                timeout_seconds=600.0,
            )
        except (ProfileOverlayError, FileNotFoundError, TimeoutError, OSError) as exc:
            raise PluginError(str(exc)) from exc
        finally:
            await asyncio.to_thread(cleanup_cloud_browsers, root, [profile.browser_dir])

    @trigger_field("manage.configure_account")
    async def _configure_account(self) -> None:
        root, profile = _resolve_ids(self)
        try:
            await asyncio.to_thread(close_m7a_processes, root, [profile.browser_dir])
            with activate_account_profile(
                root,
                profile,
                force_cloud=self.info.force_cloud,
                headless="false",
                save_back=True,
            ):
                try:
                    await launch_gui_and_wait(root, timeout_seconds=1800.0)
                finally:
                    await asyncio.to_thread(close_m7a_processes, root, [profile.browser_dir])
        except (ProfileOverlayError, FileNotFoundError, TimeoutError, OSError) as exc:
            raise PluginError(str(exc)) from exc

    @trigger_field("manage.import_current")
    async def _import_current(self) -> None:
        root, profile = _resolve_ids(self)
        try:
            await asyncio.to_thread(close_m7a_processes, root, [profile.browser_dir])
            await asyncio.to_thread(
                import_current_to_profile,
                root,
                profile,
                force_cloud=self.info.force_cloud,
                include_browser=False,
            )
        except (ProfileOverlayError, OSError) as exc:
            raise PluginError(str(exc)) from exc

    @trigger_field("manage.reset_browser")
    async def _reset_browser(self) -> None:
        _, profile = _resolve_ids(self)
        try:
            await asyncio.to_thread(reset_browser_profile, profile)
        except OSError as exc:
            raise PluginError(f"清空云游戏浏览器目录失败：{exc}") from exc


class M7ACloudConfig(ScriptEntry):
    """March7th Cloud Multi-Account host script configuration."""

    ui_auto_save: ClassVar[bool] = True
    related_config: ClassVar = {}

    class InfoFields(ScriptEntry.Info):
        path: InstallFolder = Field(
            default_factory=lambda: None,
            description="三月七小助手的安装目录（含 m7a.exe 与 March7th Launcher.exe）",
        )

    info: InfoFields = Field(default_factory=InfoFields)  # pyright: ignore[reportIncompatibleVariableOverride]

    class RunFields(ConfigGroup):
        failure_replay_enabled: bool = Field(
            default=False, description="失败时保存 OBS 回放"
        )
        run_time_limit: Annotated[int, Field(ge=1, le=9999), none_as(1)] = Field(
            default=60, description="单次运行的超时限制（分钟）"
        )
        run_times_limit: Annotated[int, Field(ge=1, le=9999), none_as(1)] = Field(
            default=2, description="失败任务的最大尝试次数（含首次）"
        )
        hard_time_limit: Annotated[int, Field(ge=1, le=9999), none_as(1)] = Field(
            default=120, description="单账号运行总时限（分钟），包含全部重试"
        )

    run: RunFields = Field(default_factory=RunFields)
    users: ConfigCollection[M7ACloudUserConfig] = collection(M7ACloudUserConfig)  # pyright: ignore[reportIncompatibleVariableOverride]

    @ui_visibility("game.game_id")
    def _hide_game(self) -> UiVisibility:
        return UiVisibility.HIDE

    def require_install_root(self) -> Path:
        if self.info.path is None:
            raise PluginError("尚未配置三月七安装目录")
        root = Path(self.info.path)
        find_m7a_cli(root)
        return root
