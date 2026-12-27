import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from unittest.mock import patch

from scripts import auto_sync
from scripts.auto_sync import (
    DEFAULT_PING0_CACHE_TTL_SECONDS,
    Ping0CaptchaBlocked,
    final_match_target,
    normalize_runtime_config,
    parse_ping0_home_result,
    parse_ping0_result,
    ping0_cache_clear,
    ping0_cache_lookup,
    ping0_cache_store,
    probe_ip_quality_fallback,
    probe_ping0_direct,
    probe_ping0_ip_page,
    probe_ping0_via_proxy,
    selection_plan,
)


class DeviceAccessInfoTest(unittest.TestCase):
    def test_discovers_lan_address_and_configured_proxy_port(self) -> None:
        with patch.object(auto_sync.socket, "socket") as factory, patch.object(
            auto_sync, "load_stack_env", return_value={"MIHOMO_MIXED_PORT": "17890", "CONTROLLER_SECRET": "private"}
        ):
            probe = factory.return_value.__enter__.return_value
            probe.getsockname.return_value = ("192.168.1.2", 40000)
            self.assertEqual(auto_sync.get_device_access_info(), {
                "suggestedHost": "192.168.1.2",
                "proxyPort": "17890",
                "pacPath": "/manage-api/proxy.pac",
            })
            probe.send.assert_not_called()
            probe.sendto.assert_not_called()

    def test_missing_route_still_allows_manual_address_entry(self) -> None:
        with patch.object(auto_sync.socket, "socket", side_effect=OSError("No route")), patch.object(
            auto_sync, "load_stack_env", return_value={}
        ):
            info = auto_sync.get_device_access_info()
            self.assertEqual(info["suggestedHost"], "")
            self.assertEqual(info["proxyPort"], "7890")

    def test_does_not_suggest_loopback_address_to_phone(self) -> None:
        with patch.object(auto_sync.socket, "socket") as factory, patch.object(auto_sync, "load_stack_env", return_value={}):
            factory.return_value.__enter__.return_value.getsockname.return_value = ("127.0.0.1", 40000)
            self.assertEqual(auto_sync.get_device_access_info()["suggestedHost"], "")


class DirectRulesTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.rules_file = Path(directory.name) / "direct-rules.list"
        self.rules_file.write_text("DOMAIN-SUFFIX,fqnovel.com\n", encoding="utf-8")
        patcher = patch.object(auto_sync, "DIRECT_RULES_FILE", self.rules_file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_direct_rules_precede_subscription_rules_and_preserve_other_sections(self) -> None:
        for indent in ("", "  ", "    "):
            with self.subTest(indent=indent):
                original_rules = f"{indent}- DOMAIN-SUFFIX,fqnovel.com,Proxy\n{indent}- MATCH,Proxy\n"
                text = "mode: rule\nrules: # subscription\n" + original_rules + "profile:\n  store-selected: true\n"
                result = auto_sync.apply_direct_rules_to_text(text)
                self.assertIn(f"{indent}- DOMAIN-SUFFIX,fqnovel.com,DIRECT\n", result)
                self.assertLess(result.index("fqnovel.com,DIRECT"), result.index("fqnovel.com,Proxy"))
                self.assertTrue(result.startswith("mode: rule\nrules: # subscription\n"))
                self.assertTrue(result.endswith(original_rules + "profile:\n  store-selected: true\n"))

    def test_cached_snapshot_replaces_old_rules_without_duplicates(self) -> None:
        text = "rules:\n  - MATCH,Proxy\n"
        first = auto_sync.apply_direct_rules_to_text(text)
        self.assertEqual(auto_sync.apply_direct_rules_to_text(first), first)
        self.rules_file.write_text("DOMAIN-SUFFIX,hongguoduanju.com\n", encoding="utf-8")
        updated = auto_sync.apply_direct_rules_to_text(first)
        self.assertNotIn("fqnovel.com", updated)
        self.assertEqual(updated.count("hongguoduanju.com,DIRECT"), 1)
        self.rules_file.write_text("# disabled\n", encoding="utf-8")
        self.assertEqual(auto_sync.apply_direct_rules_to_text(updated), text)

    def test_empty_rules_list_is_expanded(self) -> None:
        result = auto_sync.apply_direct_rules_to_text("rules: []\nprofile:\n  store-selected: true\n")
        self.assertNotIn("[]", result)
        self.assertIn("  - DOMAIN-SUFFIX,fqnovel.com,DIRECT\n", result)
        self.assertTrue(result.endswith("profile:\n  store-selected: true\n"))

    def test_subscription_patch_includes_direct_rules(self) -> None:
        result = auto_sync.patch_config("mode: rule\nrules:\n  - MATCH,Proxy\n", {})
        self.assertIn("mode: rule\n", result)
        self.assertLess(result.index("fqnovel.com,DIRECT"), result.index("MATCH,Proxy"))

    def test_invalid_rule_is_rejected_before_applying_config(self) -> None:
        self.rules_file.write_text("MATCH,Proxy\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Invalid direct rule"):
            auto_sync.apply_direct_rules_to_text("rules:\n  - MATCH,Proxy\n")

    @unittest.skipUnless(shutil.which("node"), "Node.js is required to evaluate PAC JavaScript")
    def test_pac_routes_listed_domains_without_proxying_from_the_phone(self) -> None:
        self.rules_file.write_text("DOMAIN-SUFFIX,fqnovel.com\nDOMAIN,p3-novel.byteimg.com\n", encoding="utf-8")
        pac = auto_sync.build_proxy_pac("192.168.1.2", "7890")
        checks = {
            "fqnovel.com": "DIRECT",
            "api5-normal-lf.fqnovel.com": "DIRECT",
            "API5-NORMAL-LF.FQNOVEL.COM.": "DIRECT",
            "p3-novel.byteimg.com": "DIRECT",
            "192.168.1.2": "DIRECT",
            "192.168.1.1": "DIRECT",
            "100.87.34.120": "DIRECT",
            "10.0.0.1": "DIRECT",
            "172.16.0.1": "DIRECT",
            "google.com": "PROXY 192.168.1.2:7890; DIRECT",
            "fakefqnovel.com": "PROXY 192.168.1.2:7890; DIRECT",
            "fqnovel.com.example.org": "PROXY 192.168.1.2:7890; DIRECT",
            "other.byteimg.com": "PROXY 192.168.1.2:7890; DIRECT",
            "other.p3-novel.byteimg.com": "PROXY 192.168.1.2:7890; DIRECT",
        }
        script = (
            "const vm = require('node:vm'); const assert = require('node:assert/strict');\n"
            "const context = vm.createContext({isPlainHostName: h => !h.includes('.'), "
            "dnsDomainIs: (h, d) => h.endsWith(d)});\n"
            f"vm.runInContext({json.dumps(pac)}, context);\n"
            f"for (const [host, expected] of Object.entries({json.dumps(checks)})) {{\n"
            "  assert.equal(context.FindProxyForURL('https://' + host + '/', host), expected, host);\n"
            "}\n"
        )
        result = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_pac_rejects_invalid_proxy_addresses(self) -> None:
        for host, port in (("", "7890"), ("host; DIRECT", "7890"), ("proxy.local", "0"), ("proxy.local", "65536")):
            with self.subTest(host=host, port=port), self.assertRaises(ValueError):
                auto_sync.build_proxy_pac(host, port)


class NormalizeRuntimeConfigTest(unittest.TestCase):
    def test_ignores_subscription_display_value_changes(self) -> None:
        before = """proxies:
    - { name: '剩余流量：923.45 GB', server: example.com, port: 443 }
proxy-groups:
    - { name: selector, type: select, proxies: ['剩余流量：923.45 GB', 套餐到期：长期有效] }
""".encode()
        after = """proxies:
    - { name: '剩余流量：923.44 GB', server: example.com, port: 443 }
proxy-groups:
    - { name: selector, type: select, proxies: ['剩余流量：923.44 GB', 套餐到期：2026-09-01] }
""".encode()

        self.assertEqual(normalize_runtime_config(before), normalize_runtime_config(after))

    def test_preserves_runtime_node_changes(self) -> None:
        before = """proxies:
    - { name: '剩余流量：923.45 GB', server: old.example.com, port: 443 }
""".encode()
        after = """proxies:
    - { name: '剩余流量：923.44 GB', server: new.example.com, port: 443 }
""".encode()

        self.assertNotEqual(normalize_runtime_config(before), normalize_runtime_config(after))


class Ping0ResultTest(unittest.TestCase):
    def test_parses_risk_and_ip_labels(self) -> None:
        body = """
        <div class="line line-iptype">
          <div class="name">IP &#31867;&#22411;</div>
          <div class="content"><span class="label orange">IDC&#26426;&#25151; IP</span></div>
        </div>
        <div class="line line-risk">
          <div class="content"><div class="riskitem riskcurrent"><span class="value">16%</span><span class="lab"> &#32431;&#20928;</span></div></div>
        </div>
        <div class="line line-nativeip">
          <div class="name">&#21407;&#29983; IP</div>
          <div class="content"><span class="label"> &#21407;&#29983; IP</span></div>
        </div>
        """.encode("utf-8")

        result = parse_ping0_result(body, "1.2.3.4")

        self.assertEqual(result["ip"], "1.2.3.4")
        self.assertEqual(result["risk"], 16)
        self.assertEqual(result["riskLabel"], "纯净")
        self.assertEqual(result["ipType"], "IDC机房 IP")
        self.assertTrue(result["native"])

    def test_rejects_captcha_page(self) -> None:
        with self.assertRaisesRegex(ValueError, "需要验证码"):
            parse_ping0_result(b'<div id="captcha-element"></div>', "1.2.3.4")




class Ping0IpPageLookupTest(unittest.TestCase):
    """目标出口被挡时借别的线路查 ping0 的「指定 IP」结果页。

    这个 URL 一旦在末尾多写一条斜杠，ping0 会直接打回 Cloudflare 挑战页
    （1357 字节的空壳），页面看起来「能打开」却永远读不到风控值。
    """

    def _stub(self, page: bytes):
        requested = {}

        def fake_get(url: str, timeout: int = 20) -> bytes:
            requested["url"] = url
            return page

        self.addCleanup(setattr, auto_sync, "_http_get_via_mihomo_port", auto_sync._http_get_via_mihomo_port)
        self.addCleanup(setattr, auto_sync, "_ping0_throttle", auto_sync._ping0_throttle)
        auto_sync._http_get_via_mihomo_port = fake_get
        auto_sync._ping0_throttle = lambda: None
        return requested

    IP_PAGE = """
    <script>window.ip = '1.2.3.4' window.loc = `美国 亚利桑那州 凤凰城`</script>
    <div class="line line-risk">
      <div class="name"><span>风控值</span></div>
      <div class="content"><div class="riskbar">
        <div class="riskitem riskcurrent" title="25-40 中性"><span class="value">31%</span><span class="lab"> 中性</span></div>
      </div></div>
    </div>
    """.encode("utf-8")

    def test_requests_url_without_trailing_slash(self) -> None:
        requested = self._stub(self.IP_PAGE)

        result = probe_ping0_ip_page("1.2.3.4")

        self.assertEqual(requested["url"], "https://ping0.cc/ip/1.2.3.4")
        self.assertEqual(result["url"], "https://ping0.cc/ip/1.2.3.4")
        self.assertEqual(result["risk"], 31)

    def test_rejects_page_rendered_for_another_ip(self) -> None:
        self._stub(self.IP_PAGE)

        with self.assertRaisesRegex(ValueError, "不是要查的"):
            probe_ping0_ip_page("9.9.9.9")

    def test_requires_ip(self) -> None:
        with self.assertRaisesRegex(ValueError, "没有出口 IP"):
            probe_ping0_ip_page("")


class SelectionPlanTest(unittest.TestCase):
    def setUp(self) -> None:
        self.proxies = {
            "GLOBAL": {"type": "Selector", "now": "一分机场", "all": ["DIRECT", "一分机场"]},
            "一分机场": {
                "type": "Selector",
                "now": "美国故障转移",
                "all": ["美国故障转移", "自动选择", "🇯🇵日本专线-0.1倍率"],
            },
            "美国故障转移": {"type": "Fallback", "now": "🇯🇵日本专线-0.1倍率", "all": ["🇯🇵日本专线-0.1倍率"]},
            "🇯🇵日本专线-0.1倍率": {"type": "Shadowsocks", "all": []},
        }
        self.rules = [{"type": "Match", "proxy": "一分机场"}]

    def test_uses_final_match_group_in_rule_mode(self) -> None:
        self.assertEqual(
            selection_plan(self.proxies, self.rules, "🇯🇵日本专线-0.1倍率", mode="rule"),
            [("一分机场", "🇯🇵日本专线-0.1倍率")],
        )

    def test_walks_nested_selectors_in_global_mode(self) -> None:
        self.assertEqual(
            selection_plan(self.proxies, self.rules, "🇯🇵日本专线-0.1倍率", mode="global"),
            [("GLOBAL", "一分机场"), ("一分机场", "🇯🇵日本专线-0.1倍率")],
        )

    def test_returns_empty_plan_for_unknown_node(self) -> None:
        self.assertEqual(selection_plan(self.proxies, self.rules, "不存在的节点", mode="rule"), [])

    def test_reads_final_match_target(self) -> None:
        self.assertEqual(final_match_target(self.rules), "一分机场")
        self.assertIsNone(final_match_target([]))


class Ping0HomeResultTest(unittest.TestCase):
    HOME_PAGE = """
    <script>
    window.ip = '2605:8340:0:5c::3' window.loc = `美国 亚利桑那州 凤凰城` window.rdns = ''
    </script>
    <div class="line line-risk">
      <div class="name"><span>风控值</span></div>
      <div class="content"><div class="riskbar">
        <div class="riskitem riskcurrent" title="25-40 中性"><span class="value">31%</span><span class="lab"> 中性</span></div>
      </div></div>
    </div>
    <div class="line asn">
      <div class="name"><span>ASN</span></div>
      <div class="content">AS14315</div>
    </div>
    <div class="line asnname">
      <div class="name"><span>ASN 所有者</span></div>
      <div class="content">IDC 1GSERVERS, LLC</div>
    </div>
    <div class="line line-iptype">
      <div class="name"><span>IP 类型</span></div>
      <div class="content">IDC机房 IP <a href="#">为什么双ISP还会显示"IDC机房IP"?</a></div>
    </div>
    <div class="line line-nativeip">
      <div class="name"><span>原生 IP</span></div>
      <div class="content"><span class="label">原生 IP</span></div>
    </div>
    <div class="line line-usecount">
      <div class="name"><span>共享人数</span></div>
      <div class="content">1000 - 10000 (高危)</div>
    </div>
    """.encode("utf-8")

    EMPTY_PAGE = """
    <script>window.ip = '' window.loc = `无法对该域名进行解析`</script>
    <div class="line line-risk">
      <div class="content"><div class="riskitem riskcurrent" title="0-15 极度纯净">
        <span class="value">0%</span><span class="lab"> 极度纯净</span></div></div>
    </div>
    """.encode("utf-8")

    def test_reads_real_risk_and_detail_fields(self) -> None:
        result = parse_ping0_home_result(self.HOME_PAGE)
        self.assertEqual(result["risk"], 31)
        self.assertEqual(result["riskLabel"], "中性")
        self.assertEqual(result["ip"], "2605:8340:0:5c::3")
        self.assertEqual(result["location"], "美国 亚利桑那州 凤凰城")
        self.assertEqual(result["asn"], "AS14315")
        self.assertEqual(result["ipType"], "IDC机房 IP")
        self.assertTrue(result["native"])

    def test_rejects_empty_page(self) -> None:
        with self.assertRaises(ValueError):
            parse_ping0_home_result(self.EMPTY_PAGE)

    def test_falls_back_to_native_label_for_ip_type(self) -> None:
        body = """
        <div class="line line-risk">
          <div class="content"><div class="riskitem riskcurrent"><span class="value">0%</span><span class="lab"> 极度纯净</span></div></div>
        </div>
        <div class="line line-nativeip">
          <div class="name">原生 IP</div>
          <div class="content"><span class="label orange">广播 IP</span></div>
        </div>
        """.encode("utf-8")
        result = parse_ping0_result(body, "203.10.98.186")
        self.assertEqual(result["risk"], 0)
        self.assertEqual(result["ipType"], "广播 IP")
        self.assertFalse(result["native"])


class Ping0FallbackAndFlowTest(unittest.TestCase):
    RESULT_PAGE = """
    <script>window.ip = '203.10.98.186'; window.loc = `日本 东京都 东京`; window.rdns = '';</script>
    <div class="line line-risk">
      <div class="content"><div class="riskitem riskcurrent"><span class="value">16%</span><span class="lab"> 纯净</span></div></div>
    </div>
    <div class="line line-nativeip">
      <div class="name">原生 IP</div>
      <div class="content"><span class="label orange">原生 IP</span></div>
    </div>
    """.encode("utf-8")

    CAPTCHA_PAGE = b'<!doctype html><div id="captcha-element" class="cf-turnstile"></div>'

    def test_ip_api_fallback_marks_hosting_as_degraded(self) -> None:
        payload = json.dumps({
            "status": "success",
            "query": "142.202.242.178",
            "country": "United States",
            "regionName": "Arizona",
            "city": "Phoenix",
            "as": "AS14315 1GSERVERS, LLC",
            "org": "1GSERVERS, LLC",
            "hosting": True,
            "proxy": False,
        }).encode("utf-8")
        with mock.patch("scripts.auto_sync._http_get_via_mihomo_port", return_value=payload):
            result = probe_ip_quality_fallback("142.202.242.178")
        self.assertTrue(result["degraded"])
        self.assertTrue(result["hosting"])
        self.assertFalse(result["native"])
        self.assertEqual(result["ipType"], "机房/数据中心 IP")
        self.assertNotIn("risk", result)

    def test_direct_hit_skips_ip_page_and_fallback(self) -> None:
        with mock.patch("scripts.auto_sync.ping0_cache_store"), mock.patch(
            "scripts.auto_sync.ping0_cache_lookup", return_value=None
        ), mock.patch(
            "scripts.auto_sync.probe_ping0_direct", return_value={"ip": "1.2.3.4", "risk": 31}
        ) as direct, mock.patch("scripts.auto_sync.probe_ip_quality_fallback") as fallback:
            result = probe_ping0_via_proxy("节点", fresh=True)
        direct.assert_called_once()
        fallback.assert_not_called()
        self.assertEqual(result["risk"], 31)

    def test_degrades_to_ip_api_when_direct_blocked(self) -> None:
        fallback_data = {"ip": "1.2.3.4", "degraded": True, "ipType": "机房/数据中心 IP"}
        with mock.patch("scripts.auto_sync.ping0_cache_store"), mock.patch(
            "scripts.auto_sync.ping0_cache_lookup", return_value=None
        ), mock.patch(
            "scripts.auto_sync.probe_ping0_direct", side_effect=Ping0CaptchaBlocked("1.2.3.4")
        ), mock.patch(
            "scripts.auto_sync.ping0_ip_page_lookup_enabled", return_value=False
        ), mock.patch(
            "scripts.auto_sync.probe_ip_quality_fallback", return_value=fallback_data
        ) as fallback:
            result = probe_ping0_via_proxy("节点", fresh=True)
        fallback.assert_called_once()
        self.assertTrue(result["degraded"])

    def test_direct_retries_after_captcha_then_succeeds(self) -> None:
        with mock.patch.dict(
            os.environ,
            {"PING0_AUTO_RETRY": "1", "PING0_RETRY_COOLDOWN_SECONDS": "0", "PING0_MIN_INTERVAL_SECONDS": "0"},
        ), mock.patch("scripts.auto_sync.route_through_node"), mock.patch(
            "scripts.auto_sync._ping0_fetch_exit_ip", return_value="203.10.98.186"
        ), mock.patch("scripts.auto_sync.time.sleep"), mock.patch(
            "scripts.auto_sync.http_get_via_mihomo_proxy",
            side_effect=[self.CAPTCHA_PAGE, self.RESULT_PAGE],
        ) as fetch:
            result = probe_ping0_direct("节点")
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(result["risk"], 16)

    def test_cache_roundtrip_and_clear(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "cache.json"
            with mock.patch.dict(os.environ, {"PING0_CACHE_PATH": str(cache_file)}):
                sample = {"ip": "203.10.98.186", "risk": 42, "riskLabel": "轻微风险", "native": False}
                ping0_cache_store(sample, alias_ip="2605:8340::3")
                self.assertEqual(ping0_cache_lookup("2605:8340::3")["risk"], 42)
                self.assertTrue(ping0_cache_lookup("203.10.98.186")["cached"])
                self.assertGreater(ping0_cache_clear(), 0)
                self.assertIsNone(ping0_cache_lookup("203.10.98.186"))

    def test_reload_mihomo_honors_configured_path_and_controller(self) -> None:
        fake_env = {
            "MIHOMO_CONFIG_PATH": r"C:\MihomoStack\config\generated.yaml",
            "CONTROLLER_ADDR": "127.0.0.1:29090",
        }
        with mock.patch("scripts.auto_sync.load_stack_env", return_value=fake_env), mock.patch(
            "scripts.auto_sync.http_request", return_value=b""
        ) as req:
            auto_sync.reload_mihomo("my-secret")
        self.assertEqual(req.call_args.args[0], "http://127.0.0.1:29090/configs?force=true")
        self.assertEqual(
            json.loads(req.call_args.kwargs["data"].decode("utf-8")),
            {"path": r"C:\MihomoStack\config\generated.yaml"},
        )
        self.assertEqual(req.call_args.kwargs["headers"]["Authorization"], "Bearer my-secret")


class FreshStartApiTest(unittest.TestCase):
    def _request_handler(self, path: str, env: dict[str, str], **patches):
        import threading
        import urllib.error
        import urllib.request
        from http.server import ThreadingHTTPServer

        server = ThreadingHTTPServer(("127.0.0.1", 0), auto_sync.SyncHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with mock.patch("scripts.auto_sync.load_stack_env", return_value=env):
                stack = [mock.patch(target, side_effect=value) if isinstance(value, Exception) else mock.patch(target, return_value=value) for target, value in patches.items()]
                for p in stack:
                    p.start()
                try:
                    try:
                        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as resp:
                            return resp.status, json.loads(resp.read().decode("utf-8"))
                    except urllib.error.HTTPError as exc:
                        return exc.code, json.loads(exc.read().decode("utf-8"))
                finally:
                    for p in reversed(stack):
                        p.stop()
        finally:
            server.shutdown()
            server.server_close()

    def test_resolve_source_url_allow_empty(self) -> None:
        self.assertEqual(auto_sync.resolve_source_url({}, allow_empty=True), "")
        self.assertEqual(auto_sync.resolve_source_url({"SUBSTORE_SOURCE_NAME": "x", "SUBSTORE_SOURCE_KIND": "bad"}, allow_empty=True), "")
        with self.assertRaisesRegex(ValueError, "SUBSCRIPTION_URL 未配置"):
            auto_sync.resolve_source_url({})

    def test_status_returns_200_json_when_unconfigured(self) -> None:
        status, body = self._request_handler("/status", {})
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "success")
        self.assertEqual(body["data"]["config"]["sourceUrl"], "")
        self.assertFalse(body["data"]["config"]["configured"])
        self.assertEqual(body["data"]["config"]["mode"], "remote")

    def test_readonly_endpoints_return_json_gracefully(self) -> None:
        status, body = self._request_handler("/flow-cache", {})
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "success")

        status, body = self._request_handler("/custom-proxy-groups", {})
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "success")
        self.assertIn("groups", body["data"])

        status, body = self._request_handler(
            "/sources",
            {},
            **{"scripts.auto_sync.fetch_substore_sources": {"subs": [], "collections": []}},
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["data"], {"subs": [], "collections": []})

        status, body = self._request_handler(
            "/sources",
            {},
            **{"scripts.auto_sync.fetch_substore_sources": OSError("Sub-Store starting")},
        )
        self.assertEqual(status, 503)
        self.assertEqual(body["status"], "error")
