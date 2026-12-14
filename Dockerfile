# QRMetrics server image. Only the running app is inside; users only ever get the web page.
FROM python:3.15-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

# system libraries for the optional decoders: ZBar (pyzbar) and libdmtx (pylibdmtx)
RUN apt-get update \
 && (apt-get install -y --no-install-recommends libzbar0t64 libdmtx0t64 \
     || apt-get install -y --no-install-recommends libzbar0 libdmtx0b) \
 && rm -rf /var/lib/apt/lists/*

COPY requirements-server.txt .
RUN pip install -r requirements-server.txt

COPY app.py barcode_bbox_tester.py quality.py security.py decoders.py ./
COPY templates ./templates
COPY static ./static

# run as an unprivileged user; saved runs and standards live on the mounted volume
RUN useradd --create-home --uid 1000 qrm && mkdir -p /app/.web_data && chown -R qrm /app/.web_data
USER qrm
VOLUME ["/app/.web_data"]

ENV QRMETRICS_HTTPS=1 QRMETRICS_TRUST_PROXY=1 QRMETRICS_RETENTION_DAYS=60
EXPOSE 8080
# One process on purpose: runs are kept in that process's memory. Threads handle parallel users.
CMD ["gunicorn", "--workers", "1", "--threads", "4", "--timeout", "180", "--bind", "0.0.0.0:8080", "app:app"]
