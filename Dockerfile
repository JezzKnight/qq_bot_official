# syntax=docker/dockerfile:1.7
# 运行镜像：python 3.12 + uv 依赖 + ffmpeg（视频抽帧）+ 中文字体（速报图/名片）
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    TZ=Asia/Shanghai \
    PATH="/app/.venv/bin:$PATH"

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ffmpeg \
      fonts-noto-cjk \
      tzdata \
      ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# uv 只用来装依赖，运行时不经过它
COPY --from=ghcr.io/astral-sh/uv:0.5.11 /uv /uvx /usr/local/bin/

WORKDIR /app

# 先只拷依赖描述，命中缓存后每次改代码都不会重装依赖
COPY pyproject.toml uv.lock ./
COPY package ./package
RUN uv sync --frozen --no-dev

COPY . .

# 装完依赖后做一次导入自检，构建阶段就能暴露缺包
RUN python -c "import nonebot, qq_bot, huijiwiki; print('import ok')"

EXPOSE 8080
CMD ["python", "bot.py"]
