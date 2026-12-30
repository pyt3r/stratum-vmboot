#!/bin/bash
# Install pinned Docker, fetch the stratvm image, and install the guest wrapper.
# Run by Vagrant once. Later updates call the wrapper, not this file.
set -euo pipefail

DOCKER_VERSION=29.10.0
COMPOSE_VERSION=5.7.1

missing=()
if ! command -v curl >/dev/null 2>&1; then
  missing+=(curl)
fi
if [[ ! -s /etc/ssl/certs/ca-certificates.crt ]]; then
  missing+=(ca-certificates)
fi
if ! command -v rsync >/dev/null 2>&1; then
  missing+=(rsync)
fi
if ((${#missing[@]} > 0)); then
  apt-get update
  apt-get install -y --no-install-recommends "${missing[@]}"
fi

if ! command -v curl >/dev/null 2>&1 || ! command -v sha256sum >/dev/null 2>&1; then
  echo "The guest needs curl and sha256sum before Docker can be installed." >&2
  exit 1
fi

arch="$(uname -m)"
case "${arch}" in
  x86_64)
    docker_sha=7c1ebadc65c716cdc6d35fc78759ed0e4317debf43c21dd12f066f2006999def
    compose_asset=docker-compose-linux-x86_64
    compose_sha=af426722a8af5de812fcee30cc1c39f0639f5f723cbadefb25e5d4db054064cf
    ;;
  aarch64)
    docker_sha=6e5159e8b5615e0c0c2954a2a1a2a12bc65f5d9b603595dba24a10cb367408cd
    compose_asset=docker-compose-linux-aarch64
    compose_sha=f2f49f903240895fa764c0dca3a14548b754ad9426f6b609ccaf55ec5a3aa2a5
    ;;
  *)
    echo "Unsupported architecture ${arch}." >&2
    exit 1
    ;;
esac

docker_version_ok() {
  [[ -x /usr/local/bin/dockerd ]] || return 1
  /usr/local/bin/dockerd --version 2>/dev/null | grep -q "Docker version ${DOCKER_VERSION},"
}

compose_version_ok() {
  docker compose version 2>/dev/null | grep -q "v${COMPOSE_VERSION}"
}

if ! docker_version_ok || ! compose_version_ok; then
  tmp="$(mktemp -d /dev/shm/docker.XXXXXX)"
  trap 'rm -rf "${tmp}"' EXIT
  curl -fsSL -o "${tmp}/docker.tgz" \
    "https://download.docker.com/linux/static/stable/${arch}/docker-${DOCKER_VERSION}.tgz"
  echo "${docker_sha}  ${tmp}/docker.tgz" | sha256sum -c -
  tar -xzf "${tmp}/docker.tgz" -C /usr/local/bin --strip-components=1
  mkdir -p /usr/local/libexec/docker/cli-plugins
  curl -fsSL -o /usr/local/libexec/docker/cli-plugins/docker-compose \
    "https://github.com/docker/compose/releases/download/v${COMPOSE_VERSION}/${compose_asset}"
  echo "${compose_sha}  /usr/local/libexec/docker/cli-plugins/docker-compose" | sha256sum -c -
  chmod 755 /usr/local/libexec/docker/cli-plugins/docker-compose
  ln -sfn /usr/local/libexec/docker/cli-plugins/docker-compose /usr/local/bin/docker-compose
fi

mkdir -p /etc/docker
cat > /etc/docker/daemon.json <<'EOF'
{
  "features": {
    "containerd-snapshotter": false
  }
}
EOF

if [[ ! -f /etc/systemd/system/docker.service ]]; then
  cat > /etc/systemd/system/docker.service <<'EOF'
[Unit]
Description=Docker
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
Environment=PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
ExecStart=/usr/local/bin/dockerd
Restart=always
Delegate=yes
KillMode=process

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
fi

if ! getent group docker >/dev/null; then
  groupadd docker
fi
if id vagrant >/dev/null 2>&1; then
  usermod -aG docker vagrant
fi
systemctl enable --now docker

ready=0
for _ in $(seq 1 30); do
  if docker info >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 1
done
if [[ "${ready}" -ne 1 ]]; then
  echo "Docker did not open /var/run/docker.sock." >&2
  exit 1
fi

discover_generated() {
  local match
  for match in /opt/*-generated; do
    if [[ -d "${match}" ]]; then
      printf '%s\n' "${match}"
      return 0
    fi
  done
  return 1
}

if [[ -z "${STRATVM_GENERATED:-}" ]]; then
  STRATVM_GENERATED="$(discover_generated || true)"
fi
if [[ -z "${STRATVM_GENERATED:-}" ]]; then
  STRATVM_GENERATED=/opt/stratvm-generated
fi
slug="${STRATVM_GENERATED#/opt/}"
slug="${slug%-generated}"
STRATVM_WORK="${STRATVM_WORK:-/work/${slug}}"
STRATVM_SECRETS="${STRATVM_SECRETS:-/opt/${slug}-secrets}"
STRATVM_OVERLAY="${STRATVM_OVERLAY:-/opt/${slug}-overlay}"
STRATVM_GHCR_TOKEN="${STRATVM_GHCR_TOKEN:-/opt/${slug}-ghcr-token}"

mkdir -p "${STRATVM_GENERATED}" "${STRATVM_SECRETS}" /etc/komodo /root/.docker "${STRATVM_WORK}"

if [[ -z "${STRATVM_SOURCE:-}" || -z "${STRATVM_IMAGE:-}" ]]; then
  echo "STRATVM_SOURCE and STRATVM_IMAGE must be set by the Vagrant provisioner." >&2
  exit 1
fi

if [[ "${STRATVM_SOURCE}" == "mount" ]]; then
  docker build -t "${STRATVM_IMAGE}" /opt/stratvm-src
else
  if [[ "${STRATVM_SOURCE}" == "ghcr" && -s "${STRATVM_GHCR_TOKEN}" && -n "${GHCR_USER:-}" ]]; then
    tr -d '[:space:]' < "${STRATVM_GHCR_TOKEN}" \
      | docker login "${GHCR_DOMAIN}" -u "${GHCR_USER}" --password-stdin >/dev/null
  fi
  if ! docker pull "${STRATVM_IMAGE}"; then
    if [[ -z "${STRATVM_FALLBACK_IMAGE:-}" ]]; then
      echo "Could not pull ${STRATVM_IMAGE}." >&2
      exit 1
    fi
    echo "Falling back to ${STRATVM_FALLBACK_IMAGE}."
    docker pull "${STRATVM_FALLBACK_IMAGE}"
    docker tag "${STRATVM_FALLBACK_IMAGE}" "${STRATVM_IMAGE}"
  fi
fi

install_wrapper() {
  cat > /usr/local/bin/stratvm <<EOF
#!/bin/sh
set -eu
set -a
. ${STRATVM_GENERATED}/bootstrap.env
set +a
if [ -d ${STRATVM_OVERLAY} ] && [ -n "\$(ls -A ${STRATVM_OVERLAY} 2>/dev/null)" ]; then
  cp -a ${STRATVM_OVERLAY}/. ${STRATVM_WORK}/
fi
run() {
  exec docker run --rm -i \\
    -e STRATVM_IMAGE \\
    -e STRATVM_FALLBACK_IMAGE \\
    -e STRATVM_SOURCE \\
    -e GHCR_DOMAIN \\
    -e GHCR_USER \\
    -e STRATVM_WORK \\
    -e STRATVM_GENERATED \\
    -e STRATVM_SECRETS \\
    -e STRATVM_OVERLAY \\
    -e STRATVM_GHCR_TOKEN \\
    -e STRATVM_SLUG \\
    -e COMPOSE_PROJECT_NAME \\
    -v /var/run/docker.sock:/var/run/docker.sock \\
    -v ${STRATVM_WORK}:${STRATVM_WORK} \\
    -v ${STRATVM_GENERATED}:${STRATVM_GENERATED}:ro \\
    -v ${STRATVM_SECRETS}:${STRATVM_SECRETS} \\
    -v /etc/komodo:/etc/komodo \\
    -v /run:/run \\
    -v /root/.docker:/root/.docker \\
    -w ${STRATVM_WORK} \\
    "\$@"
}
if [ -f ${STRATVM_GHCR_TOKEN} ]; then
  run -v ${STRATVM_GHCR_TOKEN}:${STRATVM_GHCR_TOKEN}:ro "\$STRATVM_IMAGE" "\$@"
fi
run "\$STRATVM_IMAGE" "\$@"
EOF
  chmod 755 /usr/local/bin/stratvm
}

install_wrapper
