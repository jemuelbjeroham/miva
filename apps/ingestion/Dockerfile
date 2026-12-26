# Build from the repo root: docker build -f apps/ingestion/Dockerfile .
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.12.1 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
COPY libs ./libs
COPY apps/backend/pyproject.toml ./apps/backend/
COPY apps/mcp-server/pyproject.toml ./apps/mcp-server/
COPY apps/voice-agent/pyproject.toml ./apps/voice-agent/
COPY sim/broadcast-simulator/pyproject.toml ./sim/broadcast-simulator/
COPY apps/caller-agent/pyproject.toml ./apps/caller-agent/
COPY apps/phone-edge/pyproject.toml ./apps/phone-edge/
COPY apps/turn-service/pyproject.toml ./apps/turn-service/
COPY apps/ingestion ./apps/ingestion
# The backend's runbooks are seed documents too (make ingest-docs): data only, no backend code.
COPY apps/backend/miva_backend/rag/seed ./apps/backend/miva_backend/rag/seed
RUN uv sync --frozen --package miva-ingestion --no-dev
ENV PORT=8080 KNOWLEDGE__DOCS_ROOT=/app/apps/ingestion/seed/documents
CMD ["uv", "run", "--frozen", "--package", "miva-ingestion", "uvicorn", "miva_ingestion.main:app", "--host", "0.0.0.0", "--port", "8080"]
