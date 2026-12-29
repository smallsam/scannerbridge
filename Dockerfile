# syntax=docker/dockerfile:1
FROM caddy:2 AS caddy
FROM goacme/lego:v5 AS lego

FROM python:3.15-slim-trixie
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends ca-certificates iproute2 tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 scannerbridge && useradd --system --uid 10001 --gid 10001 --no-create-home --home-dir /data --shell /usr/sbin/nologin scannerbridge \
    && install -d -o scannerbridge -g scannerbridge -m 0700 /data
COPY --from=caddy /usr/bin/caddy /usr/local/bin/caddy
COPY --from=lego /lego /usr/local/bin/lego
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --no-compile --root-user-action=ignore -r requirements.txt
COPY LICENSE THIRD-PARTY.md ./
COPY entrypoint.sh /entrypoint.sh
COPY scannerbridge scannerbridge
# Caddy and lego keep what they need under /data as well
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DATA_DIR=/data HOME=/data XDG_DATA_HOME=/data/front XDG_CONFIG_HOME=/data/front
VOLUME /data
HEALTHCHECK --interval=60s --timeout=10s --start-period=20s CMD ["python", "-m", "scannerbridge", "health"]
ENTRYPOINT ["/entrypoint.sh"]
