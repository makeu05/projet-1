FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .
RUN groupadd -g 10001 vidp \
    && useradd -u 10001 -g vidp -m vidp \
    && mkdir -p /cloud_queue \
    && chown 10001:10001 /cloud_queue
USER 10001:10001
EXPOSE 8000
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
