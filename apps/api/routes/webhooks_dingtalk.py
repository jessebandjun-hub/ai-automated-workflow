"""钉钉回调接口骨架。业务实现见 docs/05 开发计划 P2-2、P3-5。

回调必须验签并做幂等处理，实现时不得信任回调体中的身份信息。
"""

from __future__ import annotations

from fastapi import APIRouter

from packages.common.errors import NotImplementedYetError

router = APIRouter()


@router.post("/messages", summary="接收钉钉消息事件")
async def receive_message() -> None:
    raise NotImplementedYetError("钉钉消息接入（P2-2）")


@router.post("/cards", summary="接收卡片交互回调")
async def receive_card_action() -> None:
    raise NotImplementedYetError("卡片交互（P2-3）")


@router.post("/approvals", summary="接收审批动作回调")
async def receive_approval_action() -> None:
    raise NotImplementedYetError("审批回调（P3-5）")
