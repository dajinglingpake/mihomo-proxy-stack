import copy
import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from scripts import auto_sync as sync


def document(name="alpha", indent=2):
    return f"""mode: rule
external-ui: stale
proxies:
{' ' * indent}- {{name: {name}, type: socks5, server: example.com, port: 1080}}
proxy-groups:
{' ' * indent}- {{name: Main, type: select, proxies: [{name}]}}
rules:
{' ' * indent}- MATCH,Main
""".encode()


class SourceTransactions(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.subs = [{"name": name, "url": f"https://test/{name}"} for name in ("alpha", "bravo")]
        self.collections = [{"name": "合集 :: A", "subscriptions": ["alpha"]}]
        self.running = {}
        self.paths = {
            key: self.directory / key for key in (
                "STACK_ENV_FILE", "STACK_LOCAL_ENV_FILE", "GENERATED_CONFIG_FILE",
                "CUSTOM_PROXY_GROUPS_FILE", "SUBSTORE_FLOW_CACHE_FILE", "DIRECT_RULES_FILE",
                "RENDERED_CONFIG_CACHE_DIR",
            )
        }
        self.start(patch.multiple(sync, **self.paths, APPLIED_DIGEST=None, STATE=copy.deepcopy(sync.STATE)))
        self.start(patch.dict(os.environ, {}, clear=True))
        self.start(patch.object(sync, "log"))
        self.start(patch.object(sync, "ensure_rule_data_file", return_value=False))
        self.listing = self.start(patch.object(sync, "substore_list", side_effect=self.list_sources))
        self.fetch = self.start(patch.object(sync, "fetch_subscription_payload", side_effect=self.download))
        self.http = self.start(patch.object(sync, "http_request", side_effect=self.controller))
        sync.STACK_ENV_FILE.write_text('SYNC_INTERVAL_SECONDS="300"\n')
        sync.GENERATED_CONFIG_FILE.write_bytes(document("old"))

    def start(self, mock):
        result = mock.start()
        self.addCleanup(mock.stop)
        return result

    def list_sources(self, env, kind, **kwargs):
        return copy.deepcopy(self.subs if kind == "sub" else self.collections)

    def download(self, target, **kwargs):
        return document(target.rsplit("/", 1)[1]), {}, {}

    def controller(self, url, *, method="GET", **kwargs):
        if method == "PUT":
            self.assertTrue(url.endswith("/configs?force=true"))
            self.running = sync.parse_config(sync.GENERATED_CONFIG_FILE.read_bytes())
            return b""
        if method == "DELETE":
            return b""
        if url.endswith("/configs"):
            return json.dumps(self.running).encode()
        if url.endswith("/proxies"):
            proxies = {node["name"]: {} for node in self.running["proxies"]}
            for g in self.running["proxy-groups"]:
                proxies[g["name"]] = {"all": g["proxies"], "now": g["proxies"][0]}
            return json.dumps({"proxies": proxies}).encode()
        if url.endswith("/rules"):
            return json.dumps({"rules": [{"type": "Match", "proxy": self.running["rules"][-1].split(",")[1]}]}).encode()
        raise AssertionError(url)

    def files(self):
        return {p.name: p.read_bytes() for p in self.directory.rglob("*") if p.is_file()}

    def switch(self, name="alpha"):
        return sync.switch_source({"kind": "sub", "name": name})

    def test_repeated_switch_forces_put_and_reads_back(self):
        self.switch()
        self.switch()
        self.assertEqual(self.fetch.call_count, 1)
        self.assertEqual([c.args[0].split("/")[-1] for c in self.http.call_args_list],
                         ["configs?force=true", "configs", "proxies", "rules"] * 2)

    def test_only_verified_version_can_skip(self):
        sync.save_stack_env(sync.source_keys("sub", "alpha"))
        sync.GENERATED_CONFIG_FILE.write_bytes(sync.render_subscription_config(document(), {}))
        sync.sync_once(trigger="scheduled")
        sync.sync_once(trigger="scheduled")
        self.assertEqual(self.http.call_count, 4)

    def test_no_local_file_creates_it_and_never_mutates_template(self):
        with patch.dict(os.environ, {"SUBSTORE_SOURCE_NAME": "old", "SUBSCRIPTION_URL": "old"}):
            self.switch()
            self.assertEqual(sync.STACK_ENV_FILE.read_text(), 'SYNC_INTERVAL_SECONDS="300"\n')
            self.assertTrue(sync.STACK_LOCAL_ENV_FILE.is_file())
            self.assertEqual(sync.load_stack_env()["SUBSTORE_SOURCE_NAME"], "alpha")
            self.assertEqual(sync.load_stack_env()["SUBSCRIPTION_URL"], "")

    def test_invalid_content_never_changes_files_or_calls_controller(self):
        before = self.files()
        for bad in (b"", b"<html>blocked", b"not a config", b"{}", b"proxies: [", b"proxies: []",
                    document().replace(b"[alpha]", b"[missing]"), document() + b"mode: global\n"):
            with self.subTest(body=bad), self.assertRaises(ValueError):
                sync.validate_subscription_response(bad, {})
            self.fetch.side_effect = None
            self.fetch.return_value = bad, {}, {}
            with self.assertRaises(ValueError):
                self.switch()
            self.assertEqual(self.files(), before)
        self.http.assert_not_called()

    def test_failed_reload_restores_all_files_and_retry_reloads(self):
        self.switch()
        before = self.files()
        self.http.side_effect = [RuntimeError("PUT failed"), b""]
        with self.assertRaisesRegex(RuntimeError, "PUT failed"):
            self.switch("bravo")
        self.assertEqual(self.files(), before)
        self.http.side_effect = self.controller
        self.switch("bravo")
        self.assertEqual(self.running["proxies"][0]["name"], "bravo")

    def test_controller_returning_old_nodes_rolls_back(self):
        self.switch()
        before = self.files()
        old = copy.deepcopy(self.running)
        def ignored_put(url, **kwargs):
            if kwargs.get("method") == "PUT":
                return b""
            return self.controller(url, **kwargs)
        self.http.side_effect = ignored_put
        with self.assertRaisesRegex(RuntimeError, "缺少节点"):
            self.switch("bravo")
        self.assertEqual(self.files(), before)
        self.assertEqual(self.running, old)
        self.assertEqual(sync.get_state()["last_status"], "error")

    def test_env_write_failure_after_reload_restores_runtime_and_snapshot(self):
        self.switch()
        before = self.files()
        write = sync.atomic_write
        def fail_env(path, data):
            if path == sync.STACK_LOCAL_ENV_FILE and b"bravo" in data:
                raise OSError("disk")
            write(path, data)
        with patch.object(sync, "atomic_write", side_effect=fail_env), self.assertRaises(OSError):
            self.switch("bravo")
        self.assertEqual(self.files(), before)
        self.assertEqual(self.running["proxies"][0]["name"], "alpha")

    def test_queued_switches_cannot_cross_write(self):
        entered = threading.Event()
        resume = threading.Event()
        def download(url, **kwargs):
            if url.endswith("alpha"):
                entered.set()
                self.assertTrue(resume.wait(5))
            return self.download(url)
        self.fetch.side_effect = download
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.switch)
            self.assertTrue(entered.wait(5))
            second = pool.submit(self.switch, "bravo")
            self.assertFalse(sync.STACK_LOCAL_ENV_FILE.exists())
            resume.set()
            first.result(5)
            second.result(5)
        self.assertEqual(sync.load_stack_env()["SUBSTORE_SOURCE_NAME"], "bravo")
        for name in ("alpha", "bravo"):
            env = sync.source_keys("sub", name)
            self.assertEqual(sync.read_snapshot(env, sync.source_details(env)[1]), document(name))

    def test_newer_commit_rejects_stale_ticket(self):
        with patch.object(sync, "COMMITTED_SEQUENCE", sync.REQUEST_SEQUENCE + 2):
            with self.assertRaises(sync.StaleRequest):
                self.switch()
        self.fetch.assert_not_called()

    def test_concurrent_external_edit_detected(self):
        before = self.files()
        def edit(target, **kwargs):
            self.subs[0]["url"] = "https://test/changed"
            return self.download(target)
        self.fetch.side_effect = edit
        with self.assertRaises(sync.StaleRequest):
            self.switch()
        self.assertEqual(self.files(), before)

    def test_changed_url_invalidates_snapshot_and_environment_always_reapplied(self):
        self.switch()
        sync.save_stack_env({"CONTROLLER_SECRET": "new-secret", "MIHOMO_ALLOW_LAN": "false",
                             "MIHOMO_BIND_ADDRESS": "127.0.0.1", "MIHOMO_MIXED_PORT": "12345"})
        self.assertTrue(self.switch()["used_local_rendered_config"])
        self.assertEqual(self.running["secret"], "new-secret")
        self.assertFalse(self.running["allow-lan"])
        self.assertEqual(self.running["mixed-port"], 12345)
        self.assertEqual(self.running["bind-address"], "127.0.0.1")
        self.assertNotIn("external-ui", self.running)
        self.subs[0]["url"] = "https://test/other"
        self.assertFalse(self.switch()["used_local_rendered_config"])
        self.assertEqual(self.running["proxies"][0]["name"], "other")

    def test_collection_version_tracks_members_and_export_wraps_nodes(self):
        payload = {"kind": "collection", "name": self.collections[0]["name"]}
        self.fetch.side_effect = None
        self.fetch.return_value = document().split(b"proxy-groups:")[0], {}, {}
        sync.switch_source(payload)
        self.assertIn("/download/collection/%E5%90%88%E9%9B%86%20%3A%3A%20A?", self.fetch.call_args.args[0])
        self.assertEqual(self.running["rules"], ["MATCH,Proxy"])
        self.collections[0]["subscriptions"].append("bravo")
        self.assertFalse(sync.switch_source(payload)["used_local_rendered_config"])
        self.subs[1]["url"] += "-new"
        self.assertFalse(sync.switch_source(payload)["used_local_rendered_config"])

    def test_inactive_update_does_not_write_runtime_or_current_source(self):
        self.switch()
        self.http.reset_mock()
        before = sync.GENERATED_CONFIG_FILE.read_bytes()
        self.assertFalse(sync.update_source_snapshot({"name": "bravo"})["applied"])
        self.assertEqual(sync.GENERATED_CONFIG_FILE.read_bytes(), before)
        self.assertEqual(sync.load_stack_env()["SUBSTORE_SOURCE_NAME"], "alpha")
        self.http.assert_not_called()
        self.assertTrue(self.switch("bravo")["used_local_rendered_config"])

    def test_delete_clears_all_source_keys_and_returns_bool(self):
        self.switch()
        sync.save_stack_env({"SUBSCRIPTION_URL": "https://test/old"})
        self.assertIs(sync.remove_source({"name": "bravo"})["active_cleared"], False)
        self.assertIs(sync.remove_source({"name": "alpha"})["active_cleared"], True)
        self.assertEqual(sync.resolve_source_url(sync.load_stack_env(), allow_empty=True), "")

    def test_delete_failure_restores_source(self):
        self.switch()
        before = self.files()
        self.http.side_effect = OSError("DELETE failed")
        with self.assertRaises(OSError):
            sync.remove_source({"name": "alpha"})
        self.assertEqual(self.files(), before)

    def test_group_yaml_handles_both_indents_and_section_order(self):
        for indent in (2, 4):
            raw = document(indent=indent).replace(b"rules:", b"dns: {enable: false}\nrules:")
            group = dict(name="west, [test]", type="select", sourceGroup="Main", proxies=["alpha", "missing"])
            text = sync.apply_custom_proxy_groups_to_text(raw.decode(), [group])
            doc = sync.parse_config(text)
            self.assertEqual(doc["proxy-groups"][0]["proxies"][0], group["name"])
            self.assertEqual(doc["proxy-groups"][1]["proxies"], ["alpha"])
            self.assertEqual(sync.parse_config(sync.apply_custom_proxy_groups_to_text(text, [])),
                             sync.parse_config(raw))

    def test_group_reload_failure_restores_overrides(self):
        self.switch()
        group = dict(name="Custom", type="select", sourceGroup="Main", proxies=["alpha"])
        sync.save_custom_proxy_group(group)
        before = self.files()
        self.http.side_effect = [RuntimeError("rejected"), b""]
        with self.assertRaises(RuntimeError):
            sync.delete_custom_proxy_group(group)
        self.assertEqual(self.files(), before)

    def test_invalid_source_and_startup_retry(self):
        with self.assertRaisesRegex(ValueError, "失效"):
            self.switch("gone")
        self.fetch.assert_not_called()
        self.listing.reset_mock()
        self.listing.side_effect = [OSError(), OSError(), [], []]
        with patch.object(sync.time, "sleep") as sleep:
            sync.wait_for_substore({})
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(sync.substore_url(self.listing.call_args_list[0].args[0]), sync.DEFAULT_SUBSTORE_INTERNAL_URL)
        self.assertEqual(sync.substore_url(self.listing.call_args.args[0]), sync.DEFAULT_SUBSTORE_BASE_URL)

    def test_title_change_only_patches_display_fields(self):
        self.http.side_effect = None
        self.http.return_value = b""
        self.subs[0]["process"] = [{"custom": True}]
        sync.mirror_subscription({}, self.subs[0]["url"], "New", sync.ExitStack())
        self.assertEqual(self.http.call_count, 1)
        self.assertEqual(self.http.call_args.kwargs["method"], "PATCH")
        self.assertEqual(set(json.loads(self.http.call_args.kwargs["data"])), {"displayName", "display-name"})
        self.assertTrue(sync.source_details(sync.source_keys("sub", "alpha"))[2])

    def test_import_failure_removes_new_mirror_and_restores_files(self):
        before = self.files()
        def fake_substore(url, method="GET", **kwargs):
            if method == "POST":
                self.subs.append(json.loads(kwargs["data"]))
            elif method == "DELETE":
                self.subs.pop()
            elif method == "PUT":
                if sync.GENERATED_CONFIG_FILE.read_bytes() != document("old"):
                    raise RuntimeError("rejected")
            return b""
        self.http.side_effect = fake_substore
        with self.assertRaisesRegex(RuntimeError, "rejected"):
            sync.update_source_url_and_sync({"url": "https://new.test/third"})
        self.assertEqual(self.files(), before)
        self.assertEqual(len(self.subs), 2)

    def test_failed_download_does_not_apply_custom_group_before_validation(self):
        sync.save_stack_env(sync.source_keys("sub", "alpha"))
        sync.CUSTOM_PROXY_GROUPS_FILE.write_text(json.dumps({"groups": [
            {"name": "New", "proxies": ["old"], "type": "select", "sourceGroup": "Main"},
        ]}))
        before = self.files()
        self.fetch.side_effect = ValueError("offline")
        with self.assertRaises(ValueError):
            sync.sync_once(trigger="scheduled")
        self.assertEqual(self.files(), before)
        self.http.assert_not_called()

    def test_scheduled_offline_reuse_cannot_cross_source_versions(self):
        self.switch()
        self.fetch.side_effect = ValueError("offline")
        self.assertTrue(sync.sync_once(trigger="scheduled")["used_cached"])
        self.subs[0]["url"] += "-new"
        with self.assertRaisesRegex(ValueError, "offline"):
            sync.sync_once(trigger="scheduled")

    def test_scheduled_and_custom_changes_serialize_with_switch(self):
        self.switch()
        entered, resume = threading.Event(), threading.Event()
        def slow_fetch(url, **kwargs):
            entered.set()
            self.assertTrue(resume.wait(5))
            return self.download(url)
        self.fetch.side_effect = slow_fetch
        with ThreadPoolExecutor(2) as pool:
            scheduled = pool.submit(sync.sync_once, trigger="scheduled")
            self.assertTrue(entered.wait(5))
            change = pool.submit(sync.save_custom_proxy_group, {
                "name": "Local", "type": "select", "sourceGroup": "Main", "proxies": ["alpha"],
            })
            self.assertFalse(sync.CUSTOM_PROXY_GROUPS_FILE.exists())
            resume.set()
            scheduled.result(5)
            change.result(5)
        self.assertIn("Local", self.running["x-stack-custom-groups"])
        self.switch("bravo")
        self.assertNotIn("Local", self.running["proxy-groups"][0]["proxies"])
        self.switch()
        self.assertIn("Local", self.running["proxy-groups"][0]["proxies"])

    def test_real_cli_delegates_to_single_api(self):
        import subprocess
        import shutil
        from http.server import BaseHTTPRequestHandler, HTTPServer
        scripts = self.directory / "scripts"
        scripts.mkdir()
        for script in ("use-substore-source.sh", "update-subscription.sh"):
            shutil.copy2(Path("scripts") / script, scripts / script)
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"data":{"sync":{"message":"ok"}}}')
            def log_message(self, *args):
                pass
        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                for args in [["scripts/use-substore-source.sh", "collection", "合集 :: A"], ["scripts/update-subscription.sh"]]:
                    subprocess.run(["bash", *args], cwd=self.directory, env={"SYNC_API_PORT": str(server.server_port)},
                                   check=True, capture_output=True, timeout=5)
            finally:
                server.shutdown()
                worker.join()
        self.assertEqual(requests, [("/source-switch", {"kind": "collection", "name": "合集 :: A"}), ("/sync", {})])

    def test_remote_upgrade_excludes_machine_state(self):
        import re
        import subprocess
        source = Path("scripts/upgrade-remote-mihomo.sh").read_text()
        patterns = re.findall(r"--exclude '([^']+)'", source.split("sync_project() {")[1].split("sync_panel_files() {")[0])
        personal = ("config/generated.yaml", "config/cache.db", "config/stack.local.env", "config/stack.env",
                    "config/proxy-group-overrides.local.json", ".env", "sub-store-data/sub-store.json",
                    "sub-store-data/rendered-config-cache/key.json", "config/.generated.yaml.123.tmp")
        for rel in (*personal, "config/base.yaml", "scripts/auto_sync.py"):
            path = self.directory / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        archive = subprocess.run(["tar", *["--exclude=" + p for p in patterns], "-cf", "-", "."],
                                 cwd=self.directory, capture_output=True, check=True)
        entries = subprocess.check_output(["tar", "-tf", "-"], input=archive.stdout).decode().splitlines()
        for rel in personal:
            self.assertNotIn("./" + rel, entries)
        self.assertIn("./config/base.yaml", entries)
        self.assertIn("./scripts/auto_sync.py", entries)

    def test_malformed_groups_and_rules_are_rejected(self):
        for raw in (document().replace(b"[alpha]", b"[Main]"), document().replace(b"[alpha]", b"[]"),
                    document().replace(b"MATCH,Main", b"MATCH,missing")):
            with self.assertRaises(ValueError):
                sync.render_subscription_config(raw, {})

    def test_atomic_environment_keeps_quotes_permissions_and_old_file_on_replace_error(self):
        sync.save_stack_env(sync.source_keys("sub", "quote'"))
        path = sync.STACK_LOCAL_ENV_FILE
        path.chmod(0o640)
        sync.save_stack_env({"CONTROLLER_ADDR": "localhost:19090"})
        self.assertEqual(sync.load_stack_env()["SUBSTORE_SOURCE_NAME"], "quote'")
        if os.name == "posix":
            self.assertEqual(path.stat().st_mode & 0o777, 0o640)
        before = self.files()
        with patch.object(sync.os, "replace", side_effect=OSError("busy")), self.assertRaises(OSError):
            sync.save_stack_env(sync.source_keys())
        self.assertEqual(self.files(), before)

    def test_mislabeled_yaml_is_accepted_but_html_and_invalid_data_are_not(self):
        headers = {"content-type": "text/html; charset=UTF-8"}
        sync.validate_subscription_response(document(), headers)
        for body in (b"  <!DOCTYPE html><html>blocked</html>", b"not YAML", b"proxies: []"):
            with self.subTest(body=body), self.assertRaises(ValueError):
                sync.validate_subscription_response(body, headers)
