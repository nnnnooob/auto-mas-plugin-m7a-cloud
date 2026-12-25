"""Account-level result notifications via AUTO-MAS host Notify."""

from __future__ import annotations

from auto_mas_core import UserEntry
from auto_mas_core.host.models_task import TaskItem
from auto_mas_core.host.utils import get_logger
from auto_mas_core.notify import Notify, NotifyPayload

from .runner import RunResult

logger = get_logger("三月七云多号通知")

_TAIL_LINES = 20


def build_result_payload(
    *, account_name: str, target: str, result: RunResult | None, status: str, reason: str
) -> NotifyPayload:
    title = f"三月七云多号 · {account_name} · {status}"
    lines = [
        f"账号：{account_name}",
        f"目标：{target}",
        f"结果：{reason or status}",
    ]
    if result is not None and not result.success and result.tail:
        lines.append("最近输出：")
        lines.extend(f"  {line}" for line in result.tail[-_TAIL_LINES:])
    return NotifyPayload(title=title, text="\n".join(lines))


async def send_result(
    *,
    user_config: UserEntry,
    task_info: TaskItem,
    account_name: str,
    target: str,
    result: RunResult | None,
    status: str,
    reason: str,
) -> None:
    """Deliver notification via AUTO-MAS host Notify; failures never alter task outcome."""
    payload = build_result_payload(
        account_name=account_name,
        target=target,
        result=result,
        status=status,
        reason=reason,
    )
    try:
        delivery = await Notify.push_statistics_report(
            payload=payload,
            user_config=user_config,
            task_info=task_info,
        )
        if delivery.attempted == 0:
            logger.debug("三月七云多号结果通知没有可投递的目标")
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"三月七云多号结果通知发送失败：{exc}")
