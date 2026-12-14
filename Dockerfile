FROM python:3.12-slim AS builder
WORKDIR /build
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 RUNBOOK_DIR=/app/runbooks DB_PATH=/data/copilot.db
# Patch OS packages and drop pip/setuptools from the runtime image (not needed at runtime;
# their vendored libraries are a common source of CVEs).
RUN apt-get update && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip uninstall -y pip setuptools wheel 2>/dev/null || true
RUN useradd --uid 10001 --no-create-home app && mkdir /data && chown 10001 /data
WORKDIR /app
COPY --from=builder /install /usr/local
COPY app ./app
COPY runbooks ./runbooks
USER 10001
EXPOSE 8080
VOLUME /data
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
