# Build from the repo root: docker build -f sim/broadcast-simulator/Dockerfile .
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
COPY libs ./libs
COPY apps/backend/pyproject.toml ./apps/backend/
COPY apps/mcp-server/pyproject.toml ./apps/mcp-server/
COPY apps/voice-agent/pyproject.toml ./apps/voice-agent/
COPY sim/broadcast-simulator/pyproject.toml ./sim/broadcast-simulator/
COPY apps/ingestion/pyproject.toml ./apps/ingestion/
COPY apps/caller-agent/pyproject.toml ./apps/caller-agent/
COPY apps/phone-edge/pyproject.toml ./apps/phone-edge/
COPY apps/turn-service/pyproject.toml ./apps/turn-service/
COPY sim/broadcast-simulator ./sim/broadcast-simulator
RUN uv sync --frozen --package miva-simulator --no-dev
ENV PORT=8080
CMD ["uv", "run", "--frozen", "--package", "miva-simulator", "uvicorn", "miva_simulator.main:app", "--host", "0.0.0.0", "--port", "8080"]
