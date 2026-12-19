FROM python:3.13-slim
LABEL org.opencontainers.image.source="https://github.com/MiranoVerhoef/TallyDex"
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && mkdir /data && chown 10001:10001 /data
COPY service.py seed.json ./
USER 10001:10001
ENV PYTHONUNBUFFERED=1 DATA_DIR=/data
EXPOSE 8080
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health/live', timeout=3)"
CMD ["python", "service.py"]
