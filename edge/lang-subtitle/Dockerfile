FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && python3 -c "from faster_whisper import WhisperModel; WhisperModel('tiny', device='cpu', compute_type='int8')" \
    && mv /root/.cache/huggingface /opt/hf_cache \
    && chmod -R a+rX /opt/hf_cache \
    && groupadd -g 10001 vidp \
    && useradd -u 10001 -g vidp -m vidp \
    && mkdir -p /data/processed && chown 10001:10001 /data/processed
ENV HF_HOME=/opt/hf_cache XDG_CACHE_HOME=/tmp/cache
COPY worker.py .
USER 10001:10001
CMD ["python3", "-u", "worker.py"]
