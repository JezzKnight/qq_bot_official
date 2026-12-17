FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH=/app/.venv/bin:$PATH

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates ffmpeg tzdata \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 1000 --create-home qqbot

ARG UV_INSTALL_INDEX_URL=https://pypi.org/simple
RUN python -m pip install --disable-pip-version-check --no-cache-dir \
    --only-binary=:all: --index-url "$UV_INSTALL_INDEX_URL" 'uv==0.13.1'

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv export --locked --no-dev --no-emit-project > /tmp/qqbot-requirements.txt \
 && uv venv \
 && uv pip sync --require-hashes --default-index "$UV_INSTALL_INDEX_URL" /tmp/qqbot-requirements.txt \
 && rm /tmp/qqbot-requirements.txt

COPY bot.py ./
COPY config ./config
COPY prompts ./prompts
COPY qq_bot ./qq_bot
RUN install -d -o qqbot -g qqbot /app/data /app/logs

USER qqbot
CMD ["python", "bot.py"]
