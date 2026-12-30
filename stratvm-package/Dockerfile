FROM docker:29.10.0-cli AS dockercli
FROM ghcr.io/astral-sh/uv:0.9.14 AS uvbin
FROM python:3.12.16-slim-bookworm

RUN apt-get update \
 && apt-get install -y --no-install-recommends openssh-client=1:9.2p1-2+deb12u10 \
 && rm -rf /var/lib/apt/lists/*

RUN mkdir -p /usr/local/libexec/docker/cli-plugins
COPY --from=dockercli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=dockercli /usr/local/libexec/docker/cli-plugins/docker-compose /usr/local/libexec/docker/cli-plugins/docker-compose

WORKDIR /opt/stratvm
COPY pyproject.toml README.rst LICENSE ./
COPY src ./src
RUN --mount=from=uvbin,source=/uv,target=/bin/uv \
    uv pip install --system --no-cache --no-deps .

ENTRYPOINT ["stratvm"]
