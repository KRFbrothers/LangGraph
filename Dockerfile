# Ek hi image: Render Free, Oracle Always Free ya Cloud Run, kahin bhi chalegi.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app

# root user se nahi chalana (security)
RUN useradd --create-home appuser
USER appuser

EXPOSE 8000
# Render PORT env var deta hai; local par 8000.
CMD uvicorn app.main:create_app --factory --host 0.0.0.0 --port ${PORT:-8000}
