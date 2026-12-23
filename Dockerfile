FROM python:3.12-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
COPY brands.json .
# Mount a persistent volume at /data. Conversations and idempotency records live there.
ENV DB_PATH=/data/ndr.db PYTHONUNBUFFERED=1
RUN useradd -m app && mkdir /data && chown app /data
USER app
EXPOSE 8000
# One worker on purpose: the rate limiter and conversation locks are in-process.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --proxy-headers --forwarded-allow-ips='*' --no-access-log"]
