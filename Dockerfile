FROM python:3.12-slim

# Docker CLI and compose plugin from Docker's apt repository; no daemon.
# curl is only needed to fetch the signing key and is purged afterwards.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && install -m 0755 -d /etc/apt/keyrings \
    && curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc \
    && chmod a+r /etc/apt/keyrings/docker.asc \
    && printf 'Types: deb\nURIs: https://download.docker.com/linux/debian\nSuites: %s\nComponents: stable\nArchitectures: %s\nSigned-By: /etc/apt/keyrings/docker.asc\n' \
        "$(. /etc/os-release && echo "$VERSION_CODENAME")" "$(dpkg --print-architecture)" \
        > /etc/apt/sources.list.d/docker.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends docker-ce-cli docker-compose-plugin \
    && apt-get purge -y --auto-remove curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/retina-gui

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY src/ src/
COPY static/ static/
COPY templates/ templates/
COPY LICENSE ./

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

LABEL org.opencontainers.image.source=https://github.com/offworldlabs/retina-gui

# Runs as root: the docker.sock group differs per host, and the other stack containers write the same data root as root.
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:${PORT:-80}/healthz', timeout=4)"

CMD ["python", "src/app.py"]
