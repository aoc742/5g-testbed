FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    NTPF_CONFIG=/etc/ntpf/ntpf.yaml

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY services/ntpf/requirements.txt /app/services/ntpf/requirements.txt
RUN pip install --no-cache-dir -r /app/services/ntpf/requirements.txt

COPY services/ntpf /app/services/ntpf
COPY web/ntpf-ui /app/web/ntpf-ui
COPY configs/ntpf/ntpf.yaml /etc/ntpf/ntpf.yaml

RUN pip install --no-cache-dir --no-deps /app/services/ntpf \
    && mkdir -p /data

EXPOSE 8085

HEALTHCHECK --interval=5s --timeout=3s --retries=15 \
    CMD curl -fsS http://127.0.0.1:8085/healthz || exit 1

CMD ["python", "-m", "ntpf.main"]
