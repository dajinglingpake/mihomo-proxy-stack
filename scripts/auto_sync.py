#!/usr/bin/env python3

from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
from email.message import Message
from email.utils import collapse_rfc2231_value
from graphlib import CycleError, TopologicalSorter
from html import unescape
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests
import yaml


BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = BASE_DIR / "config"
SUBSTORE_DATA_DIR = BASE_DIR / "sub-store-data"
SUBSTORE_FLOW_CACHE_FILE = SUBSTORE_DATA_DIR / "flow-cache.local.json"
RENDERED_CONFIG_CACHE_DIR = SUBSTORE_DATA_DIR / "rendered-config-cache"
STACK_ENV_FILE = CONFIG_DIR / "stack.env"
STACK_LOCAL_ENV_FILE = CONFIG_DIR / "stack.local.env"
BASE_CONFIG_FILE = CONFIG_DIR / "base.yaml"
GENERATED_CONFIG_FILE = CONFIG_DIR / "generated.yaml"
GEOIP_FILE = CONFIG_DIR / "geoip.metadb"
MMDB_FILE = CONFIG_DIR / "Country.mmdb"
GEOSITE_FILE = CONFIG_DIR / "GeoSite.dat"
CUSTOM_PROXY_GROUPS_FILE = CONFIG_DIR / "proxy-group-overrides.local.json"
DIRECT_RULES_FILE = CONFIG_DIR / "direct-rules.list"
GEOIP_URL = "https://fastly.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@release/geoip.metadb"
MMDB_URL = "https://fastly.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@release/country.mmdb"
GEOSITE_URL = "https://fastly.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@release/geosite.dat"
MIHOMO_CONFIG_PATH = os.environ.get("MIHOMO_CONFIG_PATH", "").strip() or str(GENERATED_CONFIG_FILE)
SYNC_API_PORT = int(os.environ.get("SYNC_API_PORT", "3010").strip() or "3010")
SYNC_BIND_HOST = os.environ.get("SYNC_BIND_HOST", "0.0.0.0").strip() or "0.0.0.0"
DEFAULT_SUBSTORE_BASE_URL = "http://127.0.0.1:3001/substore"
DEFAULT_SUBSTORE_INTERNAL_URL = "http://127.0.0.1:3002"
DEFAULT_MIHOMO_PROXY_HOST = "127.0.0.1"
DEFAULT_MIHOMO_PROXY_PORT = "7890"
PING0_IP_URL = "https://ipv4.ping0.cc/"
EXIT_TRACE_URL = "https://www.cloudflare.com/cdn-cgi/trace"
GOOGLE_TERMS_URL = "https://policies.google.com/terms?hl=zh-CN"
NET_COFFEE_LOOKUP_URL = "https://ip.net.coffee/api/ipv2/lookup"
# 指定 IP 查询页。⚠️ 结尾不能带斜杠：实测 https://ping0.cc/ip/8.8.8.8/ 会被 Cloudflare
# 打回 1357 字节的挑战页，而 https://ping0.cc/ip/8.8.8.8 返回的是 13 万字节的真实结果页。
PING0_LOOKUP_URL = "https://ping0.cc/ip"
# 首页按「访问者自己的出口 IP」服务端渲染真实数据，所以正常检测走首页。
# 目标出口被打成高风险时，再用 PING0_LOOKUP_URL 拼 /ip/{ip} 借别的出口查这个 IP。
PING0_HOME_URL = "https://ping0.cc/"
PING0_TIMEOUT_SECONDS = 20
# 被 Cloudflare 挡住时的备用数据源：免费公开接口，不弹验证码，能给出
# 机房/住宅（hosting）与代理出口（proxy）判定，只是没有 ping0 的风控百分比。
PING0_FALLBACK_URL = "http://ip-api.com/json/{ip}?fields=status,message,countryCode,country,regionName,city,as,asname,org,proxy,hosting,query"
DEFAULT_PING0_FALLBACK_SOURCE = "ip-api"
# 降级结果的缓存时间：比正常结果短得多，ping0 恢复后会自动换回真实风控值
PING0_DEGRADED_CACHE_TTL_SECONDS = 600
# 同一个出口 IP 的纯净度结果可以复用，少触发 Cloudflare
# 直连链路也要节流：密集请求会把整段出口打成高风险，之后连一次都过不去
DEFAULT_PING0_MIN_INTERVAL_SECONDS = 2.0
DEFAULT_PING0_AUTO_RETRY = 1
DEFAULT_PING0_RETRY_COOLDOWN_SECONDS = 20
DEFAULT_PING0_CACHE_TTL_SECONDS = 6 * 60 * 60
PING0_CACHE_VERSION = 1
PING0_EXIT_CACHE_VERSION = 1
GEOIP_PROVIDER_URLS = {
    "ip.sb": "https://api.ip.sb/geoip",
    "ipwho.is": "https://ipwho.is/",
    "ipapi.is": "https://api.ipapi.is/",
}
LATENCY_PROBE_URLS = {
    "google": "https://www.google.com/generate_204",
    "cloudflare": "https://www.cloudflare.com/cdn-cgi/trace",
    "github": "https://github.com/",
}
DEFAULT_SUBSTORE_PROCESS = [
    {
        "type": "Quick Setting Operator",
        "args": {
            "useless": "DISABLED",
            "udp": "DEFAULT",
            "scert": "DEFAULT",
            "tfo": "DEFAULT",
            "vmess aead": "DEFAULT",
        },
    }
]
try:
    LOCAL_TIMEZONE = ZoneInfo("Asia/Shanghai")
except ZoneInfoNotFoundError:
    LOCAL_TIMEZONE = timezone(timedelta(hours=8))
STATE: dict[str, object] = {
    "last_sync_at": None,
    "last_status": "idle",
    "last_error": None,
    "last_source_url": None,
    "sync_id": None,
    "sync_trigger": None,
    "operation_label": "同步订阅",
    "sync_started_at": None,
    "sync_elapsed_ms": None,
    "current_stage": None,
    "current_stage_label": None,
    "current_stage_detail": None,
    "current_stage_index": 0,
    "current_stage_total": 10,
    "current_stage_started_at": None,
    "current_stage_elapsed_ms": None,
    "stage_history": [],
    "stage_labels": [],
}
STATE_LOCK = threading.Lock()
SYNC_LOCK = threading.Lock()
PING0_ROUTE_LOCK = threading.Lock()
PING0_CACHE_LOCK = threading.Lock()
SYNC_STAGE_TOTAL = 10
CUSTOM_GROUP_TYPES = {"select", "url-test", "fallback"}
DEFAULT_CUSTOM_GROUP_HEALTH_URL = "https://chatgpt.com/cdn-cgi/trace"
DEFAULT_CUSTOM_GROUP_HEALTH_INTERVAL = 60
RESERVED_PROXY_GROUP_NAMES = {"GLOBAL", "DIRECT", "REJECT", "REJECT-DROP", "PASS", "PASS-RULE"}
SUBSCRIPTION_DISPLAY_NAME_PATTERN = re.compile(
    r"(?P<label>剩余流量|套餐到期)(?P<separator>[:：])[^,'\"\]\}\r\n]*"
)


def redact_sensitive(value: object) -> str:
    return re.sub(
        r"(?i)([?&](?:token|key|secret|auth|password)=)[^&\s\"'；,，)\]}]+",
        r"\1<redacted>",
        str(value),
    )


def log(message: str) -> None:
    print(f"[auto-sync] {redact_sensitive(message)}", flush=True)


def get_sync_operation_label(trigger: str) -> str:
    return {
        "api-import": "下载并应用",
        "api-switch-local": "切换订阅",
        "api-update-active": "更新当前订阅",
        "scheduled": "自动同步",
    }.get(trigger, "同步订阅")


def set_state(**kwargs: object) -> None:
    with STATE_LOCK:
        STATE.update(kwargs)


def get_state() -> dict[str, object]:
    with STATE_LOCK:
        return dict(STATE)


def append_stage_history(
    *,
    code: str,
    label: str,
    index: int,
    status: str,
    elapsed_ms: int,
    detail: object,
) -> None:
    with STATE_LOCK:
        history = list(STATE.get("stage_history") or [])
        history.append(
            {
                "code": code,
                "label": label,
                "index": index,
                "status": status,
                "elapsed_ms": elapsed_ms,
                "detail": detail,
            }
        )
        STATE["stage_history"] = history


@contextmanager
def sync_stage(sync_id: str, index: int, code: str, label: str):
    started = time.monotonic()
    metrics: dict[str, int] = {}
    set_state(
        current_stage=code,
        current_stage_label=label,
        current_stage_detail=None,
        current_stage_index=index,
        current_stage_total=SYNC_STAGE_TOTAL,
        current_stage_started_at=time.time(),
        current_stage_elapsed_ms=None,
    )
    log(f"同步 {sync_id} 阶段 {index}/{SYNC_STAGE_TOTAL} 开始: {label}")
    try:
        yield metrics
    except Exception as exc:
        elapsed_ms = round((time.monotonic() - started) * 1000)
        error = redact_sensitive(exc)
        set_state(current_stage_detail=error, current_stage_elapsed_ms=elapsed_ms)
        append_stage_history(
            code=code,
            label=label,
            index=index,
            status="error",
            elapsed_ms=elapsed_ms,
            detail=error,
        )
        log(f"同步 {sync_id} 阶段 {index}/{SYNC_STAGE_TOTAL} 失败: {label} elapsed_ms={elapsed_ms} error={error}")
        raise
    else:
        elapsed_ms = metrics.get("elapsed_ms", round((time.monotonic() - started) * 1000))
        metrics["elapsed_ms"] = elapsed_ms
        detail = get_state().get("current_stage_detail")
        set_state(current_stage_elapsed_ms=elapsed_ms)
        append_stage_history(
            code=code,
            label=label,
            index=index,
            status="done",
            elapsed_ms=elapsed_ms,
            detail=detail,
        )
        log(f"同步 {sync_id} 阶段 {index}/{SYNC_STAGE_TOTAL} 完成: {label} elapsed_ms={elapsed_ms}")


def set_sync_stage_detail(detail: str) -> None:
    set_state(current_stage_detail=detail)


def load_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] in "'\"" and value[-1] == value[0]:
            value = value[1:-1]
        values[key.strip()] = value
    return values


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False)
    temp = Path(tmp.name)
    try:
        with tmp:
            tmp.write(data)
            tmp.flush()
            if os.name == "posix" and path.exists():
                previous = path.stat()
                if os.geteuid() == 0:
                    os.fchown(tmp.fileno(), previous.st_uid, previous.st_gid)
                os.fchmod(tmp.fileno(), previous.st_mode & 0o777)
            os.fsync(tmp.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def env_bytes(values: dict[str, str]) -> bytes:
    merged = {**load_env_file(STACK_LOCAL_ENV_FILE), **values}
    if any("\n" in v or "\r" in v for v in merged.values()):
        raise ValueError("配置项不能包含换行")
    return "".join(f'{k}="{v}"\n' for k, v in sorted(merged.items())).encode()


def get_writable_env_file() -> Path:
    return STACK_LOCAL_ENV_FILE


def load_stack_env() -> dict[str, str]:
    env = load_env_file(STACK_ENV_FILE)
    local = load_env_file(STACK_LOCAL_ENV_FILE)
    env.update(local)
    # 面板提交的来源优先于旧进程环境。端口等部署参数仍由容器或启动器覆盖。
    # 只收已在文件里出现过的键和本项目前缀的键，避免把 PATH 之类无关变量混进来。
    for key, value in os.environ.items():
        if key in ("SUBSTORE_SOURCE_NAME", "SUBSTORE_SOURCE_KIND", "SUBSCRIPTION_URL") and key in local:
            continue
        if key == "SUBSCRIPTION_URL" or key in env or key.startswith(("PING0_", "MIHOMO_", "CONTROLLER_", "SUBSTORE_", "SYNC_")):
            env[key] = value
    return env


def save_stack_env(values: dict[str, str]) -> None:
    atomic_write(get_writable_env_file(), env_bytes(values))


def load_json_file(path: Path) -> dict:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


class ConfigLoader(getattr(yaml, "CSafeLoader", yaml.SafeLoader)):
    """Keep names such as ON, NO and dates as strings, as in Mihomo."""

    yaml_implicit_resolvers = {
        key: [(tag, pattern) for tag, pattern in entries if not tag.endswith((":bool", ":timestamp"))]
        for key, entries in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }

    def construct_mapping(self, node, deep=False):
        seen = set()
        for key, _ in node.value:
            if key.tag != "tag:yaml.org,2002:merge":
                if key.value in seen:
                    raise ValueError(f"YAML 第 {key.start_mark.line + 1} 行有重复键")
                seen.add(key.value)
        return super().construct_mapping(node, deep)


ConfigLoader.add_implicit_resolver("tag:yaml.org,2002:bool", re.compile(r"^(?:true|false)$", re.I), list("tTfF"))


def parse_config(content: bytes | str) -> dict:
    try:
        doc = yaml.load(content, Loader=ConfigLoader)
    except (yaml.YAMLError, TypeError, RecursionError) as exc:
        raise ValueError("订阅 YAML 解析失败") from exc
    if not isinstance(doc, dict):
        raise ValueError("订阅必须是 Clash/Mihomo YAML 配置")
    return doc


def dump_config(doc: dict) -> str:
    return yaml.dump(doc, Dumper=getattr(yaml, "CSafeDumper", yaml.SafeDumper),
                     allow_unicode=True, sort_keys=False, width=1000000)


def validate_config(doc: dict, *, nodes_only: bool = False) -> None:
    proxies = doc.get("proxies", [])
    providers = doc.get("proxy-providers", {})
    if not isinstance(proxies, list) or not isinstance(providers, dict) or not (proxies or providers):
        raise ValueError("订阅没有有效代理节点或代理提供器")
    if any(not isinstance(v, dict) or not v.get("type") for v in providers.values()):
        raise ValueError("代理提供器格式错误")
    groups = doc.get("proxy-groups", [])
    if not isinstance(groups, list):
        raise ValueError("策略组格式错误")
    names = set()
    for entry in proxies + groups:
        if not isinstance(entry, dict) or any(not isinstance(entry.get(k), str) or not entry[k].strip() for k in ("name", "type")):
            raise ValueError("节点或策略组缺少名称或类型")
        if entry["name"] in names:
            raise ValueError(f"重复的节点或策略组名称：{entry['name']}")
        names.add(entry["name"])
    if nodes_only and "proxy-groups" not in doc and "rules" not in doc:
        return
    if not groups:
        raise ValueError("订阅缺少策略组，请使用完整配置")
    rules = doc.get("rules")
    if not isinstance(rules, list) or not rules or not all(isinstance(r, str) and "," in r for r in rules):
        raise ValueError("订阅缺少有效规则，请使用完整配置")
    available = names | RESERVED_PROXY_GROUP_NAMES
    for rule in rules:
        if rule.upper().startswith("MATCH,") and rule.split(",")[1].strip() not in available:
            raise ValueError("最终规则引用不存在的节点或策略组")
    dependencies = TopologicalSorter()
    for group in groups:
        members = group.get("proxies", [])
        uses = group.get("use", [])
        if not isinstance(members, list) or not isinstance(uses, list):
            raise ValueError("策略组成员格式错误")
        if not (members or uses or any(group.get(k) for k in ("include-all", "include-all-proxies", "include-all-providers"))):
            raise ValueError(f"策略组 {group['name']} 为空")
        if any(not isinstance(p, str) or p not in available for p in members) or any(not isinstance(p, str) or p not in providers for p in uses):
            raise ValueError(f"策略组 {group['name']} 引用不存在的节点或提供器")
        dependencies.add(group["name"], *members)
    try:
        dependencies.prepare()
    except CycleError as exc:
        raise ValueError("策略组存在循环引用") from exc


def validate_rendered_config_snapshot(content: bytes) -> None:
    validate_config(parse_config(content))


def load_custom_proxy_groups() -> list[dict]:
    return load_json_file(CUSTOM_PROXY_GROUPS_FILE).get("groups", [])


def apply_groups(doc: dict, groups: list[dict]) -> None:
    native = doc.get("proxy-groups", [])
    available = {p["name"] for p in doc.get("proxies", []) + native} | RESERVED_PROXY_GROUP_NAMES
    selectors = {g["name"]: g for g in native if g["type"] == "select"}
    root = next((r.split(",")[1].strip() for r in reversed(doc.get("rules", []))
                 if r.upper().startswith("MATCH,")), "")
    added = []
    for group in groups:
        name = group["name"]
        if name in available:
            raise ValueError(f"自定义组 {name} 与订阅节点或策略组重名")
        members = [p for p in group["proxies"] if p in available]
        if not members:
            continue
        item = {k: group[k] for k in ("name", "type", "url", "interval") if k in group}
        item["proxies"] = members
        native.append(item)
        selector = selectors.get(group.get("sourceGroup")) or selectors.get(root)
        if selector and selector["name"] not in members:
            selector.setdefault("proxies", []).insert(0, name)
        added.append(name)
    if added:
        doc["x-stack-custom-groups"] = added


def without_overrides(text: str) -> dict:
    # Keep the underlying subscription when editing an already generated file.
    text = strip_direct_rules(text)
    doc = parse_config(text)
    previous = set(doc.pop("x-stack-custom-groups", []))
    if previous:
        doc["proxy-groups"] = [g for g in doc["proxy-groups"] if g["name"] not in previous]
        for group in doc["proxy-groups"]:
            if "proxies" in group:
                group["proxies"] = [p for p in group["proxies"] if p not in previous]
    return doc


def apply_custom_proxy_groups_to_text(text: str, groups: list[dict]) -> str:
    doc = without_overrides(text)
    validate_config(doc)
    apply_groups(doc, groups)
    return apply_direct_rules_to_text(dump_config(doc))


def validate_custom_proxy_group(payload: dict, *, existing_custom_names: set[str], native_names: set[str]) -> dict:
    name = str(payload.get("name") or "").strip()
    group_type = str(payload.get("type") or "fallback").strip()
    proxies = [str(item).strip() for item in payload.get("proxies") or [] if str(item).strip()]
    source_group = str(payload.get("sourceGroup") or "").strip()

    if not name:
        raise ValueError("策略组名称不能为空")
    if name in RESERVED_PROXY_GROUP_NAMES:
        raise ValueError(f"{name} 是保留名称")
    if name in native_names and name not in existing_custom_names:
        raise ValueError(f"{name} 已存在于订阅策略组，不能覆盖")
    if group_type not in CUSTOM_GROUP_TYPES:
        raise ValueError("策略组类型只能是 select、url-test 或 fallback")
    if not proxies:
        raise ValueError("至少选择一个节点")

    group = {
        "name": name,
        "type": group_type,
        "sourceGroup": source_group,
        "proxies": proxies,
    }
    if group_type in {"url-test", "fallback"}:
        group["url"] = str(payload.get("url") or DEFAULT_CUSTOM_GROUP_HEALTH_URL).strip()
        try:
            group["interval"] = max(60, int(payload.get("interval") or DEFAULT_CUSTOM_GROUP_HEALTH_INTERVAL))
        except (TypeError, ValueError):
            group["interval"] = DEFAULT_CUSTOM_GROUP_HEALTH_INTERVAL
    return group


def load_flow_cache() -> dict[str, dict]:
    data = load_json_file(SUBSTORE_FLOW_CACHE_FILE)
    return data if isinstance(data, dict) else {}


def save_flow_cache(cache: dict[str, dict]) -> None:
    atomic_write(SUBSTORE_FLOW_CACHE_FILE, json.dumps(cache, ensure_ascii=False).encode())


def cache_flow_result(name: str, payload: dict) -> None:
    now = int(time.time())
    cache = load_flow_cache()
    cache[name] = {
        "cached_at": now,
        "updated_at": now,
        "data": payload,
    }
    save_flow_cache(cache)


def mark_subscription_updated(name: str) -> None:
    """Record a successful fresh subscription fetch even without flow headers."""
    name = name.strip()
    if not name:
        return
    now = int(time.time())
    cache = load_flow_cache()
    entry = cache.get(name)
    if not isinstance(entry, dict):
        entry = {"data": {}}
    if not isinstance(entry.get("data"), dict):
        entry["data"] = {}
    entry["cached_at"] = now
    entry["updated_at"] = now
    cache[name] = entry
    save_flow_cache(cache)


def get_cached_flow_result(name: str) -> dict | None:
    cached = load_flow_cache().get(name)
    if not isinstance(cached, dict):
        return None
    data = cached.get("data")
    return data if isinstance(data, dict) else None


def get_cached_flow_overview() -> dict[str, dict]:
    payload: dict[str, dict] = {}
    for name, item in load_flow_cache().items():
        if not isinstance(item, dict):
            continue
        data = item.get("data")
        if isinstance(data, dict):
            cached_entry = dict(data)
            cached_at = item.get("cached_at")
            if isinstance(cached_at, int):
                cached_entry["cached_at"] = cached_at
            updated_at = item.get("updated_at")
            if isinstance(updated_at, int):
                cached_entry["updated_at"] = updated_at
            payload[name] = cached_entry
    return payload


def derive_source_display_name(source_url: str) -> str:
    host = urllib.parse.urlparse(source_url).hostname or "订阅链接"
    host = host.removeprefix("www.")
    return host


def extract_subscription_display_name(headers: Mapping[str, str]) -> str | None:
    content_disposition = headers.get("content-disposition", "")
    if content_disposition:
        message = Message()
        message["content-disposition"] = content_disposition
        filename = message.get_param("filename*", header="content-disposition")
        if filename is None:
            filename = message.get_param("filename", header="content-disposition")
        if isinstance(filename, tuple):
            filename = collapse_rfc2231_value(filename)
        if filename:
            if filename.lower().startswith("utf-8''"):
                filename = urllib.parse.unquote(filename[7:])
            filename = urllib.parse.unquote(filename).strip()
            if filename:
                return filename

    profile_title = headers.get("profile-title", "").strip()
    if profile_title:
        return urllib.parse.unquote(profile_title)
    return None


def inspect_subscription_display_name(source_url: str) -> str | None:
    try:
        with requests.get(
            source_url,
            headers=build_subscription_request_headers(),
            timeout=20,
        ) as response:
            response.raise_for_status()
            return extract_subscription_display_name(response.headers)
    except Exception:
        return None


def derive_source_name(source_url: str) -> str:
    parsed = urllib.parse.urlparse(source_url)
    host = (parsed.hostname or "auto-subscription").removeprefix("www.")
    safe = re.sub(r"[^A-Za-z0-9_-]+", "-", host).strip("-")
    return safe or "auto-subscription"


def build_remote_source(name: str, source_url: str, display_name: str | None = None) -> dict[str, object]:
    resolved_display_name = display_name or inspect_subscription_display_name(source_url) or derive_source_display_name(source_url)
    return {
        "name": name,
        "displayName": resolved_display_name,
        "form": "",
        "remark": "",
        "mergeSources": "",
        "ignoreFailedRemoteSub": False,
        "passThroughUA": False,
        "icon": "",
        "isIconColor": True,
        "process": DEFAULT_SUBSTORE_PROCESS,
        "source": "remote",
        "url": source_url,
        "content": "",
        "ua": "",
        "tag": [],
        "subscriptionTags": [],
        "display-name": resolved_display_name,
    }


def substore_url(env: dict) -> str:
    return env.get("SUBSTORE_BASE_URL", DEFAULT_SUBSTORE_BASE_URL).rstrip("/")


def substore_list(env: dict, kind: str, timeout=60) -> list[dict]:
    path = "subs" if kind == "sub" else "collections"
    payload = json.loads(http_request(f"{substore_url(env)}/api/{path}", timeout=timeout))
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError("Sub-Store 未返回有效订阅列表")
    return payload["data"]


def fetch_substore_sources() -> dict:
    env = load_stack_env()

    def public(kind):
        return [{"kind": kind, "name": item["name"],
                 "displayName": item.get("displayName") or item.get("display-name") or "",
                 "url": item.get("url") or ""} for item in substore_list(env, kind) if item.get("name")]
    return {"subs": public("sub"), "collections": public("collection")}


def fingerprint(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def source_details(env: dict) -> tuple[str, str, bool]:
    """Resolve a live definition. Only unprocessed, single remote URLs are complete configs."""
    target = resolve_source_url(env)
    name = env.get("SUBSTORE_SOURCE_NAME", "").strip()
    if not name:
        return target, fingerprint(target), False
    kind = env.get("SUBSTORE_SOURCE_KIND") or "sub"
    source = next((s for s in substore_list(env, kind) if s.get("name") == name), None)
    if source is None:
        raise ValueError(f"订阅来源「{name}」已失效或已改名，请刷新列表后重新选择")
    if kind == "collection":
        members = {s["name"]: s for s in substore_list(env, "sub")}
        names = source.get("subscriptions", [])
        if not isinstance(names, list) or any(n not in members for n in names):
            raise ValueError("组合订阅包含已失效的成员，请先修复组合")
        return target, fingerprint([target, source, [members[n] for n in names]]), True
    url = (source.get("url") or "").strip()
    direct = (url.startswith(("http://", "https://")) and "\n" not in url
              and source.get("source", "remote") == "remote" and not source.get("mergeSources")
              and not source.get("ua") and not source.get("passThroughUA")
              and (not source.get("process") or source["process"] == DEFAULT_SUBSTORE_PROCESS))
    return (url if direct else target), fingerprint([target, source]), not direct


def resolve_subscription_fetch_url(env: dict[str, str]) -> str:
    return source_details(env)[0]


def undo_mirror(env: dict, name: str, url: str, title: str, previous: dict | None) -> None:
    current = next((s for s in substore_list(env, "sub") if s.get("name") == name), None)
    if not current or current.get("url") != url or current.get("displayName") != title:
        raise RuntimeError("Sub-Store 来源已被外部修改，无法回滚镜像")
    endpoint = f"{substore_url(env)}/api/sub/{urllib.parse.quote(name, safe='')}"
    if previous is None:
        http_request(endpoint, method="DELETE", timeout=30)
    else:
        fields = {key: previous.get(key) for key in ("displayName", "display-name")}
        http_request(endpoint, method="PATCH", data=json.dumps(fields).encode(),
                     headers={"Content-Type": "application/json"}, timeout=30)


def mirror_subscription(env: dict, url: str, title: str, undo: ExitStack) -> tuple[str, bool]:
    subs = substore_list(env, "sub")
    existing = next((s for s in subs if (s.get("url") or "").strip() == url), None)
    if existing:
        name = existing["name"]
        if (existing.get("displayName") or existing.get("display-name")) != title:
            http_request(f"{substore_url(env)}/api/sub/{urllib.parse.quote(name, safe='')}",
                         method="PATCH", data=json.dumps({"displayName": title, "display-name": title}).encode(),
                         headers={"Content-Type": "application/json"}, timeout=30)
            undo.callback(undo_mirror, env, name, url, title, existing)
        return name, False
    name = choose_source_name(url, {s["name"] for s in subs})
    http_request(f"{substore_url(env)}/api/subs", method="POST",
                 data=json.dumps(build_remote_source(name, url, title)).encode(),
                 headers={"Content-Type": "application/json"}, timeout=30)
    undo.callback(undo_mirror, env, name, url, title, None)
    return name, True


def source_keys(kind="", name="", url="") -> dict:
    return {"SUBSTORE_SOURCE_KIND": kind, "SUBSTORE_SOURCE_NAME": name, "SUBSCRIPTION_URL": url}


def snapshot_path(env: dict) -> Path:
    name = env.get("SUBSTORE_SOURCE_NAME")
    identity = [env.get("SUBSTORE_SOURCE_KIND") or "sub", name] if name else ["remote", env.get("SUBSCRIPTION_URL")]
    return RENDERED_CONFIG_CACHE_DIR / (fingerprint(identity) + ".json")


def environment_version(env: dict) -> str:
    settings = {}
    patch_environment(settings, env)
    return fingerprint(settings)


def read_snapshot(env: dict, version: str) -> bytes | None:
    # Only cache the unpatched document. Even a cache hit gets fresh env, groups and rules.
    try:
        record = load_json_file(snapshot_path(env))
        if record.get("version") != version:
            return None
        raw = record["source"].encode()
        if hashlib.sha256(raw).hexdigest() != record["digest"]:
            return None
        if record["environment"] != environment_version(env):
            log("运行环境已变化，使用原始订阅重新渲染")
        return raw
    except (ValueError, KeyError, AttributeError):
        return None


def snapshot_bytes(env: dict, version: str, raw: bytes) -> bytes:
    return json.dumps({"version": version, "environment": environment_version(env),
                       "source": raw.decode(), "digest": hashlib.sha256(raw).hexdigest()},
                      ensure_ascii=False).encode()


def choose_source_name(source_url: str, existing_names: set[str]) -> str:
    base_name = derive_source_name(source_url)
    if base_name not in existing_names:
        return base_name
    for index in range(2, 1000):
        candidate = f"{base_name}-{index}"
        if candidate not in existing_names:
            return candidate
    raise ValueError("自动生成来源名称失败")


def parse_flow_header_value(raw_value: str) -> dict | None:
    if not raw_value.strip():
        return None
    parsed: dict[str, int] = {}
    for chunk in raw_value.split(";"):
        if "=" not in chunk:
            continue
        key, value = chunk.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not value:
            continue
        try:
            parsed[key] = int(value)
        except ValueError:
            continue
    total = parsed.get("total")
    upload = parsed.get("upload")
    download = parsed.get("download")
    if total is None or upload is None or download is None:
        return None
    payload = {
        "total": total,
        "usage": {
            "upload": upload,
            "download": download,
        },
    }
    expire = parsed.get("expire")
    if expire is not None:
        payload["expires"] = expire
    return payload


def get_cached_or_local_flow(name: str) -> dict | None:
    cached = get_cached_flow_result(name)
    if cached:
        return cached

    return None


def refresh_live_flow(name: str) -> dict | None:
    encoded_name = urllib.parse.quote(name, safe="")
    internal_url = (load_stack_env().get("SUBSTORE_INTERNAL_URL", DEFAULT_SUBSTORE_INTERNAL_URL) or DEFAULT_SUBSTORE_INTERNAL_URL).rstrip("/")
    try:
        response = json.loads(http_request(f"{internal_url}/api/sub/flow/{encoded_name}", timeout=15).decode("utf-8"))
        data = response.get("data")
        if response.get("status") == "success" and isinstance(data, dict):
            cache_flow_result(name, data)
            return data
    except Exception:
        pass
    return None


def fetch_live_or_cached_flow(name: str) -> dict:
    live = refresh_live_flow(name)
    if live:
        return {"status": "success", "data": live}

    cached = get_cached_or_local_flow(name)
    if cached:
        return {"status": "success", "data": cached}

    return {
        "status": "failed",
        "error": {
            "code": "NO_FLOW_INFO",
            "type": "InternalServerError",
            "message": "No flow info",
            "details": "No cached flow info available",
        },
    }


def is_loopback_url(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").strip().strip("[]").lower()
    return host in {"127.0.0.1", "localhost", "::1", "0.0.0.0", ""}


def http_request(
    url: str,
    *,
    method: str = "GET",
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = 60,
    proxy_url: str | None = None,
) -> bytes:
    request = urllib.request.Request(url, data=data, method=method)
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    # 本机地址不走环境里的代理变量：容器常被设置 http_proxy 拉取订阅，
    # 那会让 Mihomo 控制接口与 Ping0 worker 的本地调用一起被代走而失败。
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}) if is_loopback_url(url) else urllib.request.ProxyHandler()
    )
    if proxy_url:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler(
                {
                    "http": proxy_url,
                    "https": proxy_url,
                }
            )
        )
    with opener.open(request, timeout=timeout) as response:
        return response.read()


def build_mihomo_proxy_url(env: dict[str, str]) -> str:
    host = env.get("MIHOMO_PROXY_HOST", DEFAULT_MIHOMO_PROXY_HOST).strip() or DEFAULT_MIHOMO_PROXY_HOST
    port = env.get("MIHOMO_MIXED_PORT", DEFAULT_MIHOMO_PROXY_PORT).strip() or DEFAULT_MIHOMO_PROXY_PORT
    return f"http://{host}:{port}"


_SUBSCRIPTION_REQUEST_PROFILES = (
    (
        "clash.meta",
        {
            "User-Agent": "clash.meta",
            "Accept": "*/*",
        },
    ),
    (
        "browser",
        {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Sec-Fetch-User": "?1",
            "Upgrade-Insecure-Requests": "1",
        },
    ),
)


def build_subscription_request_headers(profile: str = "clash.meta") -> dict[str, str]:
    for profile_name, headers in _SUBSCRIPTION_REQUEST_PROFILES:
        if profile_name == profile:
            return dict(headers)
    raise ValueError(f"未知订阅请求配置：{profile}")


def validate_subscription_response(body: bytes, headers: dict[str, str]) -> None:
    if not body.strip():
        raise ValueError("订阅返回空内容")
    # Some subscription servers serve valid YAML as text/html. Verify the body itself.
    if body.lstrip().startswith(b"<"):
        raise ValueError("订阅返回 HTML 页面")
    validate_config(parse_config(body), nodes_only=True)


def fetch_subscription_once(
    url: str,
    *,
    timeout: int,
    request_headers: dict[str, str] | None = None,
    proxy_url: str | None = None,
) -> tuple[bytes, dict[str, str]]:
    proxies = {}
    if proxy_url:
        proxies = {"http": proxy_url, "https": proxy_url}
    with requests.Session() as session:
        session.headers.update(request_headers or build_subscription_request_headers())
        if not proxy_url:
            session.trust_env = False
        response = session.get(url, timeout=timeout, proxies=proxies or None)
        body = response.content
        headers = {key.lower(): value for key, value in response.headers.items()}
        response.raise_for_status()
    validate_subscription_response(body, headers)
    return body, headers


def format_subscription_errors(errors: list[tuple[str, Exception]]) -> str:
    return "；".join(f"{transport}: {exc}" for transport, exc in errors)


def fetch_subscription_payload(
    url: str,
    *,
    timeout: int = 60,
    env: dict[str, str] | None = None,
) -> tuple[bytes, dict[str, str], dict[str, object]]:
    stack_env = env or load_stack_env()
    source_host = urllib.parse.urlparse(url).hostname or "unknown"
    transports = [
        ("直连", None),
        ("mihomo 代理", build_mihomo_proxy_url(stack_env)),
    ]
    errors: list[tuple[str, Exception]] = []

    for transport, proxy_url in transports:
        for client, request_headers in _SUBSCRIPTION_REQUEST_PROFILES:
            attempt = f"{transport}/{client}"
            started = time.monotonic()
            log(f"订阅拉取开始 host={source_host} transport={transport} client={client}")
            try:
                body, headers = fetch_subscription_once(
                    url,
                    timeout=timeout,
                    request_headers=dict(request_headers),
                    proxy_url=proxy_url,
                )
                elapsed_ms = round((time.monotonic() - started) * 1000)
                log(
                    f"订阅拉取完成 host={source_host} transport={transport} client={client} "
                    f"elapsed_ms={elapsed_ms} bytes={len(body)}"
                )
                if proxy_url:
                    log("直连订阅不可用，已通过 mihomo 代理拉取订阅")
                return body, headers, {
                    "used_cached": False,
                    "transport": transport,
                    "client": client,
                }
            except Exception as exc:  # noqa: BLE001
                elapsed_ms = round((time.monotonic() - started) * 1000)
                log(
                    f"订阅拉取失败 host={source_host} transport={transport} client={client} "
                    f"elapsed_ms={elapsed_ms} error={redact_sensitive(exc)}"
                )
                errors.append((attempt, exc))

    raise ValueError(format_subscription_errors(errors))


def extract_subscription_flow(headers: dict[str, str]) -> dict | None:
    return parse_flow_header_value(str(headers.get("subscription-userinfo") or ""))


def fetch_geoip_via_proxy(provider: str) -> dict:
    if provider not in GEOIP_PROVIDER_URLS:
        raise ValueError(f"不支持的 provider: {provider}")
    env = load_stack_env()
    body = http_request(
        GEOIP_PROVIDER_URLS[provider],
        proxy_url=build_mihomo_proxy_url(env),
        timeout=15,
    )
    return json.loads(body.decode("utf-8"))


def probe_latency_via_proxy(target_url: str) -> dict[str, int | str | bool]:
    env = load_stack_env()
    proxy_url = build_mihomo_proxy_url(env)
    start = time.perf_counter()

    def is_reachable_http_error(exc: urllib.error.HTTPError) -> bool:
        return 200 <= exc.code < 500

    try:
        http_request(
            target_url,
            method="HEAD",
            proxy_url=proxy_url,
            timeout=15,
            headers={"Cache-Control": "no-store"},
        )
    except urllib.error.HTTPError as exc:
        if not is_reachable_http_error(exc):
            raise
    except Exception:
        try:
            http_request(
                target_url,
                method="GET",
                proxy_url=proxy_url,
                timeout=15,
                headers={"Cache-Control": "no-store"},
            )
        except urllib.error.HTTPError as exc:
            if not is_reachable_http_error(exc):
                raise
    delay = int((time.perf_counter() - start) * 1000)
    return {"url": target_url, "delay": delay, "ok": True}


def http_get_via_mihomo_proxy(
    url: str,
    proxy_name: str,
    *,
    timeout: int,
    verify_route: Callable[[str, int], None] | None = None,
) -> bytes:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("出口检测只支持 HTTPS 地址")
    if any(value in proxy_name for value in ("\r", "\n")):
        raise ValueError("节点名称包含非法字符")

    env = load_stack_env()
    proxy_host = env.get("MIHOMO_PROXY_HOST", DEFAULT_MIHOMO_PROXY_HOST).strip() or DEFAULT_MIHOMO_PROXY_HOST
    proxy_port = env.get("MIHOMO_MIXED_PORT", DEFAULT_MIHOMO_PROXY_PORT).strip() or DEFAULT_MIHOMO_PROXY_PORT
    try:
        proxy_port_number = int(proxy_port)
    except ValueError as exc:
        raise ValueError("Mihomo 混合端口配置无效") from exc

    path = parsed.path or "/"
    if parsed.query:
        path += f"?{parsed.query}"
    sock = socket.create_connection((proxy_host, proxy_port_number), timeout=timeout)
    try:
        connect_request = (
            f"CONNECT {parsed.hostname}:{parsed.port or 443} HTTP/1.1\r\n"
            f"Host: {parsed.hostname}:{parsed.port or 443}\r\n"
            f"X-Mihomo-Proxy: {proxy_name}\r\n"
            "Connection: keep-alive\r\n"
            "\r\n"
        ).encode("utf-8")
        sock.sendall(connect_request)
        connect_response = bytearray()
        while b"\r\n\r\n" not in connect_response:
            chunk = sock.recv(4096)
            if not chunk:
                raise ValueError("Mihomo 代理未完成 HTTPS 连接")
            connect_response.extend(chunk)
            if len(connect_response) > 64 * 1024:
                raise ValueError("Mihomo 代理响应头过大")
        status_line = bytes(connect_response).split(b"\r\n", 1)[0].decode("iso-8859-1", errors="replace")
        status_match = re.search(r"\s(\d{3})(?:\s|$)", status_line)
        if not status_match or not 200 <= int(status_match.group(1)) < 300:
            raise ValueError(f"Mihomo 代理连接失败：{status_line}")

        secure_sock = ssl.create_default_context().wrap_socket(sock, server_hostname=parsed.hostname)
        sock = secure_sock
        if verify_route is not None:
            verify_route(parsed.hostname, secure_sock.getsockname()[1])
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {parsed.hostname}\r\n"
            "User-Agent: Mozilla/5.0\r\n"
            "Accept: text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8\r\n"
            "Connection: close\r\n"
            "\r\n"
        ).encode("ascii")
        sock.sendall(request)
        response = http.client.HTTPResponse(sock)
        response.begin()
        body = response.read(4 * 1024 * 1024)
        if not 200 <= response.status < 300:
            raise ValueError(f"出口检测接口返回 HTTP {response.status}")
        return body
    except (socket.timeout, TimeoutError) as exc:
        raise ValueError("出口检测超时") from exc
    except (OSError, ssl.SSLError, http.client.HTTPException) as exc:
        raise ValueError(f"出口检测失败：{exc}") from exc
    finally:
        sock.close()


class Ping0HTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.fields: dict[str, str] = {}
        self._div_depth = 0
        self._line_key: str | None = None
        self._line_depth = 0
        self._content_depth: int | None = None
        self._content_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "div":
            return
        self._div_depth += 1
        classes = set((dict(attrs).get("class") or "").split())
        line_key = next((key for key in ("line-iptype", "line-nativeip") if key in classes), None)
        if line_key:
            self._line_key = line_key
            self._line_depth = self._div_depth
            self._content_depth = None
            self._content_text = []
        elif self._line_key and "content" in classes and self._content_depth is None:
            self._content_depth = self._div_depth

    def handle_data(self, data: str) -> None:
        if self._line_key and self._content_depth is not None and self._div_depth >= self._content_depth:
            self._content_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag != "div":
            return
        if self._line_key and self._div_depth == self._line_depth:
            self.fields[self._line_key] = " ".join("".join(self._content_text).split())
            self._line_key = None
            self._line_depth = 0
            self._content_depth = None
            self._content_text = []
        self._div_depth -= 1


class Ping0CaptchaBlocked(RuntimeError):
    """被 Cloudflare 挡住——交给上层借道查询或换备用数据源。"""

    def __init__(self, ip: str, url: str = "") -> None:
        self.ip = ip
        self.url = url
        super().__init__(f"ping0.cc 对出口 {ip or '未知'} 弹出 Cloudflare 验证")


def parse_ping0_result(body: bytes, ip: str) -> dict[str, object]:
    text = body.decode("utf-8", errors="replace")
    if "cf-turnstile" in text or "captcha-element" in text:
        raise ValueError("ping0.cc 需要验证码，暂时无法读取结果")

    risk_match = re.search(
        r'<div[^>]+class=["\'][^"\']*\briskcurrent\b[^"\']*["\'][^>]*>.*?'
        r'<span[^>]+class=["\']value["\'][^>]*>(.*?)</span>.*?'
        r'<span[^>]+class=["\']lab["\'][^>]*>(.*?)</span>',
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if not risk_match:
        raise ValueError("ping0.cc 返回内容中没有风控值")
    risk_text = unescape(re.sub(r"<[^>]+>", " ", risk_match.group(1)))
    risk_number = re.search(r"\d+(?:\.\d+)?", risk_text)
    if not risk_number:
        raise ValueError("ping0.cc 风控值格式无效")
    risk_value = float(risk_number.group(0))
    if risk_value < 0 or risk_value > 100:
        raise ValueError("ping0.cc 风控值超出范围")
    risk = int(risk_value) if risk_value.is_integer() else risk_value

    parser = Ping0HTMLParser()
    parser.feed(text)
    ip_type = re.split(r"为什么|说明", parser.fields.get("line-iptype", ""), maxsplit=1)[0].strip()
    native_label = parser.fields.get("line-nativeip", "")
    # 新版页面去掉了 line-iptype，退回用原生/广播标签描述 IP 类型
    if not ip_type:
        ip_type = native_label
    return {
        "ip": ip,
        "risk": risk,
        "riskLabel": " ".join(unescape(re.sub(r"<[^>]+>", " ", risk_match.group(2))).split()),
        "ipType": ip_type,
        "native": "原生" in native_label,
    }


def ping0_risk_label(risk: int | float) -> str:
    if risk <= 25:
        return "纯净"
    if risk <= 50:
        return "一般"
    return "高风险"


def _ping0_window_value(text: str, name: str) -> str:
    """读取页面里服务端注入的变量，例如 window.loc = `日本 东京都 东京`。"""
    match = re.search(rf"window\.{re.escape(name)}\s*=\s*(`[^`]*`|'[^']*'|\"[^\"]*\")", text)
    if not match:
        return ""
    return match.group(1)[1:-1].strip()


class _Ping0LineParser(HTMLParser):
    """按 div 层级取出每个结果行（<div class="line xxx">）的 content 文本。

    行名有的带 line- 前缀（line-iptype），有的不带（asn、loc），统一去掉前缀。
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.fields: dict[str, str] = {}
        self._depth = 0
        self._key: str | None = None
        self._key_depth = 0
        self._content_depth: int | None = None
        self._buffer: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "div":
            return
        self._depth += 1
        classes = (dict(attrs).get("class") or "").split()
        if self._key and "content" in classes and self._content_depth is None:
            self._content_depth = self._depth
            return
        if "line" not in classes:
            return
        key = next((c[5:] if c.startswith("line-") else c for c in classes if c != "line"), None)
        if key:
            self._key = key
            self._key_depth = self._depth
            self._content_depth = None
            self._buffer = []

    def handle_data(self, data: str) -> None:
        if self._key and self._content_depth is not None and self._depth >= self._content_depth:
            self._buffer.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag != "div":
            return
        if self._key and self._depth == self._key_depth:
            self.fields[str(self._key)] = " ".join("".join(self._buffer).split())
            self._key = None
            self._content_depth = None
            self._buffer = []
        self._depth -= 1


def _ping0_lines(text: str) -> dict[str, str]:
    parser = _Ping0LineParser()
    parser.feed(text)
    return {key: _ping0_clean_text(value) for key, value in parser.fields.items()}


def _ping0_line_value(text: str, key: str) -> str:
    """读取结果行的 content 文本。"""
    return _ping0_lines(text).get(key, "")


def _ping0_clean_text(raw: str) -> str:
    """去掉标签、未渲染的 Vue 模板与广告残留，只留可读文本。"""
    text = re.sub(r"<[^>]+>", " ", raw)
    text = re.sub(r"\{\{.*?\}\}", " ", text)
    text = unescape(text)
    text = re.sub(r"\d+\">", " ", text)
    text = re.split(r"为什么|说明|错误提交|点击检测|正在检测", text, maxsplit=1)[0]
    return " ".join(text.split()).strip(" —-|")


def parse_ping0_home_result(body: bytes) -> dict[str, object]:
    """解析 ping0 首页：服务端按访问者出口 IP 渲染的真实结果。

    页面在拿不到数据时仍是同一套骨架（风控停在模板默认的 0%），因此必须先确认
    window.ip 有值，否则要当成「没拿到数据」而不是「风控 0」。
    """
    text = body.decode("utf-8", errors="replace")
    if "cf-turnstile" in text or "captcha-element" in text:
        raise ValueError("ping0.cc 需要验证码，暂时无法读取结果")

    ip = _ping0_window_value(text, "ip")
    if not ip:
        raise ValueError("ping0.cc 没有返回出口 IP 的数据（空结果页），请稍后重试")

    risk_match = re.search(
        r'<div[^>]+class=["\'][^"\']*\briskcurrent\b[^"\']*["\'][^>]*>.*?'
        r'<span[^>]+class=["\']value["\'][^>]*>(.*?)</span>.*?'
        r'<span[^>]+class=["\']lab["\'][^>]*>(.*?)</span>',
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if not risk_match:
        raise ValueError("ping0.cc 返回内容中没有风控值")

    risk_text = _ping0_clean_text(risk_match.group(1))
    risk_number = re.search(r"\d+(?:\.\d+)?", risk_text)
    if not risk_number:
        raise ValueError("ping0.cc 风控值格式无效")
    risk_value = float(risk_number.group(0))
    if risk_value < 0 or risk_value > 100:
        raise ValueError("ping0.cc 风控值超出范围")
    risk = int(risk_value) if risk_value.is_integer() else risk_value

    lines = _ping0_lines(text)
    native_label = lines.get("nativeip", "")
    return {
        "ip": ip,
        "risk": risk,
        "riskLabel": _ping0_clean_text(risk_match.group(2)),
        "ipType": lines.get("iptype") or native_label,
        "native": "原生" in native_label,
        "location": _ping0_window_value(text, "loc"),
        "asn": lines.get("asn", ""),
        "asnName": lines.get("asnname", ""),
        "orgName": lines.get("orgname", ""),
        "rdns": _ping0_window_value(text, "rdns"),
        "shared": lines.get("usecount", ""),
        "scene": lines.get("sceneinfo", ""),
    }


def final_match_target(rules: list[dict]) -> str | None:
    """最终兜底规则（MATCH）指向的策略组。"""
    for rule in reversed(rules):
        if str(rule.get("type", "")).lower() == "match" and rule.get("proxy"):
            return str(rule["proxy"])
    return None


def is_selector(item: object) -> bool:
    return isinstance(item, dict) and str(item.get("type", "")).lower() == "selector"


def selection_plan(
    proxies: dict[str, object],
    rules: list[dict],
    node: str,
    mode: str = "",
    max_depth: int = 4,
) -> list[tuple[str, str]]:
    """计算「让流量经过 node」需要执行的切换动作。

    返回 [(策略组, 目标成员), ...]，按顺序执行即可。找不到可达路径时返回空列表。
    """
    roots: list[str] = []
    if mode == "global":
        roots.append("GLOBAL")
    match_target = final_match_target(rules)
    if match_target:
        roots.append(match_target)
    roots.append("GLOBAL")

    seen: set[str] = set()
    for root in roots:
        if root in seen:
            continue
        seen.add(root)
        plan = _walk_plan(proxies, root, node, [], 0, max_depth)
        if plan:
            return plan
    return []


def _walk_plan(
    proxies: dict[str, object],
    group: str,
    node: str,
    acc: list[tuple[str, str]],
    depth: int,
    max_depth: int,
) -> list[tuple[str, str]]:
    item = proxies.get(group)
    if not is_selector(item):
        return []
    members = [str(name) for name in (item.get("all") or [])]
    if node in members:
        return acc + [(group, node)]
    if depth >= max_depth:
        return []
    for member in members:
        if member in [step[0] for step in acc]:
            continue
        if is_selector(proxies.get(member)):
            plan = _walk_plan(proxies, member, node, acc + [(group, member)], depth + 1, max_depth)
            if plan:
                return plan
    return []


@contextmanager
def route_through_node(proxy_name: str):
    """临时把出口策略组切到指定节点，退出时恢复。

    mihomo 的 X-Mihomo-Proxy 请求头实测不会改变出口节点，直连抓取必须借控制接口
    切换策略组，否则拿到的始终是「当前出口线路」的结果而不是目标节点的结果。
    """
    env = load_stack_env()
    controller_addr = env.get("CONTROLLER_ADDR", "0.0.0.0:19090").strip() or "0.0.0.0:19090"
    secret = env.get("CONTROLLER_SECRET", "123456").strip() or "123456"
    host, _, port = controller_addr.rpartition(":")
    if not host or host in {"0.0.0.0", "*", "::"}:
        host = DEFAULT_MIHOMO_PROXY_HOST
    base_url = f"http://{host}:{port or '19090'}"
    headers = {"Authorization": f"Bearer {secret}", "Content-Type": "application/json"}

    def call(path: str, method: str = "GET", payload: dict[str, object] | None = None) -> dict:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        raw = http_request(base_url + path, method=method, data=data, headers=headers, timeout=10)
        return json.loads(raw) if raw.strip() else {}

    with PING0_ROUTE_LOCK:
        proxies = (call("/proxies") or {}).get("proxies") or {}
        if proxy_name not in proxies:
            raise ValueError(f"节点「{proxy_name}」不存在")
        rules = (call("/rules") or {}).get("rules") or []
        mode = str((call("/configs") or {}).get("mode") or "").strip().lower()
        plan = selection_plan(proxies, rules, proxy_name, mode)
        if not plan:
            raise ValueError(f"找不到让「{proxy_name}」承载检测流量的策略组")
        restored: list[tuple[str, str]] = []
        try:
            for group, target in plan:
                original = str((proxies.get(group) or {}).get("now") or "")
                restored.append((group, original))
                if original != target:
                    call(f"/proxies/{urllib.parse.quote(group, safe='')}", "PUT", {"name": target})
            time.sleep(0.4)
            # 切换必须真的生效。以前只比较切换前后的出口 IP，可当默认出口恰好就是
            # 目标节点时两者相同，会被误判成「切不动」，于是界面上冒出一句
            # 「出口 IP 与切换前相同」让人自己去猜。回读策略组的 now 才能确定。
            for attempt in range(3):
                missed = [
                    (group, target, str(((call("/proxies") or {}).get("proxies") or {}).get(group, {}).get("now") or ""))
                    for group, target in plan
                ]
                pending = [(g, t) for g, t, now in missed if now != t]
                if not pending:
                    break
                if attempt == 2:
                    detail = "、".join(f"{g} 期望 {t}，实际 {now or '空'}" for g, t, now in missed)
                    raise ValueError(f"切换出口失败：{detail}")
                for group, target in pending:
                    call(f"/proxies/{urllib.parse.quote(group, safe='')}", "PUT", {"name": target})
                time.sleep(0.6)
            yield call
        finally:
            for group, original in reversed(restored):
                if not original:
                    continue
                try:
                    call(f"/proxies/{urllib.parse.quote(group, safe='')}", "PUT", {"name": original})
                except Exception as exc:  # noqa: BLE001
                    log(f"恢复策略组「{group}」失败：{redact_sensitive(exc)}")


def ping0_fallback_source() -> str:
    """被验证码挡住时使用的备用数据源，空字符串表示禁用。"""
    raw = str(load_stack_env().get("PING0_FALLBACK_SOURCE", DEFAULT_PING0_FALLBACK_SOURCE) or "")
    value = raw.strip().lower()
    return "" if value in {"0", "off", "none", "no"} else (value or DEFAULT_PING0_FALLBACK_SOURCE)


def ping0_ip_page_lookup_enabled() -> bool:
    """目标出口被挡时，是否借别的线路查 ping0 的「指定 IP」结果页。"""
    raw = str(load_stack_env().get("PING0_IP_PAGE_LOOKUP", "") or "").strip().lower()
    if not raw:
        return True
    return raw not in {"0", "off", "none", "no", "false"}


def _http_get_via_mihomo_port(url: str, timeout: int = PING0_TIMEOUT_SECONDS) -> bytes:
    """走 mihomo 混合端口发一次 GET，http / https 都支持（出口取决于当前策略组）。"""
    proxy = build_mihomo_proxy_url(load_stack_env())
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy, "https": proxy})
    )
    with opener.open(url, timeout=timeout) as response:
        return response.read()


def probe_ip_quality_fallback(ip: str, timeout: int = PING0_TIMEOUT_SECONDS) -> dict[str, object]:
    """备用数据源：不弹验证码，给出机房/住宅判定、代理出口判定、ASN 与位置。

    拿不到 ping0 的风控百分比（那是它自己的模型），但「是不是机房 IP、是不是
    已知代理出口」这些纯净度的硬指标是能确定的，总比整个检测失败强。
    """
    if not ip:
        raise ValueError("没有出口 IP，无法查询备用数据源")
    url = PING0_FALLBACK_URL.format(ip=urllib.parse.quote(ip, safe=""))
    try:
        payload = json.loads(_http_get_via_mihomo_port(url, timeout=timeout).decode("utf-8", errors="replace"))
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"备用数据源请求失败：{redact_sensitive(exc)}") from exc
    if not isinstance(payload, dict) or str(payload.get("status") or "") != "success":
        raise ValueError(f"备用数据源返回异常：{payload.get('message') if isinstance(payload, dict) else payload}")

    hosting = bool(payload.get("hosting"))
    asn_text = str(payload.get("as") or "")
    asn, _, asn_name = asn_text.partition(" ")
    location = " ".join(
        str(part) for part in (payload.get("country"), payload.get("regionName"), payload.get("city")) if part
    )
    return {
        "ip": str(payload.get("query") or ip),
        "location": location,
        "asn": asn,
        "asnName": asn_name.strip() or str(payload.get("org") or ""),
        "orgName": str(payload.get("org") or ""),
        # 机房/数据中心 IP 才是最影响「纯净度」的那一项
        "ipType": "机房/数据中心 IP" if hosting else "住宅/移动 IP",
        "native": not hosting,
        "hosting": hosting,
        "proxyExit": bool(payload.get("proxy")),
        "riskLabel": "风控待定",
        "degraded": True,
        "source": ping0_fallback_source(),
        "url": f"{PING0_LOOKUP_URL}/{urllib.parse.quote(str(payload.get('query') or ip), safe='')}",
        "note": "ping0 对这条出口弹了 Cloudflare 验证；已经试过换一条线路查询这个 IP，"
        "仍拿不到就只能给备用数据源的结果，风控百分比要等 ping0 直接可用后重测",
    }


def ping0_cache_path() -> Path:
    configured = os.environ.get("PING0_CACHE_PATH", "").strip()
    if configured:
        return Path(configured)
    return Path(__file__).resolve().parent.parent / ".ping0-cache.json"


def ping0_exit_cache_path() -> Path:
    return Path(__file__).resolve().parent.parent / ".ping0-exit-cache.json"


def ping0_exit_cache_read() -> dict[str, dict[str, object]]:
    try:
        payload = json.loads(ping0_exit_cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    entries = payload.get("entries") if isinstance(payload, dict) else None
    return entries if isinstance(entries, dict) else {}


def ping0_exit_cache_write(entries: dict[str, dict[str, object]]) -> None:
    path = ping0_exit_cache_path()
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps({"version": PING0_EXIT_CACHE_VERSION, "entries": entries}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        log(f"写入出口 IP 缓存失败：{redact_sensitive(exc)}")


def ping0_exit_ip_cached(proxy_name: str, max_age: int = 86400) -> str:
    with PING0_CACHE_LOCK:
        item = ping0_exit_cache_read().get(proxy_name)
        if not APPLIED_DIGEST or not isinstance(item, dict) or item.get("config") != APPLIED_DIGEST:
            return ""
    if time.time() - float(item.get("ts") or 0) > max_age:
        return ""
    ip = str(item.get("ip") or "").strip()
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        return ""
    return ip


def ping0_exit_ip_store(proxy_name: str, ip: str) -> None:
    with PING0_CACHE_LOCK:
        entries = ping0_exit_cache_read()
        entries[proxy_name] = {"ip": ip, "ts": time.time(), "config": APPLIED_DIGEST}
        ping0_exit_cache_write(entries)


def ping0_cache_ttl() -> int:
    """缓存有效期（秒）。配置为 0 表示不复用结果，每次都重新检测。"""
    raw = str(load_stack_env().get("PING0_CACHE_TTL_SECONDS", "") or "").strip()
    if not raw:
        raw = os.environ.get("PING0_CACHE_TTL_SECONDS", "").strip()
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_PING0_CACHE_TTL_SECONDS
    return max(value, 0)


def _ping0_cache_read() -> dict[str, dict]:
    try:
        data = json.loads(ping0_cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    entries = data.get("entries") if isinstance(data, dict) else None
    return entries if isinstance(entries, dict) else {}


def _ping0_cache_write(entries: dict[str, dict]) -> None:
    path = ping0_cache_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(
            json.dumps({"version": PING0_CACHE_VERSION, "entries": entries}, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(tmp, path)
    except OSError as exc:
        log(f"写入 Ping0 结果缓存失败：{redact_sensitive(exc)}")


def ping0_cache_lookup(ip: str) -> dict[str, object] | None:
    """按出口 IP 取已缓存的检测结果，过期或不存在返回 None。"""
    ip = (ip or "").strip()
    ttl = ping0_cache_ttl()
    if not ip or ttl <= 0:
        return None
    with PING0_CACHE_LOCK:
        entry = _ping0_cache_read().get(ip)
        if not isinstance(entry, dict):
            return None
        recorded_at = float(entry.get("ts") or 0)
        result = entry.get("result")
        if not isinstance(result, dict) or recorded_at <= 0:
            return None
        age = time.time() - recorded_at
        # 降级结果的过期时间更短，好让 ping0 恢复后能自动换回真实风控值
        if age > int(entry.get("ttl") or ttl):
            return None
        cached = dict(result)
        cached["cached"] = True
        cached["cachedAge"] = int(age)
        return cached


def ping0_cache_store(result: dict[str, object], alias_ip: str = "", ttl: int | None = None) -> None:
    """按出口 IP 缓存检测结果。

    alias_ip 用于额外索引同一出口的另一族地址：探测用的是 ipv4.ping0.cc（纯 v4），
    而首页渲染出来的 window.ip 可能是 v6，两个地址都指到同一份结果。
    ttl 可以给这份结果单独设一个更短的有效期（降级结果就靠它自动失效）。
    """
    ip = str(result.get("ip") or "").strip()
    effective = ping0_cache_ttl()
    if ttl is not None:
        effective = min(effective, max(int(ttl), 0))
    if not ip or effective <= 0:
        return
    entry = {"ip": ip, "ts": time.time(), "ttl": effective, "result": dict(result)}
    keys = {ip, (alias_ip or "").strip()} - {""}
    with PING0_CACHE_LOCK:
        entries = _ping0_cache_read()
        now = time.time()
        ttl = ping0_cache_ttl()
        for key, value in list(entries.items()):
            if not isinstance(value, dict) or now - float(value.get("ts") or 0) > ttl:
                entries.pop(key, None)
        for key in keys:
            entries[key] = entry
        _ping0_cache_write(entries)


def ping0_cache_clear() -> int:
    """清空全部缓存，返回被清除的条目数。"""
    with PING0_CACHE_LOCK:
        removed = len(_ping0_cache_read())
        _ping0_cache_write({})
    return removed


def _ping0_fetch_exit_ip(proxy_name: str) -> str:
    """走目标节点取出口 IP（纯文本接口，比首页轻，但同属 ping0.cc 也要节流）。"""
    _ping0_throttle()
    ip_body = http_get_via_mihomo_proxy(PING0_IP_URL, proxy_name, timeout=PING0_TIMEOUT_SECONDS)
    raw = ip_body.decode("utf-8", errors="replace").strip().splitlines()[0] if ip_body.strip() else ""
    ip = raw.strip()
    try:
        ipaddress.ip_address(ip)
    except ValueError as exc:
        raise ValueError("Ping0 未返回有效的节点出口 IP") from exc
    return ip


def probe_proxy_exit_ip(proxy_name: str, *, fresh: bool = False) -> dict[str, object]:
    """仅获取节点出口 IP，完成后立即恢复原策略组。"""
    cached = ping0_exit_ip_cached(proxy_name)
    if cached and not fresh:
        return {"ip": cached, "cached": True}
    with route_through_node(proxy_name):
        ip = _ping0_fetch_exit_ip(proxy_name)
        ping0_exit_ip_store(proxy_name, ip)
    return {"ip": ip}


def google_terms_region(body: bytes) -> str:
    html = body.decode("utf-8", errors="replace")
    marker = re.search(
        r"(?:国家\s*/\s*地区版本|Country version)\s*[:：]\s*</a>([^<]{1,120})</p>",
        html,
        re.IGNORECASE,
    )
    if marker is None:
        raise ValueError("Google 条款页未返回地区")
    region = " ".join(unescape(marker.group(1)).split())
    if not region:
        raise ValueError("Google 条款页的地区为空")
    return region


def probe_proxy_exit_trace(proxy_name: str) -> dict[str, object]:
    google_region = ""
    google_error = ""
    fields: dict[str, str] = {}
    with route_through_node(proxy_name) as controller:
        def verify_route(host: str, port: int) -> None:
            connections = controller("/connections").get("connections") or []
            for connection in connections:
                metadata = connection.get("metadata") or {}
                if metadata.get("host") == host and str(metadata.get("sourcePort")) == str(port):
                    if proxy_name in (connection.get("chains") or []):
                        return
                    break
            raise ValueError("出口检测连接未经过选定节点")

        try:
            body = http_get_via_mihomo_proxy(
                GOOGLE_TERMS_URL, proxy_name, timeout=8, verify_route=verify_route,
            )
            google_region = google_terms_region(body)
        except (OSError, ValueError) as exc:
            google_error = redact_sensitive(exc)
        try:
            body = http_get_via_mihomo_proxy(
                EXIT_TRACE_URL, proxy_name, timeout=8, verify_route=verify_route,
            )
            fields = dict(
                line.split("=", 1) for line in body.decode("utf-8", errors="replace").splitlines()
                if "=" in line
            )
        except (OSError, ValueError) as exc:
            if not google_region:
                raise ValueError(f"出口 IP 和 Google 地区均未测得：{redact_sensitive(exc)}") from exc

    try:
        ip = str(ipaddress.ip_address(fields.get("ip", "").strip()))
    except ValueError as exc:
        if not google_region:
            raise ValueError("出口 IP 和 Google 地区均未测得") from exc
        ip = ""
    country = fields.get("loc", "").strip()
    return {
        "ip": ip,
        "country": country if re.fullmatch(r"[A-Z]{2}", country) else "",
        "googleRegion": google_region,
        "googleError": google_error,
    }


def lookup_net_coffee(ip: str) -> dict[str, object]:
    try:
        address = ipaddress.ip_address(ip.strip())
    except ValueError as exc:
        raise ValueError("出口 IP 无效") from exc
    url = f"{NET_COFFEE_LOOKUP_URL}/{urllib.parse.quote(str(address), safe='')}"
    proxy_url = build_mihomo_proxy_url(load_stack_env())
    with requests.Session() as session:
        session.trust_env = False
        response = session.get(url, proxies={"https": proxy_url}, timeout=10)
        response.raise_for_status()
        payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("Net.Coffee 返回了无效数据")
    try:
        reported_address = ipaddress.ip_address(str(payload.get("ip", "")))
    except ValueError as exc:
        raise ValueError("Net.Coffee 未返回有效 IP") from exc
    if reported_address != address:
        raise ValueError("Net.Coffee 返回的 IP 与查询结果不一致")

    location = " · ".join(dict.fromkeys(
        str(payload.get(field) or "").strip() for field in ("country", "region", "city")
        if payload.get(field)
    ))
    types = (
        ("is_mobile", "移动网络"),
        ("is_datacenter", "数据中心"),
        ("isResidential", "住宅"),
    )
    ip_type = next((label for field, label in types if payload.get(field) is True), "")
    verdict = payload.get("ai_verdict") or {}
    score = payload.get("trust_score")
    return {
        "ip": str(address),
        "location": location,
        "ipType": ip_type,
        "proxyExit": payload.get("is_proxy") is True,
        "asn": payload.get("asn"),
        "asnName": payload.get("asOrganization"),
        "rdns": payload.get("rdns"),
        "trustScore": score if type(score) is int and 0 <= score <= 100 else None,
        "rating": verdict.get("label") if isinstance(verdict, dict) else None,
    }


def probe_ping0_for_ip(ip: str, *, fresh: bool = False) -> dict[str, object]:
    """不切换节点，直接查询指定出口 IP 的 Ping0 结果。"""
    target = str(ip or "").strip()
    try:
        ipaddress.ip_address(target)
    except ValueError as exc:
        raise ValueError("出口 IP 无效") from exc
    if not fresh:
        cached = ping0_cache_lookup(target)
        if cached is not None:
            return cached
    try:
        result = probe_ping0_ip_page(target)
    except Exception as exc:  # noqa: BLE001
        result = degrade_to_fallback(target, str(exc))
    ping0_cache_store(result, target)
    return result


def probe_cached_ping0_for_proxy(proxy_name: str) -> dict[str, object] | None:
    ip = ping0_exit_ip_cached(proxy_name)
    return ping0_cache_lookup(ip) if ip else None


def refresh_ping0_exit_ip_cache() -> None:
    """后台预热所有叶子节点出口 IP，避免用户点击检测时连续切换节点。"""
    try:
        env = load_stack_env()
        addr = env.get("CONTROLLER_ADDR", "127.0.0.1:19090").strip()
        host, _, port = addr.rpartition(":")
        host = "127.0.0.1" if not host or host in {"0.0.0.0", "::", "*"} else host
        base = f"http://{host}:{port or '19090'}"
        headers = {"Authorization": f"Bearer {env.get('CONTROLLER_SECRET', '123456')}"}
        payload = json.loads(http_request(base + "/proxies", headers=headers, timeout=10))
        proxies = payload.get("proxies") or {}
        ignored = {"DIRECT", "REJECT", "REJECT-DROP", "PASS", "PASS-RULE", "COMPATIBLE", "GLOBAL"}
        with PING0_CACHE_LOCK:
            entries = ping0_exit_cache_read()
            removed = [name for name in entries if name in ignored]
            if removed:
                for name in removed:
                    entries.pop(name, None)
                ping0_exit_cache_write(entries)
        names = [
            name
            for name, item in proxies.items()
            if name not in ignored
            and isinstance(item, dict)
            and str(item.get("type", "")).lower() not in {"selector", "url-test", "fallback", "load-balance"}
        ]
        for name in names:
            try:
                probe_proxy_exit_ip(name, fresh=True)
            except Exception as exc:  # noqa: BLE001
                log(f"后台采集节点「{name}」出口 IP 失败：{redact_sensitive(exc)}")
    except Exception as exc:  # noqa: BLE001
        log(f"后台预热出口 IP 缓存失败：{redact_sensitive(exc)}")


def degrade_to_fallback(ip: str, reason: str) -> dict[str, object]:
    """ping0 走不通时改用备用数据源，失败就把两边的原因一起抛出去。"""
    if not ping0_fallback_source():
        raise ValueError(f"{reason}；已禁用备用数据源（PING0_FALLBACK_SOURCE=off）")
    try:
        result = probe_ip_quality_fallback(ip)
    except ValueError as exc:
        raise ValueError(f"{reason}；备用数据源也不可用：{exc}") from exc
    log(f"ping0 不可用（{reason}），改用备用数据源：{ip} → {result.get('ipType')}")
    return result


def probe_ping0_ip_page(ip: str, timeout: int = PING0_TIMEOUT_SECONDS) -> dict[str, object]:
    """借当前出口查询「指定 IP」的结果页，用于目标出口被 Cloudflare 挡住时救场。

    页面结构与首页一致（同一套 riskcurrent / line 骨架），所以复用首页解析器。
    必须校验渲染出来的 ip 就是被查的 ip：查不到时 ping0 会退回访问者自己的出口，
    那种结果属于张冠李戴，宁可失败也不能当真。
    """
    target = str(ip or "").strip()
    if not target:
        raise ValueError("没有出口 IP，无法查询 IP 结果页")
    quoted = urllib.parse.quote(target, safe="")
    _ping0_throttle()
    body = _http_get_via_mihomo_port(f"{PING0_LOOKUP_URL}/{quoted}", timeout=timeout)
    result = parse_ping0_home_result(body)
    rendered = str(result.get("ip") or "").strip()
    if rendered != target:
        raise ValueError(f"ping0 IP 结果页返回的是 {rendered or '空值'}，不是要查的 {target}")
    result["url"] = f"{PING0_LOOKUP_URL}/{quoted}"
    return result


def probe_ping0_via_proxy(proxy_name: str, *, fresh: bool = False) -> dict[str, object]:
    # 先确认目标节点的出口 IP：命中缓存就能跳过整个抓取流程。
    # 结果按出口 IP 索引，所以缓存里的就是那个出口的真实结果——不需要再猜
    # 「这份结果是不是这个节点的」，切换有没有生效由 route_through_node 负责校验。
    probe_ip = ""
    if not fresh:
        try:
            with route_through_node(proxy_name):
                probe_ip = _ping0_fetch_exit_ip(proxy_name)
        except Exception as exc:  # noqa: BLE001  (探测失败就走完整流程，不该让检测整体失败)
            log(f"探测「{proxy_name}」出口 IP 失败，改为完整检测：{redact_sensitive(exc)}")
            probe_ip = ""
        if probe_ip:
            cached = ping0_cache_lookup(probe_ip)
            if cached is not None:
                log(f"复用「{proxy_name}」出口 {probe_ip} 的检测结果（{cached.get('cachedAge')} 秒前）")
                return cached

    # 1) 直连抓取首页，拿到服务端渲染的风控数据
    blocked = ""
    try:
        result = probe_ping0_direct(proxy_name, probe_ip)
        ping0_cache_store(result, probe_ip)
        return result
    except Ping0CaptchaBlocked as exc:
        blocked = str(exc)
        log(f"直连抓取「{proxy_name}」被 Cloudflare 挡住，尝试借道查询 IP 结果页或备用数据源")

    # 2) 借当前出口查「指定 IP」结果页：目标出口被判高风险时，换一条还没被拉黑的
    #    线路去问 ping0 这个 IP 怎么样，仍然能拿到真实风控百分比。
    if ping0_ip_page_lookup_enabled():
        lookup_ip = probe_ip
        if not lookup_ip:
            try:
                with route_through_node(proxy_name):
                    lookup_ip = _ping0_fetch_exit_ip(proxy_name)
            except Exception as exc:  # noqa: BLE001
                log(f"补取「{proxy_name}」出口 IP 失败，跳过 IP 结果页查询：{redact_sensitive(exc)}")
        if lookup_ip:
            via = str(load_stack_env().get("PING0_LOOKUP_VIA", "") or "").strip()
            try:
                if via:
                    with route_through_node(via):
                        result = probe_ping0_ip_page(lookup_ip)
                else:
                    result = probe_ping0_ip_page(lookup_ip)
                log(f"「{proxy_name}」出口 {lookup_ip} 自身被挡，借{via or '默认出口'}查到了 ping0 真实结果")
                ping0_cache_store(result, lookup_ip)
                return result
            except Exception as exc:  # noqa: BLE001  (这一层是救场，失败就继续往下走)
                log(f"借道查询 ping0 IP 结果页失败：{redact_sensitive(exc)}")

    # 3) 走到这里说明 ping0 这条路走不通，换不需要验证码的数据源
    result = degrade_to_fallback(probe_ip or "", blocked or "Ping0 未返回结果")
    ping0_cache_store(result, probe_ip, ttl=PING0_DEGRADED_CACHE_TTL_SECONDS)
    return result


def ping0_min_interval() -> float:
    """两次访问 ping0.cc 之间的最小间隔（秒）。"""
    raw = str(load_stack_env().get("PING0_MIN_INTERVAL_SECONDS", "") or "").strip()
    try:
        return max(float(raw), 0.0) if raw else DEFAULT_PING0_MIN_INTERVAL_SECONDS
    except ValueError:
        return DEFAULT_PING0_MIN_INTERVAL_SECONDS


def ping0_auto_retry() -> int:
    """被 Cloudflare 挡住后自动冷却重试的次数。"""
    raw = str(load_stack_env().get("PING0_AUTO_RETRY", "") or "").strip()
    try:
        return max(int(raw), 0) if raw else DEFAULT_PING0_AUTO_RETRY
    except ValueError:
        return DEFAULT_PING0_AUTO_RETRY


def ping0_retry_cooldown() -> int:
    """被挡后每次重试前冷却的秒数。"""
    raw = str(load_stack_env().get("PING0_RETRY_COOLDOWN_SECONDS", "") or "").strip()
    try:
        return max(int(raw), 0) if raw else DEFAULT_PING0_RETRY_COOLDOWN_SECONDS
    except ValueError:
        return DEFAULT_PING0_RETRY_COOLDOWN_SECONDS


_PING0_THROTTLE_LOCK = threading.Lock()
_ping0_last_request_at = 0.0


def _ping0_throttle() -> None:
    """访问 ping0.cc 前先拉开间隔：密集请求会招来整段出口的验证。"""
    global _ping0_last_request_at
    with _PING0_THROTTLE_LOCK:
        gap = ping0_min_interval()
        wait = gap - (time.time() - _ping0_last_request_at)
        if gap > 0 and wait > 0:
            log(f"节流：等待 {wait:.1f} 秒再访问 ping0.cc")
            time.sleep(wait)
        _ping0_last_request_at = time.time()


def probe_ping0_direct(proxy_name: str, probe_ip: str = "") -> dict[str, object]:
    """不经浏览器的直连检测：先把出口切到目标节点，再抓首页。

    被 Cloudflare 挡住时抛 Ping0CaptchaBlocked；节点不存在、找不到策略组这类
    问题照常抛 ValueError，不该被降级结果掩盖。
    """
    attempts = ping0_auto_retry() + 1
    # 必须先把出口切到目标节点，否则测的是当前默认线路
    with route_through_node(proxy_name):
        ip = probe_ip or _ping0_fetch_exit_ip(proxy_name)

        for attempt in range(attempts):
            _ping0_throttle()
            # 首页按出口 IP 渲染真实数据；/ip/{ip}/ 查询对代理出口只返回空壳页
            try:
                page_body = http_get_via_mihomo_proxy(PING0_HOME_URL, proxy_name, timeout=PING0_TIMEOUT_SECONDS)
            except ValueError as exc:
                if "需要验证码" not in str(exc):
                    raise
                blocked = Ping0CaptchaBlocked(ip, PING0_HOME_URL)
            else:
                try:
                    return parse_ping0_home_result(page_body)
                except ValueError as exc:
                    # 部分出口访问首页时会得到纯文本 IP，而不是 HTML 结果页。
                    # 这代表服务端没有提供风控数据，应继续走借道查询或备用数据源。
                    plain_ip = page_body.decode("utf-8", errors="replace").strip()
                    try:
                        ipaddress.ip_address(plain_ip)
                    except ValueError:
                        plain_ip = ""
                    if plain_ip:
                        blocked = Ping0CaptchaBlocked(plain_ip, PING0_HOME_URL)
                        ip = plain_ip
                        if attempt + 1 >= attempts:
                            raise blocked
                        cooldown = ping0_retry_cooldown() * (attempt + 1)
                        log(f"「{proxy_name}」首页只返回出口 IP，冷却 {cooldown} 秒后重试")
                        time.sleep(cooldown)
                        continue
                    # 空结果页说明被挡住了；别的解析问题要照常抛出来，别被降级结果盖住
                    if "验证码" not in str(exc) and "空结果页" not in str(exc):
                        raise
                    blocked = Ping0CaptchaBlocked(ip, PING0_HOME_URL)
            if attempt + 1 >= attempts:
                raise blocked
            # 挑战多半是刚才请求太密招来的，退避一会儿再试通常就过了
            cooldown = ping0_retry_cooldown() * (attempt + 1)
            log(f"「{proxy_name}」被 Cloudflare 挡住，冷却 {cooldown} 秒后重试")
            time.sleep(cooldown)
        raise Ping0CaptchaBlocked(ip, PING0_HOME_URL)  # pragma: no cover


def resolve_source_url(env: dict[str, str], *, allow_empty: bool = False) -> str:
    substore_name = env.get("SUBSTORE_SOURCE_NAME", "").strip()
    if substore_name:
        kind = env.get("SUBSTORE_SOURCE_KIND", "sub").strip() or "sub"
        if kind not in {"sub", "collection"}:
            if allow_empty:
                return ""
            raise ValueError(f"不支持的 SUBSTORE_SOURCE_KIND: {kind}")
        base_url = env.get("SUBSTORE_BASE_URL", DEFAULT_SUBSTORE_BASE_URL).rstrip("/")
        encoded_name = urllib.parse.quote(substore_name, safe="")
        if kind == "collection":
            return f"{base_url}/download/collection/{encoded_name}?target=ClashMeta"
        return f"{base_url}/download/{encoded_name}?target=ClashMeta"

    source_url = env.get("SUBSCRIPTION_URL", "").strip()
    if not source_url:
        if allow_empty:
            return ""
        raise ValueError("SUBSCRIPTION_URL 未配置")
    return source_url


def describe_source_transport(env: dict[str, str]) -> str:
    source_name = env.get("SUBSTORE_SOURCE_NAME", "").strip()
    if not source_name:
        return "独立订阅链接"
    source_kind = env.get("SUBSTORE_SOURCE_KIND", "sub").strip() or "sub"
    if source_kind == "collection":
        return "组合订阅"
    return "单条订阅"


def describe_parse_format(env: dict[str, str]) -> str:
    source_name = env.get("SUBSTORE_SOURCE_NAME", "").strip()
    if not source_name:
        return "Clash / Mihomo"
    return "ClashMeta（Clash）"


def load_direct_rules() -> list[str]:
    rules: list[str] = []
    if DIRECT_RULES_FILE.exists():
        for line in DIRECT_RULES_FILE.read_text(encoding="utf-8").splitlines():
            rule = line.split("#", 1)[0].strip()
            if not rule:
                continue
            if not re.fullmatch(r"DOMAIN(?:-SUFFIX)?,[a-zA-Z0-9.-]+", rule):
                raise ValueError(f"Invalid direct rule: {rule}")
            if rule not in rules:
                rules.append(rule)
    return rules


def get_device_access_info() -> dict[str, object]:
    suggested_host = ""
    try:
        # Selecting a route does not send a DNS request or any other UDP data.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("223.5.5.5", 53))
            address = ipaddress.ip_address(probe.getsockname()[0])
            if not address.is_loopback and not address.is_unspecified:
                suggested_host = str(address)
    except OSError:
        pass
    env = load_stack_env()
    return {
        "suggestedHost": suggested_host,
        "proxyPort": env.get("MIHOMO_MIXED_PORT", DEFAULT_MIHOMO_PROXY_PORT).strip() or DEFAULT_MIHOMO_PROXY_PORT,
        "pacPath": "/manage-api/proxy.pac",
    }


def build_proxy_pac(proxy_host: str, proxy_port: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9.-]+", proxy_host) or not 1 <= int(proxy_port) <= 65535:
        raise ValueError("Invalid PAC proxy address")
    rules = [rule.split(",", 1) for rule in load_direct_rules()]
    return (
        "function FindProxyForURL(url, host) {\n"
        "  host = host.toLowerCase().replace(/\\.$/, '');\n"
        f"  if (isPlainHostName(host) || host === {json.dumps(proxy_host.lower())} || /^(127\\.|10\\.|192\\.168\\.|172\\.(1[6-9]|2\\d|3[01])\\.|100\\.(6[4-9]|[7-9]\\d|1[01]\\d|12[0-7])\\.)/.test(host)) return 'DIRECT';\n"
        f"  var rules = {json.dumps(rules)};\n"
        "  for (var i = 0; i < rules.length; i++) {\n"
        "    var domain = rules[i][1].toLowerCase();\n"
        "    if (host === domain || (rules[i][0] === 'DOMAIN-SUFFIX' && dnsDomainIs(host, '.' + domain))) {\n"
        "      return 'DIRECT';\n"
        "    }\n"
        "  }\n"
        f"  return {json.dumps('PROXY ' + proxy_host + ':' + str(int(proxy_port)) + '; DIRECT')};\n"
        "}\n"
    )


def strip_direct_rules(text: str) -> str:
    return re.sub(
        r"(?m)^[ \t]*# local-direct-rules:start\n.*?^[ \t]*# local-direct-rules:end\n?",
        "",
        text.replace("\r\n", "\n"),
        flags=re.DOTALL,
    )


def apply_direct_rules_to_text(text: str) -> str:
    text = strip_direct_rules(text)
    rules = load_direct_rules()
    if not rules:
        return text

    header = re.search(r"(?m)^rules:[ \t]*(?:\[\][ \t]*)?(?:#[^\n]*)?(?:\n|$)", text)
    if header is None:
        raise ValueError("Direct rules require a block-style rules section")
    tail = text[header.end():]
    indent = "  "
    for line in tail.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        item = re.match(r"^([ \t]*)- ", line)
        if item:
            indent = item.group(1)
        break
    block = "\n".join(
        [f"{indent}# local-direct-rules:start"]
        + [f"{indent}- {rule},DIRECT" for rule in rules]
        + [f"{indent}# local-direct-rules:end"]
    )
    heading = header.group().replace("[]", "").rstrip("\n")
    return text[:header.start()] + heading + "\n" + block + "\n" + tail


def patch_config(raw_text: str, env: dict[str, str]) -> str:
    doc = parse_config(strip_direct_rules(raw_text))
    patch_environment(doc, env)
    return apply_direct_rules_to_text(dump_config(doc))


def patch_environment(doc: dict, env: dict[str, str]) -> None:
    for key in ("external-ui", "external-ui-url", "external-ui-name"):
        doc.pop(key, None)
    doc.update({
        "external-controller": env.get("CONTROLLER_ADDR", "").strip() or "0.0.0.0:19090",
        "secret": env.get("CONTROLLER_SECRET", "").strip() or "123456",
        "mixed-port": int(env.get("MIHOMO_MIXED_PORT") or 7890),
        "allow-lan": env.get("MIHOMO_ALLOW_LAN", "true").lower() == "true",
        "bind-address": env.get("MIHOMO_BIND_ADDRESS", "").strip() or "*",
        "ipv6": False,
        "geox-url": {"geoip": GEOIP_URL, "mmdb": MMDB_URL},
    })
    doc.setdefault("mode", env.get("MIHOMO_DEFAULT_MODE") or "global")


def render_subscription_config(body: bytes, env: dict[str, str], *, exported=False, groups=None) -> bytes:
    doc = parse_config(body)
    validate_config(doc, nodes_only=exported)
    if exported and "proxy-groups" not in doc:
        # Sub-Store ClashMeta exports contain nodes only. Do not borrow another source's rules.
        name = "Proxy"
        nodes = [p["name"] for p in doc.get("proxies", [])]
        while name in nodes:
            name += "-1"
        selector = {"name": name, "type": "select", "proxies": nodes}
        if doc.get("proxy-providers"):
            selector["use"] = list(doc["proxy-providers"])
        doc["proxy-groups"] = [selector]
        doc["rules"] = [f"MATCH,{name}"]
    doc.pop("x-stack-custom-groups", None)
    patch_environment(doc, env)
    apply_groups(doc, load_custom_proxy_groups() if groups is None else groups)
    rendered = apply_direct_rules_to_text(dump_config(doc)).encode()
    validate_rendered_config_snapshot(rendered)
    return rendered


def write_if_changed(path: Path, content: bytes) -> bool:
    if path.exists() and path.read_bytes() == content:
        return False
    atomic_write(path, content)
    return True


def normalize_runtime_config(content: bytes) -> bytes:
    text = content.decode("utf-8")
    normalized = SUBSCRIPTION_DISPLAY_NAME_PATTERN.sub(
        lambda match: f"{match.group('label')}{match.group('separator')}<dynamic>",
        text,
    )
    return normalized.encode("utf-8")


def ensure_rule_data_file(path: Path, url: str, label: str) -> bool:
    if path.exists() and path.stat().st_size > 0:
        size = path.stat().st_size
        detail = f"复用已有文件，{size} bytes"
        set_sync_stage_detail(detail)
        log(f"规则数据 {label}: {detail}")
        return False

    set_sync_stage_detail("本地文件缺失，正在下载")
    body = http_request(url, timeout=60)
    changed = write_if_changed(path, body)
    detail = f"下载完成，{len(body)} bytes"
    set_sync_stage_detail(detail)
    log(f"规则数据 {label}: {detail}")
    return changed


def get_controller_base_url(env: dict[str, str] | None = None) -> str:
    data = env if env is not None else load_stack_env()
    addr = (data.get("CONTROLLER_ADDR", "127.0.0.1:19090") or "127.0.0.1:19090").strip()
    host, _, port = addr.rpartition(":")
    if not host or host in {"0.0.0.0", "*", "::"}:
        host = "127.0.0.1"
    return f"http://{host}:{port or '19090'}"


def reload_mihomo(secret: str) -> None:
    env = load_stack_env()
    config_path = (env.get("MIHOMO_CONFIG_PATH") or MIHOMO_CONFIG_PATH).strip() or str(GENERATED_CONFIG_FILE)
    payload = json.dumps({"path": config_path}).encode("utf-8")
    http_request(
        f"{get_controller_base_url(env)}/configs?force=true",
        method="PUT",
        data=payload,
        headers={
            "Authorization": f"Bearer {secret}",
            "Content-Type": "application/json",
        },
    )


class StaleRequest(ValueError):
    pass


# Requests can reach ThreadingHTTPServer in a different order from lock acquisition.
# Only a successfully committed newer write invalidates an older queued request.
REQUEST_SEQUENCE = 0
COMMITTED_SEQUENCE = 0
APPLIED_DIGEST = None


@contextmanager
def writer():
    global REQUEST_SEQUENCE, COMMITTED_SEQUENCE
    with STATE_LOCK:
        REQUEST_SEQUENCE += 1
        ticket = REQUEST_SEQUENCE
    with SYNC_LOCK:
        if ticket <= COMMITTED_SEQUENCE:
            raise StaleRequest("已有更新的操作生效，请刷新后重试")
        yield ticket
        COMMITTED_SEQUENCE = ticket


def verify_controller(content: bytes, env: dict) -> None:
    expected = parse_config(content)
    base = get_controller_base_url(env)
    headers = {"Authorization": f"Bearer {expected['secret']}"}
    config = json.loads(http_request(base + "/configs", headers=headers))
    for key in ("mixed-port", "allow-lan", "mode"):
        if str(config.get(key)).lower() != str(expected[key]).lower():
            raise RuntimeError(f"Mihomo 重载校验失败：{key} 不一致")
    proxies = json.loads(http_request(base + "/proxies", headers=headers))["proxies"]
    for node in expected.get("proxies", []):
        if node["name"] not in proxies:
            raise RuntimeError(f"Mihomo 重载校验失败：缺少节点 {node['name']}")
    for group in expected["proxy-groups"]:
        runtime = proxies.get(group["name"], {})
        members = runtime.get("all") or []
        if not members or (group["type"] == "select" and runtime.get("now") not in members):
            raise RuntimeError(f"Mihomo 重载校验失败：策略组 {group['name']} 未生效")
        if not any(group.get(k) for k in ("use", "include-all", "include-all-proxies", "include-all-providers",
                                          "filter", "exclude-filter", "exclude-type")):
            if set(members) != set(group.get("proxies", [])):
                raise RuntimeError(f"Mihomo 重载校验失败：策略组 {group['name']} 成员不符")
    match = next((r.split(",")[1].strip() for r in reversed(expected["rules"])
                  if r.upper().startswith("MATCH,")), None)
    if match and final_match_target(json.loads(http_request(base + "/rules", headers=headers))["rules"]) != match:
        raise RuntimeError("Mihomo 重载校验失败：最终规则不一致")


def restore_files(originals: dict) -> None:
    failures = []
    for path, original in reversed(list(originals.items())):
        try:
            if original is None:
                path.unlink(missing_ok=True)
            else:
                atomic_write(path, original)
        except OSError as exc:
            failures.append(str(exc))
    if failures:
        raise RuntimeError("回滚文件失败：" + "，".join(failures))


def publish_config(env: dict, content: bytes, files: dict, *, force: bool, check=None) -> bool:
    """Called under the writer lock. Publish metadata last, after controller readback."""
    global APPLIED_DIGEST
    validate_rendered_config_snapshot(content)
    digest = hashlib.sha256(normalize_runtime_config(content)).hexdigest()
    secret = env.get("CONTROLLER_SECRET", "").strip() or "123456"
    originals = {}
    reload_started = False

    def replace(path, data):
        previous = path.read_bytes() if path.exists() else None
        if previous != data:
            atomic_write(path, data)
            originals[path] = previous

    with PING0_ROUTE_LOCK:
        try:
            if check:
                check()
            replace(GENERATED_CONFIG_FILE, content)
            if force or APPLIED_DIGEST != digest:
                reload_started = True
                reload_mihomo(secret)
                verify_controller(content, env)
                if check:
                    check()
            for path, data in files.items():
                replace(path, data)
            APPLIED_DIGEST = digest
            return reload_started
        except Exception as exc:
            APPLIED_DIGEST = None
            try:
                restore_files(originals)
                if reload_started and GENERATED_CONFIG_FILE.exists():
                    reload_mihomo(secret)
            except Exception as rollback:
                raise RuntimeError(f"应用失败：{exc}，回滚失败：{rollback}") from exc
            raise


def selected_source(payload: dict) -> tuple[str, str]:
    kind = (payload.get("kind") or "sub").strip()
    name = (payload.get("name") or "").strip()
    if kind not in {"sub", "collection"} or not name:
        raise ValueError("请指定有效的单条或组合订阅")
    return kind, name


def source_active(env: dict, kind: str, name: str, url: str = "") -> bool:
    if env.get("SUBSTORE_SOURCE_NAME"):
        return (env.get("SUBSTORE_SOURCE_KIND") or "sub", env["SUBSTORE_SOURCE_NAME"]) == (kind, name)
    return bool(url and kind == "sub" and env.get("SUBSCRIPTION_URL") == url)


def record_flow(name: str, headers: dict) -> None:
    try:
        data = extract_subscription_flow(headers)
        if data:
            cache_flow_result(name, data)
        else:
            mark_subscription_updated(name)
    except Exception as exc:
        log(f"流量缓存更新失败：{exc}")


def run_sync(trigger: str, payload: dict | None = None) -> dict:
    payload = payload or {}
    with writer() as ticket:
        started = time.monotonic()
        sync_id = f"{time.time_ns():x}-{ticket}"
        set_state(sync_id=sync_id, request_id=payload.get("requestId"), sync_trigger=trigger,
                  operation_label=get_sync_operation_label(trigger), last_status="running", last_error=None,
                  stage_history=[], stage_labels=[], sync_started_at=time.time(), sync_elapsed_ms=None,
                  current_stage="prepare", current_stage_index=1)
        log(f"同步 {sync_id} 开始 trigger={trigger}")
        try:
            with ExitStack() as undo:
                result = sync_locked(sync_id, trigger, payload, undo)
                undo.pop_all()
        except Exception as exc:
            elapsed = round((time.monotonic() - started) * 1000)
            set_state(last_status="error", last_error=redact_sensitive(exc), sync_elapsed_ms=elapsed)
            log(f"同步 {sync_id} 失败 total_ms={elapsed} error={exc}")
            raise
        elapsed = round((time.monotonic() - started) * 1000)
        timestamp = datetime.now(LOCAL_TIMEZONE).strftime("%Y-%m-%d %H:%M:%S")
        set_state(last_sync_at=timestamp, last_status="ok", last_error=None, sync_elapsed_ms=elapsed,
                  current_stage="complete", current_stage_label="完成", current_stage_detail=result["message"],
                  current_stage_index=SYNC_STAGE_TOTAL, current_stage_started_at=None)
        result.update(sync_elapsed_ms=elapsed, last_sync_at=timestamp)
        log(f"同步 {sync_id} 完成 total_ms={elapsed} message={result['message']}")
        return result


def sync_locked(sync_id: str, trigger: str, payload: dict, undo: ExitStack) -> dict:
    switching = trigger == "api-switch-local"
    importing = trigger == "api-import"
    inactive = False
    updates = {}
    headers = {}
    meta = {}
    raw = None
    title = ""
    created = False
    with sync_stage(sync_id, 1, "prepare", "读取来源"):
        initial = load_stack_env()
        if switching or trigger == "api-update":
            kind, name = selected_source(payload)
            updates = source_keys(kind, name)
        if importing:
            url = (payload.get("url") or "").strip()
            if urllib.parse.urlsplit(url).scheme not in ("https", "http") or not urllib.parse.urlsplit(url).hostname:
                raise ValueError("请输入有效的订阅链接")
            updates = source_keys(url=url)
        env = {**initial, **updates}
        target, version, exported = source_details(env)
        if trigger == "api-update":
            inactive = not source_active(initial, kind, name, target)
            trigger = "api-update-inactive" if inactive else "api-update-active"
            set_state(sync_trigger=trigger, operation_label="更新订阅")
        if switching:
            raw = read_snapshot(env, version)
        cached = raw is not None

    with sync_stage(sync_id, 2, "subscription", "读取本地快照" if cached else "下载订阅") as metrics:
        if not cached:
            try:
                raw, headers, meta = fetch_subscription_payload(target, timeout=30 if importing else 60, env=env)
            except ValueError:
                # Only automatic refresh can retain a matching offline copy.
                if trigger != "scheduled":
                    raise
                raw = read_snapshot(env, version)
                if raw is None:
                    raise
                cached = True
                meta = {"used_cached": True}
        if importing:
            validate_config(parse_config(raw))
            title = extract_subscription_display_name(headers) or derive_source_display_name(target)
            name, created = mirror_subscription(env, target, title, undo)
            updates = source_keys("sub", name)
            env.update(updates)
            resolved, version, exported = source_details(env)
            if exported:
                raw, headers, meta = fetch_subscription_payload(resolved, env=env)
            elif resolved != target:
                raise StaleRequest("导入期间订阅链接已变化")
            target = resolved
        set_sync_stage_detail(f"{len(raw)} bytes")

    def check():
        if load_stack_env() != initial or source_details(env)[1] != version:
            raise StaleRequest("同步期间来源或环境已变化，请重新操作")

    with sync_stage(sync_id, 3, "render", "生成配置"):
        content = render_subscription_config(raw, env, exported=exported)
    with sync_stage(sync_id, 4, "write-config", "校验候选配置"):
        check()
    geo_changed = False
    for index, (code, path, url, label) in enumerate((
        ("geoip", GEOIP_FILE, GEOIP_URL, "GeoIP"), ("mmdb", MMDB_FILE, MMDB_URL, "MMDB"),
        ("geosite", GEOSITE_FILE, GEOSITE_URL, "GeoSite"),
    ), 5):
        with sync_stage(sync_id, index, code, "检查 " + label):
            if not inactive:
                geo_changed |= ensure_rule_data_file(path, url, label)
    with sync_stage(sync_id, 8, "cache", "准备订阅快照"):
        path = snapshot_path(env)
        files = {path: snapshot_bytes(env, version, raw)}
        if switching or importing:
            files[STACK_LOCAL_ENV_FILE] = env_bytes(updates)
    with sync_stage(sync_id, 9, "reload", "更新快照" if inactive else "应用并校验 Mihomo"):
        if inactive:
            check()
            atomic_write(path, files[path])
            message = "订阅快照已更新，当前配置未切换"
        else:
            force = switching or importing or trigger == "api-update-active" or geo_changed
            reloaded = publish_config(env, content, files, force=force, check=check)
            message = "已应用并校验 Mihomo 配置" if reloaded else "运行配置未变化，跳过重载"
            if meta.get("used_cached"):
                message = "回源失败，使用同版本离线快照。" + message
            set_state(last_source_url=resolve_source_url(env))
        set_sync_stage_detail(message)
    with sync_stage(sync_id, 10, "metadata", "更新订阅状态"):
        name = env.get("SUBSTORE_SOURCE_NAME", "")
        kind = env.get("SUBSTORE_SOURCE_KIND") or "sub"
        if not cached and name and kind == "sub":
            record_flow(name, headers)
    return {"message": message, "applied": not inactive, "kind": kind, "name": name,
            "display_name": title, "created": created, "source_url": resolve_source_url(env),
            "used_local_rendered_config": cached, "bytes": len(raw),
            "fetch_elapsed_ms": metrics["elapsed_ms"], **meta}


def sync_once(*, trigger="manual") -> dict:
    return run_sync(trigger)


def switch_source(payload: dict) -> dict:
    result = run_sync("api-switch-local", payload)
    return {"source": {"mode": "substore", **result}, "sync": result,
            "used_local_rendered_config": result["used_local_rendered_config"]}


def update_source_url_and_sync(payload: dict) -> dict:
    result = run_sync("api-import", payload)
    return {"source": {"mode": "substore", **result}, "sync": result}


def update_source_snapshot(payload: dict) -> dict:
    result = run_sync("api-update", payload)
    return {**result, "sync": result}


def remove_source(payload: dict) -> dict:
    kind, name = selected_source(payload)
    with writer():
        env = load_stack_env()
        source = next((s for s in substore_list(env, kind) if s.get("name") == name), None)
        if not source:
            raise ValueError("订阅来源已失效，请刷新列表")
        url = (source.get("url") or "").strip()
        active = source_active(env, kind, name, url)
        path = snapshot_path({**env, **source_keys(kind, name)})
        originals = {}
        try:
            if path.exists():
                originals[path] = path.read_bytes()
                path.unlink()
            if active:
                originals[STACK_LOCAL_ENV_FILE] = STACK_LOCAL_ENV_FILE.read_bytes() if STACK_LOCAL_ENV_FILE.exists() else None
                save_stack_env(source_keys())
            endpoint = f"{substore_url(env)}/api/{kind}/{urllib.parse.quote(name, safe='')}"
            http_request(endpoint, method="DELETE", timeout=30)
        except Exception:
            restore_files(originals)
            raise
        if active:
            set_state(last_status="idle", last_source_url=None, last_error=None, current_stage=None)
        return {"kind": kind, "name": name, "active_cleared": active}


def get_custom_proxy_groups_payload() -> dict:
    return {"groups": load_custom_proxy_groups()}


def change_custom_group(payload: dict, *, delete: bool) -> dict:
    with writer():
        env = load_stack_env()
        current = GENERATED_CONFIG_FILE.read_bytes()
        doc = without_overrides(current.decode())
        groups = load_custom_proxy_groups()
        name = str(payload.get("name") or "").strip()
        updated = [g for g in groups if g["name"] != name]
        if delete:
            if len(updated) == len(groups):
                raise ValueError(f"自定义策略组不存在：{name}")
        else:
            group = validate_custom_proxy_group(payload, existing_custom_names={g["name"] for g in groups},
                                                native_names={g["name"] for g in doc["proxy-groups"]})
            updated.append(group)
        rendered = render_subscription_config(dump_config(doc).encode(), env, groups=updated)
        if not delete and name not in parse_config(rendered).get("x-stack-custom-groups", []):
            raise ValueError("当前订阅中没有该组的可用节点")
        files = {CUSTOM_PROXY_GROUPS_FILE: json.dumps({"groups": updated}, ensure_ascii=False, indent=2).encode()}
        publish_config(env, rendered, files, force=True)
        return {"changed": current != rendered, "groups": updated}


def save_custom_proxy_group(payload: dict) -> dict:
    return change_custom_group(payload, delete=False)


def delete_custom_proxy_group(payload: dict) -> dict:
    return change_custom_group(payload, delete=True)


def wait_for_substore(env: dict) -> None:
    # Check the service directly before touching the panel reverse proxy.
    internal = env.get("SUBSTORE_INTERNAL_URL")
    if not internal and substore_url(env) == DEFAULT_SUBSTORE_BASE_URL:
        internal = DEFAULT_SUBSTORE_INTERNAL_URL
    probe = {**env, "SUBSTORE_BASE_URL": internal} if internal else env
    for attempt in range(30):
        try:
            substore_list(probe, "sub", timeout=2)
            if substore_url(probe) != substore_url(env):
                substore_list(env, "sub", timeout=2)
            return
        except (OSError, ValueError, http.client.HTTPException):
            if attempt == 29:
                raise RuntimeError("Sub-Store 启动超时，请检查服务状态")
            time.sleep(1)


class SyncHandler(BaseHTTPRequestHandler):
    server_version = "MihomoSync/1.0"

    def _begin_request(self) -> None:
        self._request_started = time.monotonic()
        self._request_id = f"{int(time.time() * 1000):x}-{threading.get_ident()}"
        if self.command == "POST":
            path = urllib.parse.urlparse(self.path).path
            log(f"API {self._request_id} 开始 method={self.command} path={path}")

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        disconnected = False
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            disconnected = True
        if self.command == "POST" or status >= 400:
            elapsed_ms = round((time.monotonic() - getattr(self, "_request_started", time.monotonic())) * 1000)
            request_id = getattr(self, "_request_id", "unknown")
            path = urllib.parse.urlparse(self.path).path
            log(
                f"API {request_id} 结束 method={self.command} path={path} status={status} "
                f"elapsed_ms={elapsed_ms} client_disconnected={str(disconnected).lower()}"
            )

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b"{}"
        return json.loads(raw.decode("utf-8") or "{}")

    def do_GET(self) -> None:  # noqa: N802
        self._begin_request()
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/device-access":
            self._send_json(200, {"status": "success", "data": get_device_access_info()})
            return

        if parsed.path == "/proxy.pac":
            try:
                proxy_host = urllib.parse.urlsplit("//" + self.headers.get("Host", "")).hostname or ""
                proxy_port = load_stack_env().get("MIHOMO_MIXED_PORT", DEFAULT_MIHOMO_PROXY_PORT)
                body = build_proxy_pac(proxy_host, proxy_port).encode("utf-8")
            except ValueError as exc:
                self._send_json(400, {"status": "error", "message": str(exc)})
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ns-proxy-autoconfig")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return

        if parsed.path == "/status":
            try:
                env = load_stack_env()
                state = get_state()
                source_name = env.get("SUBSTORE_SOURCE_NAME", "").strip()
                source_url = resolve_source_url(env, allow_empty=True)
                response = {
                    "status": "success",
                    "data": {
                        "sync": state,
                        "config": {
                            "mode": "substore" if source_name else "remote",
                            "sourceKind": env.get("SUBSTORE_SOURCE_KIND", ""),
                            "sourceName": source_name,
                            "sourceUrl": source_url,
                            "configured": bool(source_url),
                            "sourceTransport": describe_source_transport(env),
                            "parseFormat": describe_parse_format(env),
                            "intervalSeconds": env.get("SYNC_INTERVAL_SECONDS", "300"),
                        },
                    },
                }
                self._send_json(200, response)
            except Exception as exc:  # noqa: BLE001
                self._send_json(500, {"status": "error", "message": redact_sensitive(exc)})
            return

        if parsed.path == "/sources":
            try:
                self._send_json(200, {"status": "success", "data": fetch_substore_sources()})
            except Exception as exc:  # noqa: BLE001
                self._send_json(503, {"status": "error", "message": redact_sensitive(exc)})
            return

        if parsed.path == "/flow-cache":
            try:
                self._send_json(200, {"status": "success", "data": get_cached_flow_overview()})
            except Exception as exc:  # noqa: BLE001
                self._send_json(500, {"status": "error", "message": redact_sensitive(exc)})
            return

        if parsed.path == "/custom-proxy-groups":
            try:
                self._send_json(200, {"status": "success", "data": get_custom_proxy_groups_payload()})
            except Exception as exc:  # noqa: BLE001
                self._send_json(500, {"status": "error", "message": redact_sensitive(exc)})
            return

        if parsed.path.startswith("/substore-flow/"):
            try:
                name = urllib.parse.unquote(parsed.path.removeprefix("/substore-flow/")).strip()
                if not name:
                    raise ValueError("name 不能为空")
                self._send_json(200, fetch_live_or_cached_flow(name))
            except ValueError as exc:
                self._send_json(400, {"status": "error", "message": str(exc)})
            except Exception as exc:  # noqa: BLE001
                self._send_json(500, {"status": "error", "message": str(exc)})
            return

        if parsed.path == "/proxy-geoip":
            try:
                query = urllib.parse.parse_qs(parsed.query)
                provider = (query.get("provider") or ["ipwho.is"])[0]
                payload = fetch_geoip_via_proxy(provider)
                self._send_json(200, {"status": "success", "provider": provider, "data": payload})
            except Exception as exc:  # noqa: BLE001
                self._send_json(500, {"status": "error", "message": str(exc)})
            return

        if parsed.path == "/proxy-latency":
            try:
                query = urllib.parse.parse_qs(parsed.query)
                target_url = (query.get("url") or [""])[0].strip()
                if not target_url:
                    raise ValueError("url 不能为空")
                payload = probe_latency_via_proxy(target_url)
                self._send_json(200, {"status": "success", "data": payload})
            except Exception as exc:  # noqa: BLE001
                self._send_json(500, {"status": "error", "message": str(exc)})
            return

        if parsed.path == "/proxy-ping0":
            try:
                query = urllib.parse.parse_qs(parsed.query)
                proxy_name = (query.get("proxy") or [""])[0].strip()
                fresh = (query.get("fresh") or [""])[0].strip().lower() in {"1", "true", "yes"}
                if not proxy_name:
                    raise ValueError("proxy 不能为空")
                self._send_json(
                    200,
                    {"status": "success", "data": probe_ping0_via_proxy(proxy_name, fresh=fresh)},
                )
            except ValueError as exc:
                self._send_json(400, {"status": "error", "message": str(exc)})
            except Exception as exc:  # noqa: BLE001
                self._send_json(500, {"status": "error", "message": str(exc)})
            return

        if parsed.path == "/proxy-exit-ip":
            try:
                query = urllib.parse.parse_qs(parsed.query)
                proxy_name = (query.get("proxy") or [""])[0].strip()
                if not proxy_name:
                    raise ValueError("proxy 不能为空")
                provider = (query.get("provider") or ["ping0"])[0]
                if provider == "cloudflare":
                    result = probe_proxy_exit_trace(proxy_name)
                elif provider == "ping0":
                    result = probe_proxy_exit_ip(proxy_name)
                else:
                    raise ValueError("不支持的出口检测源")
                self._send_json(200, {"status": "success", "data": result})
            except ValueError as exc:
                self._send_json(400, {"status": "error", "message": str(exc)})
            except Exception as exc:  # noqa: BLE001
                self._send_json(500, {"status": "error", "message": str(exc)})
            return

        if parsed.path == "/proxy-net-coffee":
            try:
                query = urllib.parse.parse_qs(parsed.query)
                ip = (query.get("ip") or [""])[0]
                self._send_json(200, {"status": "success", "data": lookup_net_coffee(ip)})
            except ValueError as exc:
                self._send_json(400, {"status": "error", "message": str(exc)})
            except Exception as exc:  # noqa: BLE001
                self._send_json(500, {"status": "error", "message": redact_sensitive(exc)})
            return

        if parsed.path == "/proxy-ping0-ip":
            try:
                query = urllib.parse.parse_qs(parsed.query)
                ip = (query.get("ip") or [""])[0].strip()
                fresh = (query.get("fresh") or [""])[0].strip().lower() in {"1", "true", "yes"}
                self._send_json(200, {"status": "success", "data": probe_ping0_for_ip(ip, fresh=fresh)})
            except ValueError as exc:
                self._send_json(400, {"status": "error", "message": str(exc)})
            except Exception as exc:  # noqa: BLE001
                self._send_json(500, {"status": "error", "message": str(exc)})
            return

        if parsed.path == "/proxy-ping0-cache":
            try:
                query = urllib.parse.parse_qs(parsed.query)
                proxy_name = (query.get("proxy") or [""])[0].strip()
                if not proxy_name:
                    results = {}
                    for name in ping0_exit_cache_read():
                        cached = probe_cached_ping0_for_proxy(name)
                        if cached is not None:
                            results[name] = cached
                    self._send_json(200, {"status": "success", "data": results})
                    return
                self._send_json(200, {"status": "success", "data": probe_cached_ping0_for_proxy(proxy_name) or {}})
            except ValueError as exc:
                self._send_json(400, {"status": "error", "message": str(exc)})
            return

        self._send_json(404, {"status": "error", "message": "Not Found"})

    def do_POST(self) -> None:  # noqa: N802
        self._begin_request()
        try:
            if self.path == "/ping0-cache-clear":
                removed = ping0_cache_clear()
                self._send_json(200, {"status": "success", "data": {"removed": removed}})
                return

            if self.path == "/sync":
                result = sync_once(trigger="api")
                self._send_json(200, {"status": "success", "data": result})
                return

            if self.path == "/source":
                payload = self._read_json()
                result = switch_source(payload)["source"]
                self._send_json(200, {"status": "success", "data": result})
                return

            if self.path == "/source-switch":
                payload = self._read_json()
                result = switch_source(payload)
                self._send_json(200, {"status": "success", "data": result})
                return

            if self.path == "/source-update":
                payload = self._read_json()
                result = update_source_snapshot(payload)
                self._send_json(200, {"status": "success", "data": result})
                return

            if self.path == "/source-url":
                payload = self._read_json()
                result = update_source_url_and_sync(payload)["source"]
                self._send_json(200, {"status": "success", "data": result})
                return

            if self.path == "/source-url-apply":
                payload = self._read_json()
                result = update_source_url_and_sync(payload)
                self._send_json(200, {"status": "success", "data": result})
                return

            if self.path == "/source-delete":
                payload = self._read_json()
                result = remove_source(payload)
                self._send_json(200, {"status": "success", "data": result})
                return

            if self.path == "/custom-proxy-groups":
                payload = self._read_json()
                result = save_custom_proxy_group(payload)
                self._send_json(200, {"status": "success", "data": result})
                return

            if self.path == "/custom-proxy-groups-delete":
                payload = self._read_json()
                result = delete_custom_proxy_group(payload)
                self._send_json(200, {"status": "success", "data": result})
                return

            self._send_json(404, {"status": "error", "message": "Not Found"})
        except StaleRequest as exc:
            self._send_json(409, {"status": "error", "message": str(exc)})
        except ValueError as exc:
            error = redact_sensitive(exc)
            self._send_json(400, {"status": "error", "message": error})
        except Exception as exc:  # noqa: BLE001
            error = redact_sensitive(exc)
            self._send_json(500, {"status": "error", "message": error})

    def log_message(self, format: str, *args) -> None:  # noqa: A003
        return


def loop_sync() -> None:
    idle_logged = False
    ready = False
    while True:
        env = load_stack_env()
        if not resolve_source_url(env, allow_empty=True):
            if not idle_logged:
                log("尚未配置订阅来源，等待用户在面板中填写订阅链接")
                idle_logged = True
        else:
            idle_logged = False
            try:
                if not ready and env.get("SUBSTORE_SOURCE_NAME"):
                    wait_for_substore(env)
                    ready = True
                sync_once(trigger="scheduled")
            except Exception as exc:  # noqa: BLE001
                error = redact_sensitive(exc)
                if not ready and env.get("SUBSTORE_SOURCE_NAME"):
                    with STATE_LOCK:
                        if STATE["last_status"] == "idle":
                            STATE.update(last_status="error", last_error=error)
                log(f"同步失败: {error}")

        env = load_stack_env()
        try:
            interval = int(env.get("SYNC_INTERVAL_SECONDS", "300"))
        except ValueError:
            interval = 300
        time.sleep(max(interval, 30))


def main() -> int:
    thread = threading.Thread(target=loop_sync, daemon=True)
    thread.start()
    server = ThreadingHTTPServer((SYNC_BIND_HOST, SYNC_API_PORT), SyncHandler)
    log(f"控制接口已监听 {SYNC_BIND_HOST}:{SYNC_API_PORT}")
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
