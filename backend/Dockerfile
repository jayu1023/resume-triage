FROM python:3.12-slim AS app

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1

# OCR runs here, not in a vision API: a scan shows the name and photo.
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /srv
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY app/ ./app/

RUN useradd --uid 10001 triage
USER triage

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

# Tests and evaluation only. Not part of the running app.
FROM app AS eval
USER root
COPY requirements-dev.txt pytest.ini ./
RUN pip install -r requirements-dev.txt
COPY evals/ ./evals/
COPY tests/ ./tests/
USER triage
CMD ["python", "-m", "evals.run"]
