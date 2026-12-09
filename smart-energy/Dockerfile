# Simulated smart plugs, publishing over MQTT.
FROM python:3.13-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY emulator ./emulator
COPY config ./config

ENTRYPOINT ["python", "-u", "-m", "emulator"]
CMD ["--mqtt", "mosquitto:1883", "--start", "now", "--backfill", "24h", "--speed", "1", "--quiet"]
