FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd -g 10001 vidp \
    && useradd -u 10001 -g vidp -m vidp \
    && mkdir -p /data/processed && chown 10001:10001 /data/processed
COPY yolov8n.onnx .
COPY worker.py .
USER 10001:10001
CMD ["python3", "-u", "worker.py"]
