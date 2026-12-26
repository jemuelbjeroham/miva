# Build from the repo root: docker build -f apps/voice-agent/Dockerfile .
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.12.1 /uv /usr/local/bin/uv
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
# people.yaml, permissions, tool access: the voice agent reads policies at startup (private *.local.* files are
# git-ignored and never reach the build context)
COPY policies ./policies
ENV POLICY_DIR=/app/policies
COPY apps/voice-agent ./apps/voice-agent
RUN uv sync --frozen --package miva-voice-agent --no-dev
ENV PORT=8080
CMD ["uv", "run", "--frozen", "--package", "miva-voice-agent", "uvicorn", "miva_voice.main:app", "--host", "0.0.0.0", "--port", "8080"]
