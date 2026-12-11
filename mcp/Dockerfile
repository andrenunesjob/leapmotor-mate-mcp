FROM python:3.12-slim
WORKDIR /app

COPY poller/requirements.txt /tmp/poller-req.txt
COPY web/requirements.txt /tmp/web-req.txt
COPY mcp/requirements.txt /tmp/mcp-req.txt
# D1 replaces only the web runtime's Uvicorn pin in this image. Fail if the
# upstream line moves rather than silently overriding a changed requirement.
RUN test "$(grep -Fxc 'uvicorn[standard]==0.30.0' /tmp/web-req.txt)" = '1' \
    && grep -Fxv 'uvicorn[standard]==0.30.0' /tmp/web-req.txt > /tmp/fork-web-req.txt \
    && pip install --no-cache-dir -r /tmp/poller-req.txt -r /tmp/fork-web-req.txt -r /tmp/mcp-req.txt \
    && python -m pip check

COPY certs/ /app/certs/
COPY poller/ /app/poller/
COPY web/ /app/web/
COPY mcp/src/ /app/mcp/src/
COPY mcp/supervisor.py /app/mcp/supervisor.py
COPY run.sh /run.sh
RUN chmod a+x /run.sh

ENV PYTHONUNBUFFERED=1 MATE_MCP_FORK=1 PYTHONPATH=/app/mcp/src
ENV DB_PATH=/data/leapmotor_mate.db CERT_DIR=/data/certs DATA_CERT_DIR=/data/certs
ARG MATE_RESEARCH=0
ENV MATE_RESEARCH=${MATE_RESEARCH}
EXPOSE 4000
VOLUME /data
HEALTHCHECK --interval=60s --timeout=10s --start-period=45s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:4000/healthz', timeout=8)" || exit 1
CMD ["/run.sh"]
