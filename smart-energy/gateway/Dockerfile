# Edge gateway service (runs on the Raspberry Pi next to the local broker).
# Build context is the project root: docker build -f gateway/Dockerfile .
FROM python:3.13-slim

WORKDIR /app
COPY requirements.txt .
COPY gateway/requirements.txt gateway/
RUN pip install --no-cache-dir -r gateway/requirements.txt

COPY gateway ./gateway
# The trained model and the code that builds its input; the scheduler and its tariff.
COPY forecasting ./forecasting
COPY scheduling ./scheduling
COPY config/scheduling.json ./config/

ENTRYPOINT ["python", "-u", "-m", "gateway"]
CMD ["--mqtt", "mosquitto:1883", "--history-file", "/data/quarter_hours.json"]
