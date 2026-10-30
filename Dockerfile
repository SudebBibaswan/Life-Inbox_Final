FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LIFE_INBOX_ENV=beta \
    LIFE_INBOX_AUTH_MODE=password \
    LIFE_INBOX_ALLOW_DEV_LOGIN=0 \
    LIFE_INBOX_UPLOAD_DIR=/data/uploads

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Run as an unprivileged user; only the upload volume is writable.
RUN useradd --system --no-create-home --uid 10001 lifeinbox \
    && mkdir -p /data/uploads \
    && chown -R lifeinbox /data
USER lifeinbox

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).status == 200 else 1)"

CMD ["sh", "-c", "python -m alembic upgrade head && python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers"]
