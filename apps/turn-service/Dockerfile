# Build from the repo root: docker build -f apps/turn-service/Dockerfile .
# miva-turn: Silero VAD + Smart Turn v3 (ONNX, CPU). The models are fetched here and checked against pinned SHA-256s:
# a changed file fails the build.
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
ADD --checksum=sha256:f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31 \
    https://raw.githubusercontent.com/snakers4/silero-vad/master/src/silero_vad/data/silero_vad.onnx /models/silero_vad.onnx
ADD --checksum=sha256:2bb026316b14a660486a75b1733cd3fbab8c2fd0314dc9af7be49f8cca967e4f \
    https://huggingface.co/pipecat-ai/smart-turn-v3/resolve/main/smart-turn-v3.2-cpu.onnx /models/smart-turn-v3.2-cpu.onnx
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
COPY apps/turn-service ./apps/turn-service
RUN uv sync --frozen --package miva-turn-service --no-dev
ENV PORT=8080 TURN__MODEL_DIR=/models
CMD ["/app/.venv/bin/python", "-m", "miva_turn"]
