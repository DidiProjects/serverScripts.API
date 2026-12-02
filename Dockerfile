FROM python:3.14-slim

LABEL org.opencontainers.image.source=https://github.com/DidiProjects/serverScripts.API

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --timeout 120 --retries 10 -r requirements.txt

COPY app ./app
# Migrations run from this image too, as the owner role at deploy (alembic upgrade head).
COPY alembic.ini ./
COPY alembic ./alembic

# The INFRA Compose runs it read-only with cap_drop ALL; nothing here needs root.
RUN useradd --system --uid 10001 --no-create-home scripts
USER scripts

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
