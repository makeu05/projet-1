FROM python:3.12-alpine
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && addgroup -S -g 10001 vidp \
    && adduser -S -u 10001 -G vidp vidp
COPY sender.py .
USER 10001:10001
EXPOSE 9105
CMD ["python3", "-u", "sender.py"]
