#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
python3 - "$@" <<'PY'
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

port = "3010"
for path in (Path("config/stack.env"), Path("config/stack.local.env")):
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            if key.strip() == "SYNC_API_PORT":
                port = value.strip().strip("'\"")
port = int(os.environ.get("SYNC_API_PORT") or port)
if len(sys.argv) == 3:
    endpoint, payload = "source-switch", {"kind": sys.argv[1], "name": sys.argv[2]}
elif os.environ.get("SUBSCRIPTION_URL"):
    endpoint, payload = "source-url-apply", {"url": os.environ["SUBSCRIPTION_URL"]}
else:
    endpoint, payload = "sync", {}

request = urllib.request.Request(
    f"http://127.0.0.1:{port}/{endpoint}", data=json.dumps(payload).encode(),
    headers={"Content-Type": "application/json"},
)
try:
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request) as response:
        data = json.load(response)["data"]
except urllib.error.HTTPError as exc:
    raise SystemExit(json.load(exc)["message"]) from exc
except urllib.error.URLError as exc:
    raise SystemExit(f"无法访问 mihomo-sync：{exc.reason}") from exc
print((data.get("sync") or data)["message"])
PY
