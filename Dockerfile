FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
COPY sources.yaml ./sources.yaml

RUN pip install --upgrade pip && pip install .

RUN mkdir -p /data/repos /data/models

EXPOSE 8088

CMD ["uvicorn", "lab_memory.api:app", "--host", "0.0.0.0", "--port", "8088"]
