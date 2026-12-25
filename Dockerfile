FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATABASE_PATH=/data/expenses_v1.db \
    APP_TIMEZONE=Europe/Bucharest

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --system --uid 10001 --no-create-home app \
    && install -d -o app -g app /data

COPY app.py auth_security.py createDB.py phone_push.py ./
COPY templates ./templates
COPY static ./static

USER app
VOLUME ["/data"]
EXPOSE 5002
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s \
  CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:5002/health', timeout=2).close()"]
CMD ["gunicorn", "--bind", "0.0.0.0:5002", "--workers", "1", "--threads", "4", "--preload", "app:initialize_app()"]
