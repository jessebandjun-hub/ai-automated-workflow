"""共享请求/响应模型。"""

from packages.schemas.auth import CurrentUser, LoginRequest, TokenResponse
from packages.schemas.common import ErrorDetail, ErrorResponse, Page, PageParams

__all__ = [
    "CurrentUser",
    "ErrorDetail",
    "ErrorResponse",
    "LoginRequest",
    "Page",
    "PageParams",
    "TokenResponse",
]
