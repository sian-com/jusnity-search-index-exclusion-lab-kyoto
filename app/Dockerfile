FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LAB_DB_PATH=/var/lib/lab/lab.db

RUN groupadd -r labapp && useradd -r -g labapp -s /usr/sbin/nologin labapp \
    && mkdir -p /var/lib/lab && chown labapp:labapp /var/lib/lab

WORKDIR /app
COPY server.py seo_plugin.py seo_config.json schema.sql ./

USER labapp
EXPOSE 8000
CMD ["python3", "server.py"]
