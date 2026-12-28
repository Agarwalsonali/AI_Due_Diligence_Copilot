FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .

RUN pip install --no-cache-dir --default-timeout=300 --retries=5 -r requirements.txt

COPY app ./app

ENV MODEL_CACHE_DIR=/app/models/fastembed
RUN adduser --disabled-password --gecos "" --uid 10001 appuser && \
    mkdir -p /app/models/fastembed /app/data/uploads && \
    chown -R appuser:appuser /app/models /app/data

EXPOSE 8000

USER appuser
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips=\"${FORWARDED_ALLOW_IPS:-127.0.0.1}\""]