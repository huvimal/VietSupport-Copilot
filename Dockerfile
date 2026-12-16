FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY support ./support
COPY api.py app.py ./
RUN useradd --create-home app && mkdir /data && chown app /data
USER app
ENV DATA_DIR=/data
VOLUME /data
EXPOSE 8503
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8503/health', timeout=4)"]
CMD ["uvicorn", "api:app", "--host", "0.0.0.0", "--port", "8503"]
