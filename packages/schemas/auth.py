"""认证相关模型。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    external_id: str = Field(min_length=1, max_length=128, description="钉钉 unionid / userid")
    name: str = Field(min_length=1, max_length=128)


class CurrentUser(BaseModel):
    user_id: str
    external_id: str
    name: str
    platform_role: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "Bearer"
    expires_in: int
    user: CurrentUser
