FROM python:3.12-alpine
RUN apk update && apk upgrade --no-cache && apk add --no-cache ffmpeg \
    && addgroup -S -g 10001 vidp \
    && adduser -S -u 10001 -G vidp vidp \
    && mkdir -p /data/processed /cloud_queue && chown 10001:10001 /data/processed /cloud_queue
WORKDIR /app
COPY worker.py .
USER 10001:10001
CMD ["python3", "-u", "worker.py"]
