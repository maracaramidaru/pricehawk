# syntax=docker/dockerfile:1
#
# Three stages, one file:
#   base    - Python + the runtime dependencies + the application code (shared by the two below)
#   test    - base + pytest + the tests        ->  docker build --target test -t pricehawk-test .
#   runtime - base + a non-root user + the data folder. This is the image you actually run (last stage = default).
#
# The Python version is a build argument:  docker build --build-arg PYTHON_VERSION=3.13 .
ARG PYTHON_VERSION=3.14

FROM python:${PYTHON_VERSION}-slim AS base

# no .pyc files, unbuffered logs (so `docker logs` is live), no pip cache baked into the image
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Dependencies first, code second: Docker caches each step, so editing code does not reinstall packages.
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app


FROM base AS test

COPY requirements-dev.txt pytest.ini ./
RUN pip install -r requirements-dev.txt
COPY tests ./tests

CMD ["pytest"]


FROM base AS runtime

# Never run as root inside a container: a bug in the app would then own the whole container.
# /data is the only place the app writes (the SQLite file); it is created and handed to the app user
# BEFORE `VOLUME`, so a fresh volume inherits that ownership.
RUN groupadd --gid 10001 app \
 && useradd --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app \
 && mkdir /data \
 && chown app:app /data

ENV DATABASE_URL=sqlite:////data/pricehawk.db

USER app
VOLUME /data
EXPOSE 8000

# Healthy = GET /health answers 200 (it runs SELECT 1 against the database). Uses Python, so no curl is needed.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import os, sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('PORT', '8000'), timeout=3).status == 200 else 1)"]

# 0.0.0.0 = listen on every interface of the container; with 127.0.0.1 the published port would not be reachable.
# The port comes from $PORT (hosting platforms such as Render set it) and defaults to 8000 locally.
# `exec` makes uvicorn the main process, so it receives the stop signal and shuts down cleanly.
# ONE worker on purpose: rate limiter, WebSocket registry and event bus live in memory (see README, limitations).
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --no-access-log"]
