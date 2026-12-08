# Образ узла мини-IPFS.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /service

# Сначала зависимости — слой кэшируется и не пересобирается при правке кода.
COPY requirements.txt ./
RUN pip install -r requirements.txt

COPY ipfs_node ./ipfs_node

# Узел не должен работать от root.
RUN useradd --create-home --uid 10001 ipfs \
    && chown -R ipfs:ipfs /service
USER ipfs

EXPOSE 8000

# Проверка живости: /health отвечает и база доступна.
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
    CMD python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3).getcode() == 200 else 1)"

CMD ["uvicorn", "ipfs_node.main:app", "--host", "0.0.0.0", "--port", "8000"]
