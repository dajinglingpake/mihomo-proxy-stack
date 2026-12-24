#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# Keep versions aligned with docker-compose.yml / README.md
default_from_compose() {
  local pattern="$1" fallback="$2" value=""
  value="$(sed -n "s/$pattern/\\1/p" "$ROOT/docker-compose.yml" | head -n 1 || true)"
  printf '%s' "${value:-$fallback}"
}

MIHOMO_VERSION="${MIHOMO_VERSION:-$(default_from_compose '.*metacubex\/mihomo:\(v[0-9.]*\).*' 'v1.19.34')}"
METACUBEXD_VERSION="${METACUBEXD_VERSION:-$(default_from_compose '.*METACUBEXD_VERSION:-\([^}]*\)}.*' '1.278.1')}"
CONFIG_HELPER_CACHE_BUST="${CONFIG_HELPER_CACHE_BUST:-$(default_from_compose '.*CONFIG_HELPER_CACHE_BUST:-\([^}]*\)}.*' 'v12781-device-access-pac')}"
SUBSTORE_IMAGE="${SUBSTORE_IMAGE:-$(default_from_compose '.*\(xream\/sub-store:[0-9.]*\).*' 'xream/sub-store:2.44.43')}"
PYTHON_EMBED_VERSION="${PYTHON_EMBED_VERSION:-3.12.10}"
NODE_WIN_VERSION="${NODE_WIN_VERSION:-22.14.0}"
REQUESTS_VERSION="${REQUESTS_VERSION:-2.34.2}"
TZDATA_VERSION="${TZDATA_VERSION:-2025.2}"
INCLUDE_GEO="${INCLUDE_GEO:-1}"

CACHE_DIR="${CACHE_DIR:-$ROOT/.build-cache}"
DIST_DIR="${DIST_DIR:-$ROOT/dist}"
PKG_NAME="MihomoStack-windows-amd64-${METACUBEXD_VERSION}"
STAGE_ROOT_NAME="MihomoStack"
STAGE_DIR="$DIST_DIR/$STAGE_ROOT_NAME"
ZIP_PATH="$DIST_DIR/${PKG_NAME}.zip"

require_cmd() {
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "Missing required command: $1" >&2
    exit 1
  fi
}

download_if_missing() {
  local dest="$1"
  shift
  if [ -s "$dest" ]; then
    echo "[cache] reuse $dest"
    return 0
  fi
  mkdir -p "$(dirname "$dest")"
  local tmp="${dest}.part"
  for url in "$@"; do
    echo "[download] $url"
    if curl -fsSL --retry 3 --retry-delay 2 --connect-timeout 15 --max-time 300 -o "$tmp" "$url"; then
      mv "$tmp" "$dest"
      return 0
    fi
    rm -f "$tmp"
  done
  echo "Failed to download $dest from all sources" >&2
  exit 1
}

require_cmd go
require_cmd curl
require_cmd unzip
require_cmd zip
require_cmd tar
require_cmd python3
require_cmd docker

mkdir -p "$CACHE_DIR" "$DIST_DIR"

echo "[1/7] Verifying MetaCubeXD archive..."
ARCHIVE="$ROOT/vendor/metacubexd/compressed-dist-v${METACUBEXD_VERSION}.tgz"
if [ ! -f "$ARCHIVE" ]; then
  echo "Missing MetaCubeXD archive: $ARCHIVE" >&2
  exit 1
fi

echo "[2/7] Downloading Windows binaries and runtimes (cached in .build-cache/)..."
MIHOMO_ZIP="$CACHE_DIR/mihomo-windows-amd64-${MIHOMO_VERSION}.zip"
PYTHON_ZIP="$CACHE_DIR/python-${PYTHON_EMBED_VERSION}-embed-amd64.zip"
NODE_ZIP="$CACHE_DIR/node-v${NODE_WIN_VERSION}-win-x64.zip"
WHEELS_DIR="$CACHE_DIR/py-wheels-${PYTHON_EMBED_VERSION}-req-${REQUESTS_VERSION}-tz-${TZDATA_VERSION}"

download_if_missing "$MIHOMO_ZIP" \
  "https://github.com/MetaCubeX/mihomo/releases/download/${MIHOMO_VERSION}/mihomo-windows-amd64-${MIHOMO_VERSION}.zip"

download_if_missing "$PYTHON_ZIP" \
  "https://www.python.org/ftp/python/${PYTHON_EMBED_VERSION}/python-${PYTHON_EMBED_VERSION}-embed-amd64.zip"

download_if_missing "$NODE_ZIP" \
  "https://nodejs.org/dist/v${NODE_WIN_VERSION}/node-v${NODE_WIN_VERSION}-win-x64.zip" \
  "https://npmmirror.com/mirrors/node/v${NODE_WIN_VERSION}/node-v${NODE_WIN_VERSION}-win-x64.zip"

if [ ! -d "$WHEELS_DIR" ] || [ -z "$(ls -A "$WHEELS_DIR" 2>/dev/null || true)" ]; then
  echo "[download] Python wheels for win_amd64 (requests==${REQUESTS_VERSION}, tzdata==${TZDATA_VERSION})..."
  rm -rf "$WHEELS_DIR"
  mkdir -p "$WHEELS_DIR"
  python3 -m pip download \
    --dest "$WHEELS_DIR" \
    --only-binary=:all: \
    --platform win_amd64 \
    --python-version 3.12 \
    --implementation cp \
    --abi cp312 \
    "requests==${REQUESTS_VERSION}" \
    "tzdata==${TZDATA_VERSION}"
fi

echo "[3/7] Preparing clean staging directory..."
rm -rf "$STAGE_DIR" "$ZIP_PATH"
mkdir -p \
  "$STAGE_DIR/bin/node" \
  "$STAGE_DIR/bin/python/Lib/site-packages" \
  "$STAGE_DIR/scripts" \
  "$STAGE_DIR/ui" \
  "$STAGE_DIR/sub-store" \
  "$STAGE_DIR/sub-store-data" \
  "$STAGE_DIR/config" \
  "$STAGE_DIR/logs"

echo "[4/7] Building MihomoStack.exe (windows/amd64 GUI + tray)..."
(
  cd "$ROOT/launcher"
  CGO_ENABLED=0 GOOS=windows GOARCH=amd64 go build \
    -trimpath \
    -ldflags="-s -w -H=windowsgui" \
    -o "$STAGE_DIR/MihomoStack.exe" .
)

echo "[5/7] Assembling runtime binaries, frontend, Sub-Store, and Python logic..."
# Mihomo binary
MIHOMO_TMP="$(mktemp -d)"
trap 'rm -rf "$MIHOMO_TMP"' EXIT
unzip -q -o "$MIHOMO_ZIP" -d "$MIHOMO_TMP"
MIHOMO_EXE="$(find "$MIHOMO_TMP" -maxdepth 2 -type f -name 'mihomo*.exe' | head -n 1)"
if [ -z "$MIHOMO_EXE" ]; then
  echo "Could not find mihomo*.exe in $MIHOMO_ZIP" >&2
  exit 1
fi
cp "$MIHOMO_EXE" "$STAGE_DIR/bin/mihomo.exe"
rm -rf "$MIHOMO_TMP"
trap - EXIT

# Portable Node.js (only node.exe + LICENSE to keep package lean)
NODE_TMP="$(mktemp -d)"
trap 'rm -rf "$NODE_TMP"' EXIT
unzip -q -o "$NODE_ZIP" -d "$NODE_TMP"
NODE_SUBDIR="$(find "$NODE_TMP" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
cp "$NODE_SUBDIR/node.exe" "$STAGE_DIR/bin/node/node.exe"
[ -f "$NODE_SUBDIR/LICENSE" ] && cp "$NODE_SUBDIR/LICENSE" "$STAGE_DIR/bin/node/LICENSE"
rm -rf "$NODE_TMP"
trap - EXIT

# Portable Python 3.12 embeddable + pure/win_amd64 wheels
unzip -q -o "$PYTHON_ZIP" -d "$STAGE_DIR/bin/python"
for whl in "$WHEELS_DIR"/*.whl; do
  unzip -q -o "$whl" -d "$STAGE_DIR/bin/python/Lib/site-packages"
done
# Enable site-packages and allow importing from stack root
PTH_FILE="$(find "$STAGE_DIR/bin/python" -maxdepth 1 -name 'python*._pth' | head -n 1)"
if [ -z "$PTH_FILE" ]; then
  echo "Could not find python*._pth in embeddable Python" >&2
  exit 1
fi
cat > "$PTH_FILE" <<'EOF'
python312.zip
.
Lib\site-packages
..\..
import site
EOF

# Shared core backend script
cp "$ROOT/scripts/auto_sync.py" "$STAGE_DIR/scripts/auto_sync.py"

# MetaCubeXD static UI + overrides + index patch (reuses Docker patch script)
tar -xzf "$ARCHIVE" -C "$STAGE_DIR/ui"
cp -a "$ROOT/ui-overrides/metacubexd/." "$STAGE_DIR/ui/"
METACUBEXD_INDEX_HTML="$STAGE_DIR/ui/index.html" \
  CONFIG_HELPER_CACHE_BUST="$CONFIG_HELPER_CACHE_BUST" \
  sh "$ROOT/scripts/patch-metacubexd-index.sh"
grep -q "appVersion:\"${METACUBEXD_VERSION}\"" "$STAGE_DIR/ui/index.html"
grep -q "config-helper.js?v=${CONFIG_HELPER_CACHE_BUST}" "$STAGE_DIR/ui/index.html"
grep -q "local-backend" "$STAGE_DIR/ui/index.html"

# Sub-Store backend bundle + frontend extracted from matching Docker image
echo "[5/7] Extracting Sub-Store from $SUBSTORE_IMAGE..."
docker image inspect "$SUBSTORE_IMAGE" >/dev/null 2>&1 || docker pull "$SUBSTORE_IMAGE"
SUBSTORE_CID="$(docker create "$SUBSTORE_IMAGE")"
cleanup_cid() {
  docker rm -f "$SUBSTORE_CID" >/dev/null 2>&1 || true
}
trap cleanup_cid EXIT
docker cp "$SUBSTORE_CID:/opt/app/sub-store.bundle.js" "$STAGE_DIR/sub-store/sub-store.bundle.js"
docker cp "$SUBSTORE_CID:/opt/app/frontend" "$STAGE_DIR/sub-store/frontend"
cleanup_cid
trap - EXIT

echo "[6/7] Writing clean portable configs and Geo data..."
# Portable baseline config defaults to loopback (no Windows Firewall prompt)
sed \
  -e "s/^allow-lan: .*/allow-lan: false/" \
  -e "s/^bind-address: .*/bind-address: '127.0.0.1'/" \
  -e "s/^external-controller: .*/external-controller: '127.0.0.1:19090'/" \
  "$ROOT/config/base.yaml" > "$STAGE_DIR/config/base.yaml"

cp "$ROOT/config/direct-rules.list" "$STAGE_DIR/config/direct-rules.list"

cat > "$STAGE_DIR/config/stack.env" <<'EOF'
# Mihomo Stack Windows 绿色便携版默认配置
# 如需覆盖，请复制或新建 config\stack.local.env 填写同名配置项

# 默认仅监听本机 127.0.0.1，避免弹出 Windows 防火墙提示。
# 如需手机或局域网设备访问面板/代理/PAC，可改为 0.0.0.0。
LISTEN_HOST="127.0.0.1"
PANEL_PORT="3001"
SUBSTORE_PORT="3002"
SUBSTORE_BACKEND_PORT="3012"
SYNC_API_PORT="3010"

CONTROLLER_ADDR="127.0.0.1:19090"
CONTROLLER_SECRET="123456"
MIHOMO_MIXED_PORT="7890"
MIHOMO_ALLOW_LAN="false"
MIHOMO_BIND_ADDRESS="127.0.0.1"
MIHOMO_DEFAULT_MODE="global"

SYNC_INTERVAL_SECONDS="300"
PING0_FALLBACK_SOURCE="ip-api"
PING0_MIN_INTERVAL_SECONDS="2"
PING0_AUTO_RETRY="1"
PING0_RETRY_COOLDOWN_SECONDS="20"
PING0_CACHE_TTL_SECONDS="21600"
EOF

if [ "$INCLUDE_GEO" = "1" ]; then
  GEO_SPECS=(
    "Country.mmdb|https://fastly.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@release/country.mmdb"
    "geoip.metadb|https://fastly.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@release/geoip.metadb"
    "GeoSite.dat|https://fastly.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@release/geosite.dat"
  )
  for spec in "${GEO_SPECS[@]}"; do
    fname="${spec%%|*}"
    url="${spec#*|}"
    if [ -s "$ROOT/config/$fname" ]; then
      cp "$ROOT/config/$fname" "$STAGE_DIR/config/$fname"
    else
      cached_geo="$CACHE_DIR/$fname"
      download_if_missing "$cached_geo" "$url"
      cp "$cached_geo" "$STAGE_DIR/config/$fname"
    fi
  done
fi

cat > "$STAGE_DIR/使用说明.txt" <<'EOF'
Mihomo Stack Windows 绿色便携版
================================

一、快速启动
1. 请先将压缩包完整解压到一个不包含特殊字符的本地目录（例如 D:\MihomoStack），不要直接在压缩软件里双击运行。
2. 双击运行 MihomoStack.exe。
3. 程序无黑色控制台窗口，会在右下角系统托盘显示绿色图标，并自动打开浏览器访问管理面板：
   http://127.0.0.1:3001
4. 首次打开后，进入左侧「订阅」页面填写订阅链接，点击「下载并应用」即可使用。

二、系统代理与端口
- 管理面板：http://127.0.0.1:3001
- 混合代理端口（HTTP/SOCKS5）：127.0.0.1:7890
- 默认仅监听本机 127.0.0.1，避免弹出 Windows 防火墙提示。
  如需手机或局域网设备接入，可在 config\stack.local.env 中添加：
    LISTEN_HOST="0.0.0.0"
    MIHOMO_ALLOW_LAN="true"
    MIHOMO_BIND_ADDRESS="*"
    CONTROLLER_ADDR="0.0.0.0:19090"
  然后右键托盘图标选择「重启全部服务」。

三、托盘菜单
- 左键点击 / 双击图标：打开管理面板
- 右键图标：打开管理面板、打开配置目录、打开日志目录、重启全部服务、退出 Mihomo Stack
- 退出时会自动清理全部子进程（mihomo.exe / node.exe / python.exe），不会残留后台进程。

四、常见问题
- 如无法启动或端口被占用，请查看 logs\ 目录下的 launcher.log / mihomo.log / sub-store.log / mihomo-sync.log。
- 若之前在浏览器中运行过其他代理软件，请先关闭或修改 config\stack.local.env 中的端口。
- 升级或迁移时，保留 config\stack.local.env、config\proxy-group-overrides.local.json 和 sub-store-data\ 即可保留个人配置。
EOF

echo "[7/7] Auditing package contents and creating zip..."
# Safety check: ensure no private local configs, runtime caches, or .env leaked in
FORBIDDEN="$(find "$STAGE_DIR" \( -name '*.local.*' -o -name '.env' -o -name '.ping0-*' -o -name '.debug-*' -o -name 'generated.yaml' -o -name 'cache.db' \) -print)"
if [ -n "$FORBIDDEN" ]; then
  echo "ERROR: forbidden local/runtime files found in package:" >&2
  echo "$FORBIDDEN" >&2
  exit 1
fi

(
  cd "$DIST_DIR"
  zip -rq -9 "$ZIP_PATH" "$STAGE_ROOT_NAME"
)

echo "Done!"
echo "  Directory: $STAGE_DIR ($(du -sh "$STAGE_DIR" | awk '{print $1}'))"
echo "  Archive:   $ZIP_PATH ($(du -sh "$ZIP_PATH" | awk '{print $1}'))"
