FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LAB_DB_PATH=/var/lib/lab/lab.db

RUN groupadd -r -g 10001 labapp && useradd -r -u 10001 -g labapp -s /usr/sbin/nologin labapp \
    && mkdir -p /var/lib/lab && chown labapp:labapp /var/lib/lab

WORKDIR /app
COPY server.py seo_plugin.py seo_config.json schema.sql ./

USER labapp
EXPOSE 8000
CMD ["python3", "server.py"]
