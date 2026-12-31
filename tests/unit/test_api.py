from __future__ import annotations

from fastapi.testclient import TestClient

from apps.api.main import app
from packages.common.config import get_settings
from packages.common.security import TokenClaims, create_access_token

client = TestClient(app)


def token(role: str = "developer") -> str:
    return create_access_token(
        TokenClaims(
            user_id="11111111-1111-1111-1111-111111111111",
            external_id="ding_user_001",
            name="张三",
            platform_role=role,
        ),
        get_settings(),
    )


def auth_header(role: str = "developer") -> dict[str, str]:
    return {"Authorization": f"Bearer {token(role)}"}


def test_health() -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.headers["x-request-id"]


def test_request_id_is_propagated() -> None:
    response = client.get("/health", headers={"X-Request-Id": "req-fixed-001"})
    assert response.headers["x-request-id"] == "req-fixed-001"


def test_protected_route_requires_token() -> None:
    response = client.get("/api/v1/projects")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHORIZED"


def test_invalid_token_is_rejected() -> None:
    response = client.get("/api/v1/projects", headers={"Authorization": "Bearer not-a-token"})
    assert response.status_code == 401


def test_skeleton_route_returns_not_implemented() -> None:
    # 任务管理已实现（P2-1），仍属后续阶段的端点继续返回 501
    response = client.get("/api/v1/tasks/TASK-1001/test-results", headers=auth_header())
    assert response.status_code == 501
    body = response.json()["error"]
    assert body["code"] == "NOT_IMPLEMENTED"
    assert body["request_id"]


def test_models_endpoint_lists_catalog() -> None:
    response = client.get("/api/v1/models", headers=auth_header())
    assert response.status_code == 200
    models = response.json()
    assert models, "模型目录不应为空"
    # 当前仅启用内网 high 档模型，其余占位条目保持停用
    enabled = [model for model in models if model["enabled"]]
    assert [model["model_id"] for model in enabled] == ["openai/deepseek-v4-flash"]
    assert enabled[0]["tier"] == "high"
    assert enabled[0]["local"] is True


def test_current_user_endpoint() -> None:
    response = client.get("/api/v1/auth/me", headers=auth_header())
    assert response.status_code == 200
    assert response.json()["external_id"] == "ding_user_001"


def test_metrics_endpoint() -> None:
    client.get("/health")
    response = client.get("/metrics")
    assert response.status_code == 200
    assert "eda_http_requests_total" in response.text


def test_openapi_contains_route_groups() -> None:
    paths = client.get("/openapi.json").json()["paths"]
    for path in (
        "/api/v1/projects",
        "/api/v1/tasks",
        "/api/v1/approvals",
        "/api/v1/tasks/{task_id}/deploy",
        "/api/v1/webhooks/dingtalk/messages",
    ):
        assert path in paths
