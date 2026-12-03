# Multi-stage: `test` runs the suite against the exact runtime Python, `runtime`
# is the lean image compose builds by default (last stage wins).

FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=America/New_York

WORKDIR /srv

# Dependencies as their own layer so source edits don't reinstall the world.
RUN pip install --upgrade pip && pip install \
    "fastapi>=0.115.0" \
    "uvicorn[standard]>=0.32.0" \
    "sqlalchemy>=2.0.36" \
    "pydantic>=2.9.0" \
    "pydantic-settings>=2.6.0" \
    "jinja2>=3.1.4" \
    "httpx>=0.27.0" \
    "python-multipart>=0.0.12" \
    "smbprotocol>=1.14.0" \
    "Pillow>=10.4.0" \
    "mcp>=2.2,<3"

COPY pyproject.toml ./
COPY app ./app
# The optional demo-data loader (README: Try it with demo data). One file, no extra deps.
COPY tools/demo_seed.py ./tools/demo_seed.py


# --------------------------------------------------------------------- test
FROM base AS test
RUN pip install pytest
# node runs the editor's serializer against real render() output -- see
# tests/test_phase35_roundtrip.py. Test stage ONLY: the runtime image stays
# dependency-free, and the round-trip test skips itself where node is absent.
RUN apt-get update \
    && apt-get install -y --no-install-recommends nodejs \
    && rm -rf /var/lib/apt/lists/*
COPY tests ./tests
# The real-browser checks themselves can never RUN here (no browser in this
# image -- see tools/webkit/README.md), but their source is still worth
# having: slice 12H's board-drag regression was a bug in one of these
# scripts, not in the app, and the invariant that keeps it fixed (a drag
# paces its pointer moves past SortableJS's own 30ms mute) is a plain text
# assertion over this file that this image CAN gate on. Just the scripts --
# never tools/webkit/node_modules, which is 19MB of browser harness.
COPY tools/webkit/*.mjs ./tools/webkit/
ENV LIFEDASH_DB_PATH=/tmp/test.db
CMD ["pytest", "-v"]


# ------------------------------------------------------------------ runtime
FROM base AS runtime

# Non-root. /data is a mounted volume and must be writable by this uid.
RUN useradd --create-home --uid 1000 app \
    && mkdir -p /data \
    && chown -R app:app /srv /data
USER app

EXPOSE 8080

# Single worker on purpose: SQLite writes plus in-process caches make additional
# workers a liability, not a win, at this scale.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1"]
