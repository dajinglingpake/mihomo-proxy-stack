#!/usr/bin/env bash
set -eu

# Docker 构建网络中的回环地址指向构建容器。只调整当前构建步骤的代理。
configure_proxy() {
    local key value gateway
    gateway=$(python - <<'PY'
import socket, struct
with open("/proc/net/route") as routes:
    for row in routes:
        fields = row.split()
        if fields[1] == "00000000" and fields[2] != "00000000":
            print(socket.inet_ntoa(struct.pack("<I", int(fields[2], 16))))
            break
PY
)
    for key in http_proxy https_proxy; do
        local upper=${key^^}
        value=${!key:-${!upper:-}}
        if [[ -n "$gateway" && "$value" =~ ^(https?://)(localhost|127\.0\.0\.1|\[::1\])(:[0-9]+/?)$ ]]; then
            value="${BASH_REMATCH[1]}$gateway${BASH_REMATCH[3]}"
            echo "[build] $key 回环地址已改用构建网关 $gateway"
        fi
        export "$key=$value" "$upper=$value"
    done
}

# 每个下载阶段独立重试，直连时不继承代理。相同源只尝试一次。
download() (
    local action=$1 source mode
    shift
    declare -A seen=()
    for source in "$@"; do
        [[ -n "$source" ]] || continue
        [[ -z "${seen[$source]:-}" ]] || continue
        seen[$source]=1
        for mode in proxy direct; do
            if [[ "$mode" == proxy && -z "$http_proxy$https_proxy" ]]; then continue; fi
            echo "[build] $action ($mode)"
            if (
                if [[ "$mode" == direct ]]; then
                    unset HTTP_PROXY HTTPS_PROXY http_proxy https_proxy ALL_PROXY all_proxy
                fi
                "$action" "$source"
            ); then return 0; fi
        done
    done
    echo "[build] $action 所有下载源均失败" >&2
    return 1
)

install_apt() {
    local file=/etc/apt/sources.list.d/debian.sources
    sed "s|http://deb.debian.org|${1%/}|g" /tmp/debian.sources > "$file" || return 1
    if [[ "$stage" == browser ]]; then
        playwright install-deps chromium
    else
        apt-get update && apt-get install -y --no-install-recommends \
            xvfb x11vnc novnc websockify fonts-noto-cjk fonts-liberation
    fi
}

install_python() {
    pip install --no-cache-dir --timeout 20 --retries 1 --index-url "$1" \
        requests==2.34.2 playwright==1.64.1
}

install_browser() {
    if [[ "$1" == official ]]; then unset PLAYWRIGHT_DOWNLOAD_HOST
    else export PLAYWRIGHT_DOWNLOAD_HOST="$1"; fi
    playwright install chromium --no-shell && compgen -G '/ms-playwright/chromium-*' >/dev/null
}

stage=$1
configure_proxy
if [[ "$stage" == browser ]]; then
    download install_python "${PIP_INDEX_URL:-}" https://pypi.org/simple https://pypi.tuna.tsinghua.edu.cn/simple
fi
printf '%s\n' 'Acquire::Retries "1";' 'Acquire::http::Timeout "15";' \
    'Acquire::https::Timeout "15";' 'APT::Update::Error-Mode "any";' > /etc/apt/apt.conf.d/90build
cp /etc/apt/sources.list.d/debian.sources /tmp/debian.sources
download install_apt "${DEBIAN_MIRROR:-}" https://mirrors.ustc.edu.cn https://mirrors.aliyun.com https://deb.debian.org
mv /tmp/debian.sources /etc/apt/sources.list.d/debian.sources
rm -f /etc/apt/apt.conf.d/90build
rm -rf /var/lib/apt/lists/*

if [[ "$stage" == browser ]]; then
    download install_browser "${PLAYWRIGHT_DOWNLOAD_HOST:-}" https://cdn.npmmirror.com/binaries/playwright official
    echo "[build] 浏览器安装完成"
fi
