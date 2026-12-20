FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-default-groups --no-install-project
COPY shopbot ./shopbot
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
# Runs as root so it can write the history file to the /data volume on the NAS
# (Synology shares are owned by DSM users the container doesn't know about).
VOLUME /data
CMD ["python", "-m", "shopbot"]
