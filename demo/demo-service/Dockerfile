FROM python:3.12-slim
RUN pip install --no-cache-dir fastapi==0.115.6 uvicorn==0.32.1 prometheus-client==0.21.1
RUN useradd --uid 10001 --no-create-home app
WORKDIR /app
COPY app.py .
USER 10001
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
