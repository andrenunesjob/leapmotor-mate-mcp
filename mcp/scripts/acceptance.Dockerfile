# Build-only dependencies, never installed in either Mate image.
FROM mcr.microsoft.com/playwright/python:v1.51.0-noble
RUN apt-get update \
    && apt-get install -y --no-install-recommends mosquitto mosquitto-clients \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip install --no-cache-dir playwright==1.51.0
USER pwuser
