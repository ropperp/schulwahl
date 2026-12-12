FROM python:3.15-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    WEB_CONCURRENCY=2

WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

RUN useradd --system --uid 10001 appuser
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"

# Access-Log aus: Wahlcodes stehen in den QR-Links und sollen nicht in Logs landen.
# Anzahl der Prozesse über WEB_CONCURRENCY (docker-compose.yml / .env) - Shell-Form statt JSON-Array,
# damit ${WEB_CONCURRENCY} hier tatsächlich expandiert wird (ein JSON-Array-CMD ersetzt keine Variablen).
CMD uvicorn app.main:app --host 0.0.0.0 --port 8000 --no-access-log --no-server-header --timeout-keep-alive 20 --workers "${WEB_CONCURRENCY}"
