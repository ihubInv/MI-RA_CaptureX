# API, worker and poller share this image (modular monolith, spec section 4).
FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg iputils-ping libglib2.0-0 \
        libpango-1.0-0 libpangoft2-1.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app/backend
COPY backend/pyproject.toml ./
COPY backend/vrcs ./vrcs
RUN pip install --no-cache-dir ".[postgres,worker,pdf]"
COPY backend/alembic.ini ./
COPY backend/migrations ./migrations
COPY config /app/config

ENV VRCS_CONFIG_DIR=/app/config \
    VRCS_DATA_ROOT=/data \
    PYTHONUNBUFFERED=1
VOLUME ["/data"]
EXPOSE 8000
CMD ["uvicorn", "vrcs.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
