FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN pip install --no-cache-dir "httpx>=0.27.0,<1.0.0" "websockets>=12.0,<15.0"

COPY services/ntpf-tak-bridge/ntpf_tak_bridge.py /app/ntpf_tak_bridge.py

CMD ["python", "/app/ntpf_tak_bridge.py"]
