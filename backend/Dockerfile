# NetOrbit backend image. One image runs every backend role; the command
# picks which: api (default), poller, compliance, syslog, or any program.
# aiosnmp ships no wheel for this platform and builds with Rust, so wheels are
# compiled here and only the results are copied into the runtime image.
FROM python:3.12-slim-bookworm AS wheels
RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential curl ca-certificates \
 && rm -rf /var/lib/apt/lists/*
RUN curl -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal
ENV PATH=/root/.cargo/bin:$PATH
COPY requirements.txt .
RUN pip wheel --no-cache-dir -r requirements.txt -w /wheels

FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# iputils-ping: reachability checks and discovery.
# traceroute: the Trace route action on the network map.
# snmp: net-snmp command-line tools, used for troubleshooting from inside the container.
# openssh-client: ssh-keygen and known_hosts handling for the SSH console.
# pango, harfbuzz and fonts: WeasyPrint, which renders PDF reports.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        iputils-ping traceroute snmp openssh-client tini \
        libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz0b libharfbuzz-subset0 \
        fonts-dejavu-core fontconfig \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN --mount=type=bind,from=wheels,source=/wheels,target=/wheels \
    pip install --no-index --find-links=/wheels -r requirements.txt

COPY . .
RUN chmod +x docker-entrypoint.sh \
 && mkdir -p storage audit_reports audit_anchors

EXPOSE 3010
ENTRYPOINT ["/usr/bin/tini", "--", "/app/docker-entrypoint.sh"]
CMD ["api"]
