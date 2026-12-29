"""认证：开发模式免登换取令牌、查询当前用户。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.dependencies import CurrentUserDep, SettingsDep
from packages.common.errors import PermissionDeniedError
from packages.common.security import TokenClaims, create_access_token
from packages.db.models.user import User
from packages.db.session import get_session
from packages.schemas import CurrentUser, LoginRequest, TokenResponse

router = APIRouter()


async def _get_or_create_user(session: AsyncSession, payload: LoginRequest) -> User:
    user = (
        await session.execute(select(User).where(User.external_id == payload.external_id))
    ).scalar_one_or_none()
    if user is not None:
        return user

    user = User(external_id=payload.external_id, name=payload.name, platform_role="developer")
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


@router.post("/login", response_model=TokenResponse, summary="开发模式免登换取令牌")
async def login(
    payload: LoginRequest,
    settings: SettingsDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> TokenResponse:
    """仅在 EDA_AUTH_DEV_MODE=true 且非生产环境可用；钉钉免登在 P2 接入。"""
    if not settings.auth_dev_mode or settings.is_prod:
        raise PermissionDeniedError("开发模式登录已关闭")

    user = await _get_or_create_user(session, payload)
    if user.status != "active":
        raise PermissionDeniedError("用户已被禁用")

    token = create_access_token(
        TokenClaims(
            user_id=str(user.id),
            external_id=user.external_id,
            name=user.name,
            platform_role=user.platform_role,
        ),
        settings,
    )
    return TokenResponse(
        access_token=token,
        expires_in=settings.jwt_expire_minutes * 60,
        user=CurrentUser(
            user_id=str(user.id),
            external_id=user.external_id,
            name=user.name,
            platform_role=user.platform_role,
        ),
    )


@router.get("/me", response_model=CurrentUser, summary="查询当前用户")
async def current_user(user: CurrentUserDep) -> CurrentUser:
    return user
