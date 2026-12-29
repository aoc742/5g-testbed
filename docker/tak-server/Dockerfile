FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TAK_CERT_DIR=/data/certs

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    openssl \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir \
    "fastapi>=0.115.0,<1.0.0" \
    "uvicorn[standard]>=0.30.0,<1.0.0" \
    "python-multipart>=0.0.9,<1.0.0" \
    "httpx>=0.27.0,<1.0.0"

COPY services/tak-server/tak_server.py /app/tak_server.py

RUN mkdir -p /data/certs

EXPOSE 8087/tcp 8087/udp 8089/tcp 8080/tcp 8443/tcp

HEALTHCHECK --interval=5s --timeout=3s --retries=15 \
    CMD curl -fsS http://127.0.0.1:8080/healthz || exit 1

CMD ["python", "/app/tak_server.py"]
