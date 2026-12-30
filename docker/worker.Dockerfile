# 与 API 使用同一运行环境。单独构建时先构建 API 镜像并传入 API_IMAGE。
ARG API_IMAGE=eda-api:local
FROM ${API_IMAGE}
CMD ["python", "-m", "services.worker"]
