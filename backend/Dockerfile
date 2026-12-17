# syntax=docker/dockerfile:1
FROM python:3.11-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# Fonts with the rupee sign for generated PDFs; ClamAV client for upload scanning; Tesseract to
# read scanned pages on this machine (nothing scanned is sent to a model).
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-dejavu-core clamdscan tesseract-ocr tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml alembic.ini ./
COPY capcheck ./capcheck
RUN pip install --upgrade pip && pip install .

# Run as an unprivileged user.
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin capcheck \
    && mkdir /documents /audit && chown 10001 /documents /audit  # the volumes take this owner
USER 10001

EXPOSE 8000
CMD ["uvicorn", "capcheck.api.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
