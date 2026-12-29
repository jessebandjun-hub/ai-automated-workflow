from __future__ import annotations

import time

import jwt
import pytest

from packages.common.config import Settings
from packages.common.errors import UnauthorizedError
from packages.common.security import TokenClaims, create_access_token, decode_access_token


def settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "env": "local",
        "jwt_secret": "unit-test-secret-0123456789-0123456789",
        "jwt_algorithm": "HS256",
        "jwt_expire_minutes": 60,
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def claims() -> TokenClaims:
    return TokenClaims(
        user_id="11111111-1111-1111-1111-111111111111",
        external_id="ding_user_001",
        name="张三",
        platform_role="developer",
    )


def test_token_roundtrip() -> None:
    cfg = settings()
    token = create_access_token(claims(), cfg)
    assert decode_access_token(token, cfg) == claims()


def test_expired_token_is_rejected() -> None:
    cfg = settings()
    token = create_access_token(claims(), cfg)
    payload = jwt.decode(token, cfg.jwt_secret, algorithms=[cfg.jwt_algorithm])
    payload["exp"] = int(time.time()) - 10
    expired = jwt.encode(payload, cfg.jwt_secret, algorithm=cfg.jwt_algorithm)
    with pytest.raises(UnauthorizedError):
        decode_access_token(expired, cfg)


def test_token_signed_with_other_secret_is_rejected() -> None:
    token = create_access_token(claims(), settings())
    with pytest.raises(UnauthorizedError):
        decode_access_token(token, settings(jwt_secret="another-secret-0123456789-0123456789"))


def test_token_missing_claims_is_rejected() -> None:
    cfg = settings()
    token = jwt.encode({"sub": "x"}, cfg.jwt_secret, algorithm=cfg.jwt_algorithm)
    with pytest.raises(UnauthorizedError):
        decode_access_token(token, cfg)


def test_prod_rejects_default_secret() -> None:
    with pytest.raises(ValueError):
        Settings(env="prod", jwt_secret="change-me-in-production-0000000000")  # type: ignore[call-arg]
