"""访问令牌：签发与校验。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt

from packages.common.config import Settings, get_settings
from packages.common.errors import UnauthorizedError


@dataclass(frozen=True)
class TokenClaims:
    user_id: str
    external_id: str
    name: str
    platform_role: str


def create_access_token(claims: TokenClaims, settings: Settings | None = None) -> str:
    cfg = settings or get_settings()
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": claims.user_id,
        "external_id": claims.external_id,
        "name": claims.name,
        "role": claims.platform_role,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=cfg.jwt_expire_minutes)).timestamp()),
    }
    return jwt.encode(payload, cfg.jwt_secret, algorithm=cfg.jwt_algorithm)


def decode_access_token(token: str, settings: Settings | None = None) -> TokenClaims:
    cfg = settings or get_settings()
    try:
        payload = jwt.decode(token, cfg.jwt_secret, algorithms=[cfg.jwt_algorithm])
    except jwt.ExpiredSignatureError as exc:
        raise UnauthorizedError("令牌已过期") from exc
    except jwt.PyJWTError as exc:
        raise UnauthorizedError("令牌无效") from exc

    try:
        return TokenClaims(
            user_id=str(payload["sub"]),
            external_id=str(payload["external_id"]),
            name=str(payload["name"]),
            platform_role=str(payload["role"]),
        )
    except KeyError as exc:
        raise UnauthorizedError("令牌缺少必要字段") from exc
