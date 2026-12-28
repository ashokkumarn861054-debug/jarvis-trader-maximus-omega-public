FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    JARVIS_ENV=production \
    JARVIS_HOST=0.0.0.0 \
    JARVIS_DATA_DIR=/app/data

# Tesseract reads the labels of uploaded chart pictures.
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --system --create-home --uid 10001 jarvis
WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .
RUN mkdir -p /app/data && chown -R jarvis /app/data

USER jarvis
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/api/v1/health' % os.environ.get('PORT', os.environ.get('JARVIS_PORT', '8000')), timeout=4)" || exit 1

# The schema is upgraded before the server starts. Hosts such as Render give the port in PORT.
CMD ["sh", "-c", "export JARVIS_PORT=\"${PORT:-${JARVIS_PORT:-8000}}\" && python -m scripts.migrate && exec python -m apps.api"]
