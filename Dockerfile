FROM python:3.12-slim

# System dependencies required for Discord voice (ffmpeg + libopus)
RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg libopus0 ca-certificates && \
    rm -rf /var/lib/apt/lists/*

# Install uv
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/

WORKDIR /app

# Install Python dependencies first for better layer caching
COPY pyproject.toml uv.lock* README.md ./
COPY src ./src
RUN uv sync --no-dev

COPY main.py ./

CMD ["uv", "run", "--no-sync", "python", "main.py"]
