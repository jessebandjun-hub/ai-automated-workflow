"""测试环境默认配置。必须在导入应用之前生效。"""

from __future__ import annotations

import os

os.environ.setdefault("EDA_ENV", "local")
os.environ.setdefault("EDA_JWT_SECRET", "test-secret-0123456789abcdef0123456789")
os.environ.setdefault("EDA_AUDIT_ENABLED", "false")
os.environ.setdefault("EDA_LOG_FORMAT", "console")
os.environ.setdefault("EDA_LOG_LEVEL", "WARNING")
