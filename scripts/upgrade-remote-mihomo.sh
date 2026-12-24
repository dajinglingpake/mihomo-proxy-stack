#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

CONFIG_FILE="${CONFIG_FILE:-$ROOT/scripts/upgrade-remote-mihomo.local.env}"
if [ -f "$CONFIG_FILE" ]; then
  set -a
  . "$CONFIG_FILE"
  set +a
fi

REMOTE_HOST="${REMOTE_HOST:-}"
REMOTE_USER="${REMOTE_USER:-}"
REMOTE_PASS="${REMOTE_PASS:-}"
SUDO_PASS="${SUDO_PASS:-$REMOTE_PASS}"
REMOTE_DIR="${REMOTE_DIR:-/volume1/docker/mihomo}"
COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.yml}"
PORT="${PORT:-3001}"
REBUILD="${REBUILD:-1}"
PULL_TIMEOUT_SECONDS="${PULL_TIMEOUT_SECONDS:-}"
METACUBEXD_VERSION="${METACUBEXD_VERSION:-1.281.1}"

default_cache_bust() {
  local value
  value="$(sed -n 's/.*CONFIG_HELPER_CACHE_BUST: \${CONFIG_HELPER_CACHE_BUST:-\([^}]*\)}.*/\1/p' "${COMPOSE_FILE:-docker-compose.yml}" | head -n 1)"
  printf '%s' "${value:-v12811-device-access-pac}"
}

CONFIG_HELPER_CACHE_BUST="${CONFIG_HELPER_CACHE_BUST:-$(default_cache_bust)}"
MIHOMO_SYNC_VERSION="${MIHOMO_SYNC_VERSION:-local}"
METACUBEXD_IMAGE="mihomo-metacubexd:$METACUBEXD_VERSION"
MIHOMO_SYNC_IMAGE="mihomo-sync:$MIHOMO_SYNC_VERSION"
REMOTE_IMAGE_TAR="${REMOTE_IMAGE_TAR:-$REMOTE_DIR/.mihomo-project-images.tar}"
EXTERNAL_IMAGES=(
  "metacubex/mihomo:v1.19.35"
  "xream/sub-store:2.45.0"
  "nginx:1.31.11-alpine"
)

SSH_OPTIONS=(
  -o StrictHostKeyChecking=no
  -o UserKnownHostsFile=/dev/null
  -o LogLevel=ERROR
)

require_cmd() {
  local cmd="$1"
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "Missing required command: $cmd" >&2
    exit 1
  fi
}

require_var() {
  local name="$1"
  if [ -z "${!name:-}" ]; then
    echo "Missing required config: $name" >&2
    echo "Create $CONFIG_FILE from scripts/upgrade-remote-mihomo.local.env.example" >&2
    exit 1
  fi
}

shell_quote() {
  printf "'%s'" "$(printf "%s" "$1" | sed "s/'/'\\\\''/g")"
}

ssh_remote() {
  SSHPASS="$REMOTE_PASS" sshpass -e ssh "${SSH_OPTIONS[@]}" "$REMOTE_USER@$REMOTE_HOST" "$@"
}

sudo_remote() {
  local cmd="$1"
  ssh_remote "printf '%s\n' $(shell_quote "$SUDO_PASS") | sudo -S -p '' sh -lc $(shell_quote "PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:/var/packages/ContainerManager/target/usr/bin:\$PATH; $cmd")"
}

compose_remote() {
  local args="$1"
  sudo_remote "cd $(shell_quote "$REMOTE_DIR") && if docker compose version >/dev/null 2>&1; then docker compose -f $(shell_quote "$COMPOSE_FILE") $args; else docker-compose -f $(shell_quote "$COMPOSE_FILE") $args; fi"
}

remote_docker_arch() {
  sudo_remote "docker info --format '{{.Architecture}}'"
}

print_stack_status() {
  sudo_remote "cd $(shell_quote "$REMOTE_DIR") && if docker compose version >/dev/null 2>&1; then docker compose -f $(shell_quote "$COMPOSE_FILE") ps; else docker-compose -f $(shell_quote "$COMPOSE_FILE") ps; fi"
}

pull_external_images_local() {
  local pull_cmd=(docker compose pull mihomo sub-store proxy-portal)
  if [ -n "$PULL_TIMEOUT_SECONDS" ]; then
    pull_cmd=(timeout "$PULL_TIMEOUT_SECONDS" "${pull_cmd[@]}")
  fi
  "${pull_cmd[@]}" || {
    echo "Failed to pull external images locally. Deployment stopped to avoid publishing old images." >&2
    exit 1
  }
}

check_docker_arch() {
  local local_arch
  local remote_arch
  local_arch="$(docker info --format '{{.Architecture}}' | tr -d '\r')"
  remote_arch="$(remote_docker_arch | tr -d '\r')"
  if [ "$local_arch" != "$remote_arch" ]; then
    echo "Docker architecture mismatch: local=$local_arch remote=$remote_arch" >&2
    exit 1
  fi
}

build_project_images() {
  docker compose build --pull metacubexd mihomo-sync
}

load_images_remote() {
  docker save "$METACUBEXD_IMAGE" "$MIHOMO_SYNC_IMAGE" "${EXTERNAL_IMAGES[@]}" | ssh_remote "cat > $(shell_quote "$REMOTE_IMAGE_TAR")"
  sudo_remote "docker load -i $(shell_quote "$REMOTE_IMAGE_TAR") && rm -f $(shell_quote "$REMOTE_IMAGE_TAR")"
}

sync_project() {
  sudo_remote "mkdir -p $(shell_quote "$REMOTE_DIR") && uid=\$(id -u $(shell_quote "$REMOTE_USER")) && gid=\$(id -g $(shell_quote "$REMOTE_USER")) && chown -R \"\$uid:\$gid\" $(shell_quote "$REMOTE_DIR")"
  tar \
    --exclude './.git' \
    --exclude './.codex' \
    --exclude './dist' \
    --exclude './.build-cache' \
    --exclude './.debug-substore-*.js' \
    --exclude './metacubexd-gh-pages.zip' \
    --exclude './.ping0-profile' \
    --exclude './.ping0-cache.json' \
    --exclude './.ping0-cache.json.tmp' \
    --exclude './.ping0-exit-cache.json' \
    --exclude './.ping0-exit-cache.json.tmp' \
    --exclude './.env' \
    --exclude './.Trash-*' \
    --exclude './config/generated.yaml' \
    --exclude './config/cache.db' \
    --exclude './config/stack.env' \
    --exclude './config/*.tmp' \
    --exclude './config/providers' \
    --exclude './config/rules' \
    --exclude './logs' \
    --exclude '*/__pycache__' \
    --exclude './config/*.local.*' \
    --exclude './sub-store-data/*' \
    --exclude './scripts/upgrade-remote-mihomo.local.env' \
    -C "$ROOT" \
    -cf - . | ssh_remote "tar -C $(shell_quote "$REMOTE_DIR") -xmf -"
}

sync_panel_files() {
  local archive archive_arg status=0
  archive="$(ssh_remote 'mktemp /tmp/mihomo-panel.XXXXXX')"
  archive_arg="$(shell_quote "$archive")"
  local files=(ui-overrides/metacubexd/{config-helper,substore-helper}.js portal/substore-helper.js scripts/auto_sync.py Dockerfile.mihomo-sync nginx/default.conf)

  if tar -C "$ROOT" -cf - "${files[@]}" | ssh_remote "cat > $archive_arg"; then
    sudo_remote "cd $(shell_quote "$REMOTE_DIR") &&
      for file in ${files[*]}; do
        temp=\$(mktemp \"\$file.panel.XXXXXX\") || exit 1
        if cp -p \"\$file\" \"\$temp\" &&
            tar -xOf $archive_arg \"\$file\" > \"\$temp\" &&
            mv \"\$temp\" \"\$file\"; then
          :
        else
          rm -f \"\$temp\"
          exit 1
        fi
      done" || status=$?
  else
    status=$?
  fi
  ssh_remote "rm -f $archive_arg" || true
  return "$status"
}

upgrade_panel() {
  require_cmd sha256sum
  local helper_hash
  helper_hash="$(sha256sum ui-overrides/metacubexd/config-helper.js)"
  CONFIG_HELPER_CACHE_BUST="v${METACUBEXD_VERSION//./}-panel-${helper_hash:0:8}"
  echo "[panel 1/3] Syncing panel and detection code..."
  sync_panel_files
  echo "[panel 2/3] Building the remote panel image..."
  sudo_remote "cd $(shell_quote "$REMOTE_DIR") && docker build --pull=false -f Dockerfile.metacubexd \
    --build-arg $(shell_quote "METACUBEXD_VERSION=$METACUBEXD_VERSION") \
    --build-arg $(shell_quote "CONFIG_HELPER_CACHE_BUST=$CONFIG_HELPER_CACHE_BUST") \
    -t $(shell_quote "$METACUBEXD_IMAGE") ."
  echo "[panel 3/3] Updating the panel and detection service..."
  compose_remote "build mihomo-sync"
  compose_remote "up -d --no-deps --force-recreate --no-build metacubexd mihomo-sync"
  wait_for_panel
}

wait_for_panel() {
  for _ in $(seq 1 30); do
    if html="$(curl -fsS "http://$REMOTE_HOST:$PORT" 2>/dev/null)"; then
      printf "%s" "$html" | grep -q "appVersion:\"$METACUBEXD_VERSION\"" || {
        sleep 2
        continue
      }
      printf "%s" "$html" | grep -q "config-helper.js?v=$CONFIG_HELPER_CACHE_BUST" || {
        sleep 2
        continue
      }
      printf "%s" "$html" | grep -q "local-backend" || {
        sleep 2
        continue
      }
      print_stack_status
      echo "mihomo stack upgraded: http://$REMOTE_HOST:$PORT"
      exit 0
    fi
    sleep 2
  done

  echo "mihomo stack did not become reachable in time. Recent logs:" >&2
  sudo_remote "cd $(shell_quote "$REMOTE_DIR") && if docker compose version >/dev/null 2>&1; then docker compose -f $(shell_quote "$COMPOSE_FILE") logs --tail=120; else docker-compose -f $(shell_quote "$COMPOSE_FILE") logs --tail=120; fi" >&2 || true
  exit 1
}

MODE="${1:-upgrade}"
case "$MODE" in
  upgrade|panel) ;;
  status)
    require_cmd sshpass
    require_var REMOTE_HOST
    require_var REMOTE_USER
    require_var REMOTE_PASS
    require_var SUDO_PASS
    print_stack_status
    exit 0
    ;;
  *)
    echo "Usage: $0 [upgrade|panel|status]" >&2
    exit 1
    ;;
esac

require_cmd sshpass
require_cmd tar
require_cmd curl
require_var REMOTE_HOST
require_var REMOTE_USER
require_var REMOTE_PASS
require_var SUDO_PASS

if [ "$MODE" = panel ]; then
  upgrade_panel
fi

echo "[1/6] Checking local tools..."
require_cmd docker
if [ -n "$PULL_TIMEOUT_SECONDS" ]; then
  require_cmd timeout
fi

echo "[2/6] Checking remote Docker..."
ssh_remote "test -d $(shell_quote "$REMOTE_DIR") || true"
sudo_remote "command -v docker; docker --version; docker compose version 2>/dev/null || docker-compose version 2>/dev/null"
check_docker_arch

echo "[3/6] Pulling external images and building project images locally..."
pull_external_images_local
build_project_images

echo "[4/6] Syncing project files and images..."
sync_project
load_images_remote

echo "[5/6] Starting remote stack..."
compose_remote "up -d --force-recreate --no-build"

echo "[6/6] Waiting for panel..."
wait_for_panel
