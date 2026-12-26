# Meet bot (linux/amd64): a GKE StatefulSet (deploy/helm/miva, meetBot) or a GCE VM. Not for Cloud Run.
# Build from the repo root:  docker build --platform linux/amd64 -f apps/voice-agent/docker/meet-bot/Dockerfile .
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
      xvfb pulseaudio pulseaudio-utils x11vnc novnc websockify fonts-liberation wget gnupg ca-certificates \
 && wget -qO- https://dl.google.com/linux/linux_signing_key.pub | gpg --dearmor > /usr/share/keyrings/google.gpg \
 && echo "deb [arch=amd64 signed-by=/usr/share/keyrings/google.gpg] http://dl.google.com/linux/chrome/deb/ stable main" \
      > /etc/apt/sources.list.d/google-chrome.list \
 && apt-get update && apt-get install -y --no-install-recommends google-chrome-stable \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --user-group --no-create-home --home-dir /tmp miva # GKE runs it as this user
COPY --from=ghcr.io/astral-sh/uv:0.12.1 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
COPY libs ./libs
COPY apps/backend/pyproject.toml ./apps/backend/
COPY apps/mcp-server/pyproject.toml ./apps/mcp-server/
COPY sim/broadcast-simulator/pyproject.toml ./sim/broadcast-simulator/
COPY policies ./policies
COPY apps/voice-agent ./apps/voice-agent
RUN uv sync --frozen --package miva-voice-agent --no-dev
COPY apps/voice-agent/docker/meet-bot/entrypoint.sh /entrypoint.sh
ENV POLICY_DIR=/app/policies DISPLAY=:99 MEET__AUDIO_BACKEND=pulse MEET__VIEWPORT_WIDTH=1920 MEET__VIEWPORT_HEIGHT=1080 \
    MEET__CHROME_PROFILE_DIR=/data/chrome-profile LOGGING__DIR=/data/logs KEYFRAMES__STORE_DIR=/data/keyframes
VOLUME ["/data"]
# API (PORT, default 8030; 8080 on GKE) and noVNC
EXPOSE 8030 6080
ENTRYPOINT ["/entrypoint.sh"]
