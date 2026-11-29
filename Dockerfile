ARG PYTHON_IMAGE=python:3.12-slim

FROM ${PYTHON_IMAGE} AS pybuilder
ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential \
        cmake \
        ninja-build \
        libffi-dev \
        libssl-dev \
        zlib1g-dev \
        libjpeg-dev \
        libxml2-dev \
        libxslt1-dev \
        libgmp-dev \
        libmpfr-dev \
        libmpc-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY requirements.txt requirements.full.txt ./
RUN python -m pip install --no-cache-dir --prefix=/install -r requirements.full.txt

FROM golang:1.23-bookworm AS gobuilder
ARG TARGETARCH=amd64
ARG NUCLEI_VERSION=v3.3.7
ENV CGO_ENABLED=0 \
    GOOS=linux \
    GOARCH=${TARGETARCH}
RUN go install github.com/projectdiscovery/nuclei/v3/cmd/nuclei@${NUCLEI_VERSION} \
    || go install github.com/projectdiscovery/nuclei/v3/cmd/nuclei@latest

FROM debian:bookworm-slim AS radare2builder
ARG RADARE2_VERSION=5.9.8
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        git build-essential pkg-config ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN git clone --depth 1 --branch "${RADARE2_VERSION}" \
        https://github.com/radareorg/radare2.git /r2 \
    && cd /r2 \
    && ./configure --prefix=/usr/local \
    && make -j"$(nproc)" \
    && make install DESTDIR=/r2out

FROM ${PYTHON_IMAGE} AS runtime
ARG TARGETARCH=amd64

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8000 \
    DATA_DIR=/app/data \
    HOME=/app/data/home \
    XDG_CACHE_HOME=/app/data/cache \
    TOOLS_CONFIG=/app/tools.full.yaml \
    SANDBOX_BACKEND=local \
    GEM_HOME=/usr/local/bundle \
    GEM_PATH=/usr/local/bundle \
    PATH=/usr/local/bundle/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        tini \
        ca-certificates \
        file \
        binutils \
        gdb \
        gdb-multiarch \
        strace \
        ltrace \
        lsof \
        procps \
        iproute2 \
        net-tools \
        tcpdump \
        patchelf \
        curl \
        wget \
        nmap \
        netcat-openbsd \
        socat \
        dnsutils \
        openssl \
        git \
        jq \
        nodejs \
        npm \
        sqlmap \
        ffuf \
        gobuster \
        binwalk \
        foremost \
        exiftool \
        steghide \
        p7zip-full \
        unzip \
        tar \
        xxd \
        john \
        hashcat \
        ruby \
        wireguard-tools \
        libffi8 \
        libssl3 \
        zlib1g \
        libjpeg62-turbo \
        libxml2 \
        libxslt1.1 \
        libgmp10 \
        libmpfr6 \
        libmpc3 \
        libseccomp2 \
    && rm -rf /var/lib/apt/lists/*

# Ruby-based CTF tools. Build headers are removed in the same layer.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ruby-dev \
        build-essential \
        zlib1g-dev \
        libseccomp-dev \
    && gem install --no-document one_gadget seccomp-tools zsteg \
    && apt-get purge -y ruby-dev build-essential zlib1g-dev libseccomp-dev \
    && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/* /usr/local/bundle/cache /root/.gem

COPY --from=pybuilder /install /usr/local
COPY --from=gobuilder /go/bin/nuclei /usr/local/bin/nuclei
COPY --from=radare2builder /r2out/usr/local /usr/local

WORKDIR /app
COPY app ./app
COPY tools.yaml tools.full.yaml ./
COPY scripts ./scripts
COPY docker ./docker
COPY .env.example ./

RUN useradd --uid 10001 --create-home --home-dir /home/agent --shell /bin/bash agent \
    && mkdir -p /app/data/home /app/data/cache /app/data/evidence /app/data/workspaces /app/data/logs /app/data/run /app/data/attachments \
    && chown -R agent:agent /app/data /home/agent \
    && chmod +x /app/docker/entrypoint.sh /app/scripts/arena_session.sh /app/scripts/arena_solver.py

USER agent
EXPOSE 8000
VOLUME ["/app/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python3", "/app/docker/healthcheck.py"]

ENTRYPOINT ["/usr/bin/tini", "--", "/app/docker/entrypoint.sh"]
CMD ["endpoint"]