"""FastAPI 依赖：认证、当前用户、平台策略。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from packages.common import context
from packages.common.config import Settings, get_settings
from packages.common.errors import PermissionDeniedError, UnauthorizedError
from packages.common.security import decode_access_token
from packages.permissions import PlatformPolicy, PlatformRole, ensure_platform_role
from packages.schemas import CurrentUser

bearer_scheme = HTTPBearer(auto_error=False)


def get_settings_dep() -> Settings:
    return get_settings()


def get_platform_policy(settings: Annotated[Settings, Depends(get_settings_dep)]) -> PlatformPolicy:
    return PlatformPolicy.from_settings(settings)


def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> CurrentUser:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise UnauthorizedError()

    claims = decode_access_token(credentials.credentials)
    try:
        role = PlatformRole(claims.platform_role)
    except ValueError as exc:
        raise PermissionDeniedError("令牌中的角色无效") from exc

    user = CurrentUser(
        user_id=claims.user_id,
        external_id=claims.external_id,
        name=claims.name,
        platform_role=str(role),
    )
    context.set_actor(context.Actor(type="user", id=user.external_id, name=user.name))
    return user


def require_platform_roles(*roles: PlatformRole) -> Callable[..., CurrentUser]:
    def dependency(user: Annotated[CurrentUser, Depends(get_current_user)]) -> CurrentUser:
        ensure_platform_role(PlatformRole(user.platform_role), *roles)
        return user

    return dependency


CurrentUserDep = Annotated[CurrentUser, Depends(get_current_user)]
PlatformPolicyDep = Annotated[PlatformPolicy, Depends(get_platform_policy)]
SettingsDep = Annotated[Settings, Depends(get_settings_dep)]
