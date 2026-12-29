FROM python:3.11-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app

WORKDIR /app

RUN groupadd --gid 1000 eda && useradd --uid 1000 --gid eda --create-home eda

COPY pyproject.toml README.md ./
COPY apps ./apps
COPY packages ./packages
COPY services ./services
COPY migrations ./migrations
COPY alembic.ini ./

RUN pip install --no-cache-dir .

USER eda
EXPOSE 8000

CMD ["uvicorn", "apps.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
