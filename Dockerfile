FROM docker.io/library/node:24-alpine AS frontend-build

WORKDIR /app/frontend

COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend ./
# Force same-origin API paths when served by FastAPI.
RUN VITE_API_BASE_URL= npm run build

FROM docker.io/library/python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    FRONTEND_DIST_DIR=/app/frontend/dist \
    ENABLE_GOOGLE_SYNC_WORKER=true

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

COPY backend/pyproject.toml backend/
COPY backend/app backend/app
COPY backend/alembic backend/alembic
COPY backend/alembic.ini backend/
COPY backend/docker-entrypoint.sh backend/
COPY --from=frontend-build /app/frontend/dist /app/frontend/dist

RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir backend/ \
    && pip install --no-cache-dir alembic \
    && chmod +x /app/backend/docker-entrypoint.sh

WORKDIR /app/backend

EXPOSE 8000

ENTRYPOINT ["/app/backend/docker-entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
