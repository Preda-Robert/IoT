# Simulated smart plugs, publishing over MQTT.
FROM python:3.13-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY emulator ./emulator
COPY config ./config

ENTRYPOINT ["python", "-u", "-m", "emulator"]
# 8 days of history first, so the gateway has the 7 days its forecaster needs right away;
# the simulated user follows 60 % of the gateway's schedule suggestions.
CMD ["--mqtt", "mosquitto:1883", "--start", "now", "--backfill", "8d", "--speed", "1", "--quiet", "--accept", "0.6"]
