FROM python:3.12-slim AS builder
WORKDIR /build
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 RUNBOOK_DIR=/app/runbooks DB_PATH=/data/copilot.db
RUN useradd --uid 10001 --no-create-home app && mkdir /data && chown 10001 /data
WORKDIR /app
COPY --from=builder /install /usr/local
COPY app ./app
COPY runbooks ./runbooks
USER 10001
EXPOSE 8080
VOLUME /data
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
