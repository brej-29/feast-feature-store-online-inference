FROM python:3.11-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY feature_repo feature_repo
COPY freshness freshness
COPY pipelines pipelines
COPY services services
COPY frontend frontend
COPY models models
COPY demo demo
COPY results results
RUN useradd --create-home app && mkdir -p data && chown app data
USER app
EXPOSE 8000
CMD ["sh", "-c", "exec uvicorn services.api.app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
