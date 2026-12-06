FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DATA_DIR=/data PORT=8484 TZ=UTC
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY hindsight ./hindsight
ARG BUILD=""
ENV HINDSIGHT_BUILD=$BUILD
RUN useradd -u 1000 -m hindsight && mkdir -p /data && chown hindsight /data
USER hindsight
VOLUME /data
EXPOSE 8484
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request,os;urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/healthz')"
CMD ["python", "-m", "hindsight", "serve"]
