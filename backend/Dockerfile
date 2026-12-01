FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HOME=/home/proofdesk

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
        libglib2.0-0 \
        libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system proofdesk \
    && useradd --system --create-home --home-dir /home/proofdesk --gid proofdesk proofdesk \
    && mkdir -p /var/lib/proofdesk/storage \
    && chown -R proofdesk:proofdesk /var/lib/proofdesk /home/proofdesk

COPY requirements.txt .
RUN pip install --upgrade pip && pip install -r requirements.txt \
    && mkdir -p /usr/local/lib/python3.12/site-packages/rapidocr/models \
    && chown -R proofdesk:proofdesk /usr/local/lib/python3.12/site-packages/rapidocr/models

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
COPY tests ./tests
COPY entrypoint.sh ./entrypoint.sh

RUN sed -i 's/\r$//' /app/entrypoint.sh && chmod +x /app/entrypoint.sh && chown -R proofdesk:proofdesk /app

USER proofdesk

EXPOSE 8000

ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
