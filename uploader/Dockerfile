# Образ сервиса-загрузчика.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /service

COPY requirements.txt ./
RUN pip install -r requirements.txt

COPY uploader ./uploader

RUN useradd --create-home --uid 10001 uploader \
    && mkdir -p /data/generated \
    && chown -R uploader:uploader /service /data

USER uploader

EXPOSE 8080
VOLUME ["/data/generated"]

HEALTHCHECK --interval=15s --timeout=5s --start-period=15s --retries=5 \
    CMD python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=3).getcode() == 200 else 1)"

CMD ["uvicorn", "uploader.main:app", "--host", "0.0.0.0", "--port", "8080"]
