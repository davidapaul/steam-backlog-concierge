FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8080

WORKDIR /app

# Create non-root runtime user
RUN groupadd --system appuser && useradd --system --gid appuser --create-home appuser

COPY pyproject.toml README.md ./
COPY steam_concierge ./steam_concierge

RUN pip install --upgrade pip && pip install . \
    && mkdir -p /app/data \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8080

# Cloud Run requires listening on the container's $PORT; locally prefer `make dev-ui` (127.0.0.1).
CMD ["sh", "-c", "adk api_server --host 0.0.0.0 --port ${PORT:-8080} ."]
