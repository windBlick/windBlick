FROM python:3.13-slim-bookworm AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never

COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-install-project

COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-editable

FROM debian:bookworm-slim AS renderer
ARG TARGETARCH
RUN test "$TARGETARCH" = amd64 \
  && apt-get update \
  && apt-get install -y --no-install-recommends xz-utils \
  && rm -rf /var/lib/apt/lists/*
ADD --checksum=sha256:dacb8264197a3f7fda6001285a5a506fc97ee943881261c2c3bd63c882f22e05 https://download.blender.org/release/Blender5.3/blender-5.3.0-linux-x64.tar.xz /tmp/blender.tar.xz
RUN mkdir -p /opt/blender \
  && tar -xJf /tmp/blender.tar.xz -C /opt/blender --strip-components=1 \
  && rm /tmp/blender.tar.xz
ADD --checksum=sha256:aa80ea785a12f91d8fae1c25a776800f22b137b2fb95318228b832aa3f399d31 https://tevy.dev/models/wind-turbine/v2/lod2.glb /opt/blender/turbine.glb
RUN chmod 644 /opt/blender/turbine.glb

FROM python:3.13-slim-bookworm
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
ENV WINDBLICK_BLENDER=/opt/blender/blender WINDBLICK_TURBINE_MODEL=/opt/blender/turbine.glb
RUN apt-get update \
  && apt-get install -y --no-install-recommends \
    libgl1 libgomp1 libsm6 libxcursor1 libxi6 libxinerama1 libxkbcommon0 libxrandr2 libxrender1 libxxf86vm1 \
  && rm -rf /var/lib/apt/lists/*
COPY --from=renderer /opt/blender /opt/blender
RUN /opt/blender/blender --version
COPY --from=build /app/.venv /app/.venv

USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s \
  CMD ["/app/.venv/bin/python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).close()"]
CMD ["/app/.venv/bin/uvicorn", "wind_turbine_visualization.main:app", "--host", "0.0.0.0", "--port", "8000"]
