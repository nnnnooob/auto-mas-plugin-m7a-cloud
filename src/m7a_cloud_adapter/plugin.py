"""AUTO-MAS ScriptAdapterPlugin entry point for March7th Cloud Multi-Account."""

from __future__ import annotations

from auto_mas_core import (
    Config,
    ScriptAdapterPlugin,
    ScriptTypeDecl,
    TaskMode,
)

from .config import M7ACloudConfig, M7ACloudUserConfig
from .expander import M7ACloudExpander


class Plugin(ScriptAdapterPlugin):
    """Per-account March7th config.yaml + Cloud HSR browser profile overlay adapter."""

    wants = ("obs.save_replay",)
    script_type_key = "M7ACloud"
    decl = ScriptTypeDecl(
        activity_game="starrail",
        script_type=M7ACloudConfig,
        user_type=M7ACloudUserConfig,
        plan_type=None,
        expander_class=M7ACloudExpander,
        supported_modes=(TaskMode.AUTO_PROXY,),
        first_account_mode="direct",
    )

    async def pre_enable(self) -> None:
        refs = {"PlanConfig": Config.PlanConfig, "games": Config.GameConfig}
        M7ACloudConfig.related_config = refs
        M7ACloudUserConfig.related_config = refs


PLUGIN = Plugin
