"""个人版核心逻辑测试：备份恢复、端口顺延、已接入智能体地址检查。

运行：python -m unittest discover -s tests -v
"""

import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

import agent_catalog  # noqa: E402
import data_tools  # noqa: E402
import extra_agents  # noqa: E402
import server_manager  # noqa: E402

EMBEDDING = data_tools.embedding_signature("text-embedding-3-large", 3072)


def make_workspace(root: Path) -> Path:
    workspace = root / "data"
    (workspace / "viking" / "memories").mkdir(parents=True)
    (workspace / "viking" / "memories" / "a.md").write_text("记忆甲", encoding="utf-8")
    (workspace / "vectordb" / "context").mkdir(parents=True)
    (workspace / "vectordb" / "context" / "index.bin").write_bytes(b"\x01\x02")
    (workspace / ".openviking.lock").write_text("lock")
    return workspace


class UserProfileEnvMixin:
    """把 USERPROFILE 指向临时目录，避免测试读写真实的用户配置。"""

    def use_temp_home(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        previous = os.environ.get("USERPROFILE")
        os.environ["USERPROFILE"] = tmp.name

        def restore():
            if previous is None:
                os.environ.pop("USERPROFILE", None)
            else:
                os.environ["USERPROFILE"] = previous

        self.addCleanup(restore)
        return Path(tmp.name)


class BackupRestoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.workspace = make_workspace(self.root)
        self.archive = self.root / "backup.zip"

    def test_export_skips_lock_file_and_records_embedding(self):
        result = data_tools.export_backup(self.workspace, self.archive, EMBEDDING)
        self.assertTrue(result["ok"])
        with zipfile.ZipFile(self.archive) as archive:
            names = archive.namelist()
            manifest = json.loads(archive.read(data_tools.MANIFEST_NAME))
        self.assertNotIn("data/.openviking.lock", names)
        self.assertIn("data/viking/memories/a.md", names)
        self.assertEqual(manifest["embedding"], EMBEDDING)

    def test_restore_replaces_workspace_and_keeps_previous(self):
        data_tools.export_backup(self.workspace, self.archive, EMBEDDING)
        (self.workspace / "viking" / "memories" / "a.md").write_text("已被改坏", encoding="utf-8")
        result = data_tools.restore_backup(self.archive, self.workspace, EMBEDDING)
        self.assertTrue(result["ok"])
        self.assertFalse(result["needs_reindex"])
        self.assertEqual((self.workspace / "viking" / "memories" / "a.md").read_text(encoding="utf-8"), "记忆甲")
        self.assertTrue((self.workspace / "vectordb" / "context" / "index.bin").is_file())
        previous = Path(result["previous"])
        self.assertEqual((previous / "viking" / "memories" / "a.md").read_text(encoding="utf-8"), "已被改坏")

    def test_restore_drops_vectors_when_embedding_differs(self):
        data_tools.export_backup(self.workspace, self.archive, EMBEDDING)
        other = data_tools.embedding_signature("another-model", 1024)
        result = data_tools.restore_backup(self.archive, self.workspace, other)
        self.assertTrue(result["ok"])
        self.assertTrue(result["needs_reindex"])
        self.assertFalse((self.workspace / "vectordb").exists())
        self.assertTrue((self.workspace / "viking" / "memories" / "a.md").is_file())

    def test_restore_rejects_path_traversal_and_keeps_data(self):
        evil = self.root / "evil.zip"
        with zipfile.ZipFile(evil, "w") as archive:
            archive.writestr(data_tools.MANIFEST_NAME, json.dumps({"format": data_tools.BACKUP_FORMAT}))
            archive.writestr("data/../../escaped.txt", "x")
        result = data_tools.restore_backup(evil, self.workspace, EMBEDDING)
        self.assertFalse(result["ok"])
        self.assertFalse((self.root.parent / "escaped.txt").exists())
        self.assertTrue((self.workspace / "viking").is_dir())

    def test_restore_rejects_non_backup_zip(self):
        plain = self.root / "plain.zip"
        with zipfile.ZipFile(plain, "w") as archive:
            archive.writestr("readme.txt", "hi")
        self.assertFalse(data_tools.restore_backup(plain, self.workspace, EMBEDDING)["ok"])

    def test_restore_rejects_drive_letter_in_inner_segment(self):
        evil = self.root / "drive.zip"
        with zipfile.ZipFile(evil, "w") as archive:
            archive.writestr(data_tools.MANIFEST_NAME, json.dumps({"format": data_tools.BACKUP_FORMAT}))
            archive.writestr("data/C:/escaped.txt", "x")
        result = data_tools.restore_backup(evil, self.workspace, EMBEDDING)
        self.assertFalse(result["ok"])
        self.assertTrue((self.workspace / "viking").is_dir())

    def test_archive_vector_index_renames_directory(self):
        archived = data_tools.archive_vector_index(self.workspace)
        self.assertIsNotNone(archived)
        self.assertFalse((self.workspace / "vectordb").exists())
        self.assertTrue((archived / "context" / "index.bin").is_file())
        self.assertIsNone(data_tools.archive_vector_index(self.workspace))


class ExportBackupFlowTest(UserProfileEnvMixin, unittest.TestCase):
    """导出备份：没有数据时不停服务、不弹窗直接说明；有数据时写出可恢复的备份包。"""

    def setUp(self):
        self.home = self.use_temp_home()
        self.manager = server_manager.ServerManager(log_dir=self.home / "logs")
        self.events = []
        self.manager.stop = lambda *a, **k: self.events.append("stop")
        self.manager.start = lambda **k: self.events.append("start") or True
        self.manager.wait_ready = lambda *a, **k: True
        original = server_manager.is_server_healthy
        server_manager.is_server_healthy = lambda *a, **k: False
        self.addCleanup(setattr, server_manager, "is_server_healthy", original)

    def test_fresh_install_without_data_explains_and_keeps_service_untouched(self):
        result = self.manager.export_backup(str(self.home / "out.zip"))
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], server_manager.NO_BACKUP_DATA_MESSAGE)
        self.assertEqual(self.events, [])
        self.assertFalse((self.home / "out.zip").exists())

    def test_export_with_data_writes_restorable_archive(self):
        workspace = server_manager.resolve_workspace_path(self.manager.read_settings()["workspace"])
        (workspace / "viking" / "memories").mkdir(parents=True)
        (workspace / "viking" / "memories" / "a.md").write_text("记忆甲", encoding="utf-8")
        destination = self.home / "custom dir" / "out.zip"  # 自定义目录（含空格、尚不存在）
        result = self.manager.export_backup(str(destination))
        self.assertTrue(result["ok"], result)
        self.assertTrue(data_tools.inspect_backup(destination)["files"] >= 1)


class ConfigSafetyTest(UserProfileEnvMixin, unittest.TestCase):
    """配置文件损坏时必须保留原内容，不能被默认值静默覆盖。"""

    def test_corrupt_ov_conf_is_backed_up_before_fallback(self):
        home = self.use_temp_home()
        conf_path = server_manager.ov_conf_path()
        conf_path.parent.mkdir(parents=True, exist_ok=True)
        conf_path.write_text("{ 损坏的 json", encoding="utf-8")
        self.assertEqual(server_manager.load_ov_conf(), {})
        backups = list(conf_path.parent.glob(f"{conf_path.name}.corrupt-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), "{ 损坏的 json")
        self.assertTrue(str(conf_path).startswith(str(home)))

    def test_corrupt_workbuddy_approvals_are_not_overwritten(self):
        home = self.use_temp_home()
        approvals = home / ".workbuddy" / "mcp-approvals.json"
        approvals.parent.mkdir(parents=True)
        approvals.write_text("{ 损坏", encoding="utf-8")
        ok, already = extra_agents.approve_workbuddy_server("http://127.0.0.1:1933/mcp")
        self.assertEqual((ok, already), (False, False))
        self.assertEqual(approvals.read_text(encoding="utf-8"), "{ 损坏")


class AppVersionTest(unittest.TestCase):
    """版本号唯一来源是 app\\VERSION：安装包和界面都读它，格式错了会让包名和界面显示不一致。"""

    def test_version_file_is_semver_and_installer_reads_it(self):
        import re
        self.assertRegex(server_manager.read_app_version(), r"^\d+\.\d+\.\d+$")
        iss = (Path(__file__).resolve().parent.parent / "packaging" / "openviking-personal.iss").read_text(encoding="utf-8-sig")
        self.assertIn("app\\VERSION", iss)  # 安装脚本必须读同一个文件，不能再写死版本号
        self.assertIsNone(re.search(r'#define AppVersion "\d', iss))


class ChangelogTest(unittest.TestCase):
    """更新日志页的数据来自 app\\更新日志.md：按版本、分类解析，且当前版本必须有记录。"""

    def test_parse_changelog_groups_items_and_ignores_other_lines(self):
        text = "# 更新日志\n- 标题外的条目\n## 0.2.0（2026-01-02）\n说明文字\n### 修复\n- 问题一\n## 0.1.0\n### 新功能\n- 功能一\n"
        self.assertEqual(server_manager.parse_changelog(text), [
            {"version": "0.2.0", "date": "2026-01-02", "sections": [{"title": "修复", "items": ["问题一"]}]},
            {"version": "0.1.0", "date": "", "sections": [{"title": "新功能", "items": ["功能一"]}]},
        ])

    def test_shipped_changelog_covers_current_version(self):
        versions = [release["version"] for release in server_manager.read_changelog()]
        self.assertIn(server_manager.read_app_version(), versions)
        self.assertNotIn("版本号", versions)  # 维护说明里的示例标题不能被当成版本


class StableNodeTest(UserProfileEnvMixin, unittest.TestCase):
    """智能体配置用的 node 副本：放在安装目录之外，升级覆盖安装时才不会被开着的会话占用。"""

    def setUp(self):
        self.home = self.use_temp_home()
        self.runtime = self.home / "install" / "runtime"
        (self.runtime / "node").mkdir(parents=True)
        self.source = self.runtime / "node" / "node.exe"
        self.source.write_bytes(b"node-v1")
        previous = os.environ.get("OV_PERSONAL_RUNTIME")
        os.environ["OV_PERSONAL_RUNTIME"] = str(self.runtime)
        self.addCleanup(lambda: os.environ.pop("OV_PERSONAL_RUNTIME") if previous is None
                        else os.environ.__setitem__("OV_PERSONAL_RUNTIME", previous))

    def test_copy_lives_outside_install_dir(self):
        node = server_manager.ensure_stable_node()
        self.assertEqual(node, server_manager.stable_node_path())
        self.assertEqual(node.read_bytes(), b"node-v1")
        self.assertFalse(str(node).startswith(str(self.runtime)))

    def test_copy_is_refreshed_when_runtime_node_changes(self):
        server_manager.ensure_stable_node()
        self.source.write_bytes(b"node-v2-longer")
        self.assertEqual(server_manager.ensure_stable_node().read_bytes(), b"node-v2-longer")

    def test_locked_copy_keeps_old_one_and_leaves_no_temp_file(self):
        server_manager.ensure_stable_node()
        self.source.write_bytes(b"node-v2-longer")
        original_replace = os.replace
        os.replace = lambda *a, **k: (_ for _ in ()).throw(PermissionError("正在被会话占用"))
        self.addCleanup(setattr, os, "replace", original_replace)
        node = server_manager.ensure_stable_node()
        self.assertEqual(node.read_bytes(), b"node-v1")  # 副本被占用更新不了，沿用旧副本
        self.assertEqual(list(node.parent.glob("*.new")), [])

    def test_installer_path_puts_copy_before_runtime_node(self):
        copy = server_manager.ensure_stable_node()
        manager = server_manager.ServerManager(log_dir=self.home / "logs")
        parts = manager.build_env(node=copy)["PATH"].split(os.pathsep)
        self.assertEqual(parts[0], str(copy.parent))
        self.assertIn(str(self.source.parent), parts)  # 运行时 node 目录仍在 PATH 里，只是排在后面


class DefaultGatewayTest(UserProfileEnvMixin, unittest.TestCase):
    """新安装默认带示例网关地址，用户只需按需修改并补 API Key；没有 Key 时仍视为未配置。"""

    def setUp(self):
        self.use_temp_home()
        self.manager = server_manager.ServerManager(log_dir=server_manager.ov_home() / "logs")

    def test_settings_prefill_gateway_but_stay_unconfigured_without_key(self):
        settings = self.manager.read_settings()
        self.assertEqual(settings["gateway"], server_manager.DEFAULT_GATEWAY)
        self.assertFalse(settings["configured"])

    def test_default_conf_carries_gateway_and_key_makes_it_configured(self):
        conf = server_manager.default_ov_conf()
        self.assertEqual(conf["vlm"]["api_base"], server_manager.DEFAULT_GATEWAY)
        self.assertEqual(conf["embedding"]["dense"]["api_base"], server_manager.DEFAULT_GATEWAY)
        server_manager.apply_model_settings(conf, {"gateway": server_manager.DEFAULT_GATEWAY, "api_key": "k"})
        server_manager.save_ov_conf(conf)
        self.assertTrue(self.manager.read_settings()["configured"])
        self.assertEqual(self.manager.read_settings()["embedding_gateway"], "")  # 沿用大模型，界面留空


class CorsOriginsTest(UserProfileEnvMixin, unittest.TestCase):
    def test_missing_origins_restricted_and_other_settings_kept(self):
        self.use_temp_home()
        server_manager.save_ov_conf({"server": {"port": 1933}})
        server_manager.restrict_cors_origins()
        self.assertEqual(server_manager.load_ov_conf()["server"], {"port": 1933, "cors_origins": []})

    def test_user_defined_origins_preserved(self):
        self.use_temp_home()
        server_manager.save_ov_conf({"server": {"cors_origins": ["http://intranet.example"]}})
        server_manager.restrict_cors_origins()
        self.assertEqual(server_manager.load_ov_conf()["server"]["cors_origins"], ["http://intranet.example"])


class PortTest(UserProfileEnvMixin, unittest.TestCase):
    def test_find_available_port_skips_occupied(self):
        with socket.socket() as holder:
            holder.bind(("127.0.0.1", 0))
            holder.listen()
            busy = holder.getsockname()[1]
            self.assertFalse(server_manager.is_port_bindable("127.0.0.1", busy))
            found = server_manager.find_available_port("127.0.0.1", busy)
            self.assertIsNotNone(found)
            self.assertNotEqual(found, busy)

    def test_sync_port_updates_ov_conf_and_local_ovcli_url(self):
        self.use_temp_home()
        server_manager.save_ov_conf({"server": {"host": "127.0.0.1", "port": 1933}})
        server_manager.save_ovcli_conf({"url": "http://127.0.0.1:1933", "api_key": ""})
        server_manager.sync_port_in_confs(19331)
        self.assertEqual(server_manager.load_ov_conf()["server"]["port"], 19331)
        self.assertEqual(server_manager.load_ovcli_conf()["url"], "http://127.0.0.1:19331")

    def test_sync_port_leaves_remote_ovcli_url_alone(self):
        self.use_temp_home()
        server_manager.save_ov_conf({"server": {"port": 1933}})
        server_manager.save_ovcli_conf({"url": "https://ov.example.com:8443"})
        server_manager.sync_port_in_confs(19331)
        self.assertEqual(server_manager.load_ovcli_conf()["url"], "https://ov.example.com:8443")


class StaleEndpointTest(UserProfileEnvMixin, unittest.TestCase):
    def setUp(self):
        self.home = self.use_temp_home()
        (self.home / ".openviking" / "agent-integrations" / "copilot").mkdir(parents=True)
        (self.home / ".workbuddy").mkdir()

    def write_ovcli(self, url):
        (self.home / ".openviking" / "ovcli.conf").write_text(json.dumps({"url": url}), encoding="utf-8")

    def write_workbuddy(self, url):
        config = {"mcpServers": {"mem0": {"url": "http://127.0.0.1:8050/mcp"}, "openviking": {"type": "http", "url": url}}}
        (self.home / ".workbuddy" / "mcp.json").write_text(json.dumps(config), encoding="utf-8")

    def stale_names(self, current):
        return [item["name"] for item in agent_catalog.stale_agent_endpoints(current)]

    def test_everything_in_sync_reports_nothing(self):
        self.write_ovcli("http://127.0.0.1:19330")
        self.write_workbuddy("http://localhost:19330/mcp")
        self.assertEqual(self.stale_names("http://127.0.0.1:19330"), [])

    def test_port_change_flags_hardcoded_mcp_and_unsynced_ovcli(self):
        self.write_ovcli("http://127.0.0.1:1933")
        self.write_workbuddy("http://127.0.0.1:1933/mcp")
        stale = self.stale_names("http://127.0.0.1:19330")
        self.assertIn("WorkBuddy", stale)
        self.assertTrue(any("官方集成" in name for name in stale))

    def test_unrelated_mcp_servers_are_ignored(self):
        self.write_ovcli("http://127.0.0.1:19330")
        self.write_workbuddy("http://127.0.0.1:19330/mcp")  # 同文件里 mem0 在 8050，不应被当作过期地址
        self.assertEqual(self.stale_names("http://127.0.0.1:19330"), [])

    def test_missing_url_in_ovcli_means_default_port(self):
        (self.home / ".openviking" / "ovcli.conf").write_text("{}", encoding="utf-8")
        self.assertTrue(any("官方集成" in name for name in self.stale_names("http://127.0.0.1:19330")))
        self.assertEqual(self.stale_names("http://127.0.0.1:1933"), [])


class SaveSettingsFlowTest(UserProfileEnvMixin, unittest.TestCase):
    """save_settings 的编排：停服务 → 改数据/索引/端口 → 重启 → 重建索引。进程控制全部打桩。"""

    def setUp(self):
        self.home = self.use_temp_home()
        self.workspace = make_workspace(self.home)
        conf = server_manager.default_ov_conf()
        conf["storage"]["workspace"] = str(self.workspace)
        conf["embedding"]["dense"].update({"api_base": "https://gw/v1", "api_key": "k"})
        conf["vlm"].update({"api_base": "https://gw/v1", "api_key": "k"})
        server_manager.save_ov_conf(conf)
        server_manager.save_ovcli_conf({"url": f"http://127.0.0.1:{server_manager.DEFAULT_PORT}"})

        self.events = []
        self.manager = server_manager.ServerManager(log_dir=self.home / "logs")
        self.manager.stop = lambda *a, **k: self.events.append("stop")
        self.manager.start = lambda **k: self.events.append("start") or True
        self.manager.wait_ready = lambda *a, **k: self.events.append("ready") or True
        self.manager._reindex_after_restart = lambda ready: self.events.append("reindex") or {"ok": True, "message": "ok"}
        self._patch(server_manager, "is_server_healthy", lambda *a, **k: True)

    def _patch(self, module, name, value):
        original = getattr(module, name)
        setattr(module, name, value)
        self.addCleanup(setattr, module, name, original)

    def test_changing_embedding_archives_index_and_leaves_service_stopped(self):
        result = self.manager.save_settings({"embedding_model": "other-model", "embedding_dimension": 1024})
        self.assertEqual(self.events, ["stop"])  # 不自动启动、不自动重建
        self.assertFalse((self.workspace / "vectordb").exists())
        self.assertTrue(list(self.workspace.glob("vectordb.bak-*")))
        self.assertTrue((self.workspace / "viking" / "memories" / "a.md").is_file())  # 源数据不能动
        self.assertEqual(server_manager.load_ov_conf()["embedding"]["dense"]["dimension"], 1024)
        self.assertIn("重建索引", result["reindex"]["message"])
        self.assertTrue(result["stopped"])

    def test_unchanged_embedding_does_not_touch_service(self):
        self.manager.save_settings({"gateway": "https://gw/v1", "embedding_model": "text-embedding-3-large",
                                    "embedding_dimension": 1024, "chat_model": "new-chat"})
        self.assertEqual(self.events, [])
        self.assertTrue((self.workspace / "vectordb").is_dir())

    def _use_old_dimension(self, model="text-embedding-3-large"):
        """模拟老安装：配置里仍是 3072 维。"""
        conf = server_manager.load_ov_conf()
        conf["embedding"]["dense"].update({"model": model, "dimension": 3072})
        server_manager.save_ov_conf(conf)

    def _configured_dimension(self):
        return server_manager.load_ov_conf()["embedding"]["dense"]["dimension"]

    def test_old_install_upgrades_dimension_and_reindexes_only_once(self):
        self._use_old_dimension()
        del self.manager._reindex_after_restart  # 走真实实现，才会记录“已完成”
        self._patch(server_manager, "run_reindex", lambda *a, **k: self.events.append("reindex") or {})
        outcome = self.manager.upgrade_embedding_dimension(lambda: 3072)
        self.assertTrue(outcome["ok"])
        self.assertEqual(self.events, ["stop", "start", "ready", "reindex"])
        self.assertEqual(self._configured_dimension(), 1024)
        self.assertTrue(list(self.workspace.glob("vectordb.bak-*")))
        # 用户之后手动改回 3072，不再覆盖
        self.events.clear()
        self._use_old_dimension()
        self.assertIsNone(self.manager.upgrade_embedding_dimension(lambda: 3072))
        self.assertEqual(self.events, [])
        self.assertEqual(self._configured_dimension(), 3072)

    def test_unreachable_embedding_postpones_upgrade_to_next_start(self):
        self._use_old_dimension()
        self.assertIsNone(self.manager.upgrade_embedding_dimension(lambda: None))
        self.assertEqual(self.events, [])
        self.assertEqual(self._configured_dimension(), 3072)
        self.manager.upgrade_embedding_dimension(lambda: 3072)
        self.assertEqual(self._configured_dimension(), 1024)

    def test_model_that_cannot_shorten_keeps_its_dimension(self):
        self._use_old_dimension("other-model")
        self.assertIsNone(self.manager.upgrade_embedding_dimension(lambda: 3072))
        self.assertEqual(self.events, [])
        self.assertEqual(self._configured_dimension(), 3072)

    def test_interrupted_upgrade_resumes_reindex(self):
        server_manager.save_upgrade_state(server_manager.UPGRADE_REINDEX_PENDING)
        self.manager.upgrade_embedding_dimension(lambda: None)
        self.assertEqual(self.events, ["start", "ready", "reindex"])

    def test_empty_workspace_embedding_change_skips_reindex(self):
        import shutil
        shutil.rmtree(self.workspace / "viking")
        result = self.manager.save_settings({"embedding_model": "other-model", "embedding_dimension": 1024})
        self.assertNotIn("reindex", self.events)
        self.assertNotIn("reindex", result)

    def test_non_ascii_workspace_is_rejected_before_stopping_service(self):
        result = self.manager.save_settings({"workspace": str(self.home / "记忆")})
        self.assertIn("非英文字符", result["error"])
        self.assertEqual(self.events, [])
        self.assertEqual(server_manager.load_ov_conf()["storage"]["workspace"], str(self.workspace))

    def test_start_refuses_existing_non_ascii_workspace(self):
        conf = server_manager.load_ov_conf()
        conf["storage"]["workspace"] = str(self.home / "记忆")
        server_manager.save_ov_conf(conf)
        manager = server_manager.ServerManager(log_dir=self.home / "logs")
        with self.assertRaises(server_manager.WorkspacePathError):
            manager.start()

    def test_port_change_syncs_confs_and_stays_stopped(self):
        free = server_manager.find_available_port("127.0.0.1", 20500)
        result = self.manager.save_settings({"port": str(free)})
        self.assertEqual(self.events, ["stop"])
        self.assertEqual(server_manager.load_ov_conf()["server"]["port"], free)
        self.assertTrue(server_manager.load_ovcli_conf()["url"].endswith(f":{free}"))
        self.assertEqual(result["port_change"], {"old": server_manager.DEFAULT_PORT, "new": free})

    def test_occupied_or_invalid_port_is_rejected_without_stopping(self):
        with socket.socket() as holder:
            holder.bind(("127.0.0.1", 0))
            holder.listen()
            busy = holder.getsockname()[1]
            self.assertIn("error", self.manager.save_settings({"port": str(busy)}))
        self.assertIn("error", self.manager.save_settings({"port": "80"}))
        self.assertIn("error", self.manager.save_settings({"port": "abc"}))
        self.assertEqual(self.events, [])

    def test_workspace_move_copies_data_and_stays_stopped(self):
        target = self.home / "moved"
        result = self.manager.save_settings({"workspace": str(target)})
        self.assertEqual(self.events, ["stop"])
        self.assertTrue((target / "viking" / "memories" / "a.md").is_file())
        self.assertTrue((self.workspace / "viking").is_dir())  # 旧目录保留作备份
        self.assertTrue(result["migration"]["ok"])

    def test_changing_llm_key_while_running_asks_for_restart_and_embedding_follows(self):
        result = self.manager.save_settings({"gateway": "https://gw2/v1", "api_key": "new-key"})
        self.assertEqual(self.events, [])
        self.assertTrue(result["needs_restart"])
        conf = server_manager.load_ov_conf()
        self.assertEqual(conf["embedding"]["dense"]["api_base"], "https://gw2/v1")  # 沿用大模型的向量模型跟着变
        self.assertEqual(conf["embedding"]["dense"]["api_key"], "new-key")

    def test_unrelated_change_does_not_ask_for_restart(self):
        result = self.manager.save_settings({"gateway": "https://gw/v1"})
        self.assertFalse(result["needs_restart"])

    def test_separate_embedding_gateway_and_key_then_reset_to_inherit(self):
        result = self.manager.save_settings({
            "embedding_gateway": "https://emb/v1", "embedding_api_key": "emb-key"})
        self.assertEqual(result["embedding_gateway"], "https://emb/v1")
        self.assertTrue(result["embedding_api_key_set"])
        conf = server_manager.load_ov_conf()
        self.assertEqual(conf["vlm"]["api_base"], "https://gw/v1")  # 大模型不受影响
        self.assertEqual(conf["vlm"]["api_key"], "k")
        # 大模型换 Key 时，单独配置的向量 Key 保持不变
        self.manager.save_settings({"api_key": "llm-new", "embedding_gateway": "https://emb/v1"})
        self.assertEqual(server_manager.load_ov_conf()["embedding"]["dense"]["api_key"], "emb-key")
        # 清空向量网关 = 整体恢复沿用
        reset = self.manager.save_settings({"embedding_gateway": ""})
        self.assertEqual(reset["embedding_gateway"], "")
        self.assertFalse(reset["embedding_api_key_set"])
        dense = server_manager.load_ov_conf()["embedding"]["dense"]
        self.assertEqual((dense["api_base"], dense["api_key"]), ("https://gw/v1", "llm-new"))


class AgentConnectionTest(UserProfileEnvMixin, unittest.TestCase):
    """接入状态：完整集成（有官方集成目录）> 仅 MCP（只有 MCP 登记）> 未接入。"""

    def setUp(self):
        self.home = self.use_temp_home()

    def _state(self, harness):
        spec = next(s for s in agent_catalog.AGENT_SPECS if s.harness == harness)
        return agent_catalog.agent_connection(spec)

    def test_default_is_not_connected(self):
        self.assertEqual(self._state("claude"), "none")
        self.assertEqual(self._state("workbuddy"), "none")

    def test_integration_directory_means_full(self):
        (self.home / ".openviking" / "agent-integrations" / "claude-code").mkdir(parents=True)
        self.assertEqual(self._state("claude"), "full")

    def _write(self, relative, text=""):
        path = self.home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_claude_native_plugin_means_full_unless_disabled(self):
        plugin = "openviking-memory@openviking"
        self._write(".claude/plugins/installed_plugins.json", json.dumps({"plugins": {plugin: [{}]}}))
        self.assertEqual(self._state("claude"), "full")
        self._write(".claude/settings.json", json.dumps({"enabledPlugins": {plugin: False}}))
        self.assertEqual(self._state("claude"), "none")

    def test_codex_native_plugin_means_full_unless_disabled(self):
        section = '[plugins."openviking-memory@openviking"]\nenabled = '
        self._write(".codex/config.toml", section + "true\n")
        self.assertEqual(self._state("codex"), "full")
        self._write(".codex/config.toml", section + "false\n")
        self.assertEqual(self._state("codex"), "none")
        self._write(".codex/config.toml", "[plugins")
        self.assertEqual(self._state("codex"), "none")

    def test_dsh_profile_bundle_means_full_for_that_profile_only(self):
        manifest = {"dsh": {"profile": {"bundles": ["@openviking/dsh-memory-plugin"]}}}
        self._write(".dsh/profiles/desktop/package.json", json.dumps(manifest))
        self.assertEqual(self._state("dsh-desktop"), "full")
        self.assertEqual(self._state("dsh"), "none")

    def test_dropped_plugin_files_mean_full(self):
        self._write(".config/opencode/plugins/openviking.js")
        self._write(".pi/agent/extensions/openviking/index.ts")
        self.assertEqual(self._state("opencode"), "full")
        self.assertEqual(self._state("pi"), "full")

    def test_mcp_entry_only_means_mcp(self):
        config = self.home / ".workbuddy" / "mcp.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"mcpServers": {"openviking": {"url": "http://127.0.0.1:1/mcp"}}}), encoding="utf-8")
        self.assertEqual(self._state("workbuddy"), "mcp")


class AgentCatalogTest(UserProfileEnvMixin, unittest.TestCase):
    def test_lists_every_supported_agent_with_detected_flag(self):
        agents = agent_catalog.detect_all_agents()
        harnesses = {agent["harness"] for agent in agents}
        for expected in ("claude", "codex", "copilot", "antigravity", "cursor", "workbuddy"):
            self.assertIn(expected, harnesses)
        self.assertNotIn("doubao", harnesses)
        self.assertTrue(all(isinstance(agent["detected"], bool) for agent in agents))

    def test_antigravity_detected_via_gemini_config_directory(self):
        home = self.use_temp_home()
        (home / ".gemini" / "config").mkdir(parents=True)
        by_harness = {a["harness"]: a for a in agent_catalog.detect_all_agents()}
        self.assertTrue(by_harness["antigravity"]["detected"])

    def test_desktop_dsh_command_counts_as_cli_and_is_wrapped_for_installer(self):
        bin_dir = self.use_temp_home() / "resources" / "runtime" / "cli" / "bin"
        bin_dir.mkdir(parents=True)
        launcher = bin_dir / "dsh.cmd"
        launcher.write_text("@echo off\necho %*\n", encoding="utf-8")
        previous_path = os.environ["PATH"]
        os.environ["PATH"] = str(bin_dir)
        self.addCleanup(os.environ.__setitem__, "PATH", previous_path)

        by_harness = {a["harness"]: a for a in agent_catalog.detect_all_agents()}
        self.assertTrue(by_harness["dsh"]["detected"])

        env = {"PATH": str(bin_dir)}
        with extra_agents.dsh_command_shim(env):
            shim = Path(env["PATH"].split(os.pathsep)[0]) / "dsh.cmd"
            self.assertNotEqual(shim.parent, bin_dir)
            forwarded = subprocess.run([str(shim), "plugin", "ls"], capture_output=True, text=True)
        self.assertEqual(forwarded.stdout.strip(), "plugin ls")
        self.assertFalse(shim.exists())

    def test_npm_dsh_needs_no_shim(self):
        bin_dir = self.use_temp_home() / "npm"
        bin_dir.mkdir()
        (bin_dir / "dsh.cmd").write_text("", encoding="utf-8")
        previous_path = os.environ["PATH"]
        os.environ["PATH"] = str(bin_dir)
        self.addCleanup(os.environ.__setitem__, "PATH", previous_path)

        env = {"PATH": str(bin_dir)}
        with extra_agents.dsh_command_shim(env):
            self.assertEqual(env, {"PATH": str(bin_dir)})


class ExclusiveOperationTest(unittest.TestCase):
    """界面按钮与托盘菜单共用的互斥：已有操作进行中时，新操作直接返回忙碌提示。"""

    def setUp(self):
        import types
        sys.modules.setdefault("webview", types.ModuleType("webview"))  # 测试环境没有 pywebview
        import desktop
        self.desktop = desktop

    def test_second_operation_is_rejected_while_first_runs(self):
        api = self.desktop.Api(manager=None, window_ref={})
        seen = {}

        @self.desktop.exclusive_operation("迁移数据")
        def slow(self_api):
            seen["inner"] = self_api.restart_server()  # 执行中再发起另一个操作
            return {"ok": True}

        self.assertEqual(slow(api), {"ok": True})
        self.assertFalse(seen["inner"]["ok"])
        self.assertTrue(seen["inner"]["busy"])
        self.assertIn("迁移数据", seen["inner"]["message"])
        self.assertTrue(api._operation_lock.acquire(blocking=False))  # 结束后锁已释放
        api._operation_lock.release()


class StartingStateTest(unittest.TestCase):
    """界面的「启动中」状态：进程活着且从未就绪才算。"""

    def _manager(self, exit_code=None):
        import types
        manager = server_manager.ServerManager()
        manager._proc = types.SimpleNamespace(poll=lambda: exit_code)
        return manager

    def test_starting_until_first_healthy_check(self):
        manager = self._manager()
        self.assertTrue(manager.is_starting(False))
        self.assertFalse(manager.is_starting(True))
        self.assertFalse(manager.is_starting(False))  # 就绪后一次检查超时不算重新启动

    def test_exited_process_is_not_starting(self):
        self.assertFalse(self._manager(exit_code=1).is_starting(False))


class OverviewMemoryCountTest(unittest.TestCase):
    """概览记忆条数：取到才给数字（含 0），没取到给 None。"""

    def _count(self, http_json):
        from unittest import mock
        manager = server_manager.ServerManager()
        manager.read_settings = lambda: {"host": "127.0.0.1", "port": 1933}
        manager.detect_agents = lambda: []
        with mock.patch.object(server_manager, "is_server_healthy", return_value=True), \
                mock.patch.object(server_manager, "is_bot_healthy", return_value=False), \
                mock.patch.object(server_manager, "http_json", http_json):
            return manager.overview()["memory_count"]

    def test_real_zero_is_kept(self):
        self.assertEqual(self._count(lambda *a, **k: {"result": {"count": 0}}), 0)

    def test_failed_request_is_none(self):
        def timeout(*args, **kwargs):
            raise TimeoutError
        self.assertIsNone(self._count(timeout))
        self.assertIsNone(self._count(lambda *a, **k: {"status": "error"}))


class ChooseDirectoryTest(unittest.TestCase):
    """目录选择框选了含中文的路径时直接拒绝，不把路径交给界面。"""

    def _pick(self, chosen):
        import types
        webview = sys.modules.setdefault("webview", types.ModuleType("webview"))
        webview.FOLDER_DIALOG = 0
        import desktop

        class FakeWindow:
            def create_file_dialog(self, *args, **kwargs):
                return [chosen]

        api = desktop.Api(manager=None, window_ref={"window": FakeWindow()})
        return api.choose_directory("C:\\")

    def test_non_ascii_directory_is_rejected_with_message(self):
        result = self._pick("D:\\记忆")
        self.assertEqual(result["path"], "")
        self.assertIn("非英文字符", result["rejected"])

    def test_ascii_directory_is_accepted(self):
        result = self._pick("D:\\OpenViking-data")
        self.assertEqual(result["path"], "D:\\OpenViking-data")
        self.assertNotIn("rejected", result)


class TestConnectionTargetTest(unittest.TestCase):
    """测试连接可只测一个模型：向量模型失败不影响大模型结果，反之亦然。"""

    def setUp(self):
        import contextlib
        import types
        sys.modules.setdefault("webview", types.ModuleType("webview"))
        import desktop
        self.desktop = desktop
        fake_httpx = types.ModuleType("httpx")
        fake_httpx.Client = lambda **kw: contextlib.nullcontext(object())
        previous_httpx = sys.modules.get("httpx")
        sys.modules["httpx"] = fake_httpx
        self.addCleanup(lambda: sys.modules.__setitem__("httpx", previous_httpx) if previous_httpx
                        else sys.modules.pop("httpx", None))
        self.calls = []
        for name, ok in (("probe_embedding", False), ("probe_chat", True)):
            original = getattr(desktop, name)
            setattr(desktop, name, lambda c, g, k, m, _n=name, _ok=ok: self.calls.append(_n) or {"ok": _ok, "message": _n})
            self.addCleanup(setattr, desktop, name, original)
        original_ca = desktop.ensure_ca_bundle
        desktop.ensure_ca_bundle = lambda: None
        self.addCleanup(setattr, desktop, "ensure_ca_bundle", original_ca)
        manager = types.SimpleNamespace(saved_api_key=lambda: "k", saved_embedding_api_key=lambda: "k")
        self.api = desktop.Api(manager=manager, window_ref={})
        self.payload = {"gateway": "https://gw/v1", "api_key": "k"}

    def test_only_requested_target_is_probed(self):
        result = self.api.test_connection({**self.payload, "target": "chat"})
        self.assertEqual(self.calls, ["probe_chat"])
        self.assertNotIn("embedding", result)
        self.assertTrue(result["ok"])

    def test_default_probes_both_and_reports_each(self):
        result = self.api.test_connection(self.payload)
        self.assertEqual(self.calls, ["probe_embedding", "probe_chat"])
        self.assertFalse(result["embedding"]["ok"])
        self.assertTrue(result["chat"]["ok"])
        self.assertFalse(result["ok"])


class ReindexResilienceTest(unittest.TestCase):
    """重建索引：409 接管已有任务、排队卡死时放弃等待。"""

    def _conflict(self):
        import urllib.error
        return urllib.error.HTTPError("http://x", 409, "Conflict", {}, None)

    def test_conflict_attaches_to_running_task(self):
        def fake_http(url, **kw):
            if url.endswith("/content/reindex"):
                raise self._conflict()
            if "/tasks?" in url:
                return {"result": [{"task_id": "t1", "task_type": "reindex", "status": "running"}]}
            return {"result": {"status": "completed", "stage": "done"}}
        result = data_tools.run_reindex("http://x", fake_http)
        self.assertTrue(result["ok"])
        self.assertEqual(result["task_id"], "t1")

    def test_conflict_without_visible_task_is_not_failure(self):
        def fake_http(url, **kw):
            if url.endswith("/content/reindex"):
                raise self._conflict()
            return {"result": []}
        result = data_tools.run_reindex("http://x", fake_http)
        self.assertTrue(result["ok"])
        self.assertTrue(result["already_running"])

    def test_stuck_in_queue_gives_up(self):
        def fake_http(url, **kw):
            if url.endswith("/content/reindex"):
                return {"result": {"task_id": "t1"}}
            return {"result": {"status": "running", "stage": "queued"}}
        original = data_tools.REINDEX_POLL_SECONDS
        data_tools.REINDEX_POLL_SECONDS = 0.01
        self.addCleanup(setattr, data_tools, "REINDEX_POLL_SECONDS", original)
        with self.assertRaises(data_tools.ReindexError):
            data_tools.run_reindex("http://x", fake_http, stall_seconds=0.05)

    def test_advancing_embeddings_are_not_stuck_and_report_counts(self):
        """服务端执行期间 stage 一直是 queued，只要向量化条数在涨就不能判为卡死。"""
        processed = {"n": 100}  # 队列累计处理数，重建开始前已有 100 条

        def fake_http(url, **kw):
            if url.endswith("/content/reindex"):
                return {"result": {"task_id": "t1"}}
            if url.endswith("/vector/count"):
                return {"result": {"count": 0}}
            if url.endswith("/observer/queue"):
                current = processed["n"]
                processed["n"] += 1
                return {"result": {"status": f"| Queue | Processed |\n| Embedding | {current} |"}}
            status = "running" if processed["n"] < 130 else "completed"
            return {"result": {"status": status, "stage": "queued"}}

        original = data_tools.REINDEX_POLL_SECONDS
        data_tools.REINDEX_POLL_SECONDS = 0.01
        self.addCleanup(setattr, data_tools, "REINDEX_POLL_SECONDS", original)
        counts = []
        with tempfile.TemporaryDirectory() as workspace:
            user_dir = Path(workspace) / "viking" / "default"
            (user_dir / "sessions").mkdir(parents=True)
            for name in ("memory.md", ".abstract.md", ".meta.json", "sessions/message.md"):
                (user_dir / name).write_text("x", encoding="utf-8")
            result = data_tools.run_reindex(
                "http://x", fake_http, stall_seconds=0.05, workspace=Path(workspace),
                on_counts=lambda done, total: counts.append((done, total)))
        self.assertTrue(result["ok"])
        self.assertEqual(counts[0], (1, 2))  # 会话与隐藏元数据不计入总数
        self.assertEqual(counts[-1], (2, 2))  # 已完成数不超过总数

    def test_cancel_event_stops_waiting(self):
        import threading
        cancel = threading.Event()
        cancel.set()
        def fake_http(url, **kw):
            return {"result": {"task_id": "t1", "status": "running", "stage": "x"}}
        with self.assertRaises(data_tools.ReindexError):
            data_tools.run_reindex("http://x", fake_http, cancel_event=cancel)


class RuntimeProcessTest(unittest.TestCase):
    def test_runtime_bin_shell_is_recognised(self):
        original = server_manager.process_image_path
        self.addCleanup(setattr, server_manager, "process_image_path", original)
        server_manager.process_image_path = lambda pid: "C:\\Apps\\runtime\\bin\\vikingbot.exe"
        self.assertTrue(server_manager.is_runtime_process(1))
        server_manager.process_image_path = lambda pid: "C:\\Other\\python.exe"
        self.assertFalse(server_manager.is_runtime_process(1))


class LogViewTest(unittest.TestCase):
    def test_returns_only_bounded_tail_of_large_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            lines = [f"line-{i:05d} " + "x" * 40 for i in range(5000)]
            (log_dir / server_manager.DEFAULT_LOG_NAME).write_text("\n".join(lines), encoding="utf-8")
            view = server_manager.ServerManager(log_dir=log_dir).read_log_view(max_bytes=4096, max_lines=50)
        shown = view["text"].splitlines()
        self.assertTrue(view["truncated"])
        self.assertLessEqual(len(shown), 50)
        self.assertEqual(shown[-1], lines[-1])
        self.assertTrue(all(line.startswith("line-") for line in shown))  # 不含被截断的半行

    def test_missing_log_returns_empty_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            view = server_manager.ServerManager(log_dir=Path(tmp)).read_log_view()
        self.assertEqual(view["text"], "")
        self.assertFalse(view["truncated"])


class ErrorLogTest(unittest.TestCase, UserProfileEnvMixin):
    """异常日志：带上下文、密钥脱敏、大小轮转、写入失败不影响主流程。"""

    def setUp(self):
        import error_log
        self.error_log = error_log
        self.use_temp_home()

    def test_entry_contains_operation_traceback_and_context(self):
        try:
            raise ValueError("向量维度不一致")
        except ValueError as exc:
            self.assertTrue(self.error_log.record_error("保存设置异常", exc, {"服务地址": "127.0.0.1:19330"}, "log line 1\nlog line 2"))
        text = self.error_log.error_log_path().read_text(encoding="utf-8")
        for expected in ("保存设置异常", "ValueError: 向量维度不一致", "Traceback", "服务地址 = 127.0.0.1:19330", "log line 2"):
            self.assertIn(expected, text)

    def test_secrets_are_redacted(self):
        secret_text = 'api_key: "abcd1234efgh" Authorization: Bearer zzzz9999yyyy 网关 sk-ABCDEFGH12345678'
        self.error_log.record_error("测试", None, {"配置": 'token="supersecret1"'}, secret_text, secret_text)
        text = self.error_log.error_log_path().read_text(encoding="utf-8")
        for leaked in ("abcd1234efgh", "zzzz9999yyyy", "ABCDEFGH12345678", "supersecret1"):
            self.assertNotIn(leaked, text)

    def test_rotates_when_file_is_too_large(self):
        original = self.error_log.ERROR_LOG_MAX_BYTES
        self.error_log.ERROR_LOG_MAX_BYTES = 200
        self.addCleanup(setattr, self.error_log, "ERROR_LOG_MAX_BYTES", original)
        self.error_log.record_error("第一条", None, {}, "", "x" * 300)
        self.error_log.record_error("第二条", None, {}, "", "")
        path = self.error_log.error_log_path()
        backup = path.with_name(path.stem + ".1" + path.suffix)
        self.assertIn("第一条", backup.read_text(encoding="utf-8"))
        current = path.read_text(encoding="utf-8")
        self.assertIn("第二条", current)
        self.assertNotIn("第一条", current)

    def test_write_failure_never_raises(self):
        blocker = self.use_temp_home() / "blocker"
        blocker.write_text("file", encoding="utf-8")
        original = self.error_log.error_log_path
        self.error_log.error_log_path = lambda: blocker / "sub" / "error_log.log"  # 父级是文件，无法创建目录
        self.addCleanup(setattr, self.error_log, "error_log_path", original)
        self.assertFalse(self.error_log.record_error("写不进去", ValueError("x")))

    def test_api_report_error_attaches_settings_without_api_key(self):
        import types
        sys.modules.setdefault("webview", types.ModuleType("webview"))
        import desktop
        settings = {"host": "127.0.0.1", "port": 1, "configured": True, "chat_model": "m1", "gateway": "https://user:pw@gw.example.com/v1?key=abc",
                    "embedding_model": "e1", "embedding_dimension": 1024, "workspace": "D:\\data"}
        manager = types.SimpleNamespace(read_settings=lambda: settings, read_log_tail=lambda: "tail-line")
        desktop.Api(manager=manager, window_ref={})._report_error("启动服务异常", ValueError("boom"))
        text = self.error_log.error_log_path().read_text(encoding="utf-8")
        for expected in ("启动服务异常", "gw.example.com", "e1", "1024", "tail-line"):
            self.assertIn(expected, text)
        for leaked in ("user:pw", "key=abc"):
            self.assertNotIn(leaked, text)


class AgentPromptTest(unittest.TestCase):
    URL = "http://127.0.0.1:19330"

    def setUp(self):
        import agent_prompt
        self.agent_prompt = agent_prompt

    def test_every_prompt_has_endpoint_and_safety_rules(self):
        for harness in ("", "copilot", "workbuddy", "claude"):
            prompt = self.agent_prompt.build_agent_prompt(harness, "目标智能体", self.URL)
            self.assertIn(f"{self.URL}/mcp", prompt)
            self.assertIn(f"{self.URL}/health", prompt)
            for rule in ("备份", "名为 openviking", "不删除", "新会话", "search"):
                self.assertIn(rule, prompt)

    def test_copilot_prompt_uses_vscode_servers_key(self):
        prompt = self.agent_prompt.build_agent_prompt("copilot", "GitHub Copilot", self.URL)
        self.assertIn("%APPDATA%\\Code\\User\\mcp.json", prompt)
        self.assertIn('"servers"', prompt)

    def test_prompt_never_contains_credentials(self):
        prompt = self.agent_prompt.build_agent_prompt("", "x", self.URL).lower()
        self.assertNotIn("sk-", prompt)
        self.assertNotIn("api_key", prompt)

    def test_api_builds_prompt_with_current_port(self):
        import types
        sys.modules.setdefault("webview", types.ModuleType("webview"))
        import desktop
        manager = types.SimpleNamespace(read_settings=lambda: {"host": "127.0.0.1", "port": 20001})
        result = desktop.Api(manager=manager, window_ref={}).get_agent_prompt("workbuddy")
        self.assertEqual(result["name"], "WorkBuddy")
        self.assertIn("http://127.0.0.1:20001/mcp", result["prompt"])


class PrepareRuntimeTest(unittest.TestCase):
    def test_trimmed_distribution_with_empty_record_is_orphan(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
        import prepare_runtime
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            trimmed = site / "volcengine_python_sdk-5.0.64.dist-info"
            trimmed.mkdir()
            (trimmed / "RECORD").write_text("volcengine_python_sdk-5.0.64.dist-info/RECORD,,\n", encoding="utf-8")
            kept = site / "other_pkg-1.0.dist-info"  # 不在裁剪名单里的空壳包不能被误删
            kept.mkdir()
            (kept / "RECORD").write_text("other_pkg-1.0.dist-info/RECORD,,\n", encoding="utf-8")
            self.assertEqual(prepare_runtime.find_orphan_dist_infos(site), [trimmed])

    def test_session_key_patch_removes_windows_invalid_chars(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
        import prepare_runtime
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            schema = site / "vikingbot" / "config" / "schema.py"
            schema.parent.mkdir(parents=True)
            schema.write_text(
                "class SessionKey:\n"
                "    def __init__(self, type, channel_id, chat_id):\n"
                "        self.type, self.channel_id, self.chat_id = type, channel_id, chat_id\n\n"
                + prepare_runtime.SESSION_KEY_ORIGINAL,
                encoding="utf-8",
            )
            self.assertEqual(prepare_runtime.patch_session_key_safe_name(site), "已打补丁")
            self.assertEqual(prepare_runtime.patch_session_key_safe_name(site), "已是补丁状态")
            namespace: dict = {}
            exec(schema.read_text(encoding="utf-8"), namespace)
            key = namespace["SessionKey"]("cli", "default", "ef260e:vikingbot-web-1")
            self.assertEqual(key.safe_name(), "cli__default__ef260e_vikingbot-web-1")


class RuntimeFingerprintTest(unittest.TestCase):
    """安装包靠指纹决定升级时是否跳过运行时。"""

    def setUp(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
        from runtime_fingerprint import runtime_fingerprint

        self.fingerprint = runtime_fingerprint
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.runtime = Path(tmp.name)
        (self.runtime / "python").mkdir()
        (self.runtime / "python" / "core.py").write_text("a = 1", encoding="utf-8")
        self.write_marketplace((2026, 1, 1, 0, 0, 0))

    def write_marketplace(self, packed_at):
        with zipfile.ZipFile(self.runtime / "marketplace.zip", "w") as bundle:
            bundle.writestr(zipfile.ZipInfo("plugin.json", packed_at), "{}")

    def test_rebuild_without_content_change_keeps_fingerprint(self):
        before = self.fingerprint(self.runtime)
        self.write_marketplace((2027, 1, 1, 0, 0, 0))
        (self.runtime / "plugins-source.json").write_text('{"built": "2027-01-01"}', encoding="utf-8")
        (self.runtime / "python" / "__pycache__").mkdir()
        (self.runtime / "python" / "__pycache__" / "core.pyc").write_bytes(b"\x00")
        self.assertEqual(self.fingerprint(self.runtime), before)

    def test_content_change_changes_fingerprint(self):
        before = self.fingerprint(self.runtime)
        (self.runtime / "python" / "core.py").write_text("a = 2", encoding="utf-8")
        self.assertNotEqual(self.fingerprint(self.runtime), before)


class GuidePageTest(unittest.TestCase):
    def test_published_guide_drops_author_only_content(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
        try:
            import build_guide
        except ImportError:
            self.skipTest("当前 Python 没有 markdown_it，请用 build\\runtime 运行")
        page = build_guide.render_guide(
            "## 上手\n[官网](https://example.com)\n"
            "## 十、本手册的实测范围\n只给作者看\n"
            "## 延伸阅读\n- [本地手册](另一篇.md)\n- [在线文档](https://example.com/docs)\n"
        )
        self.assertNotIn("实测范围", page)
        self.assertNotIn("只给作者看", page)
        self.assertNotIn("另一篇.md", page)
        self.assertIn("延伸阅读", page)
        self.assertIn('<a target="_blank" href="https://example.com/docs">', page)

    def test_english_guide_drops_tested_scope_and_sets_en_lang(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
        try:
            import build_guide
        except ImportError:
            self.skipTest("当前 Python 没有 markdown_it，请用 build\\runtime 运行")
        page = build_guide.render_guide(
            "## 1. Overview\nHello\n## 10. Tested Scope\nInternal notes\n## Further Reading\n- [Docs](https://example.com)\n",
            lang="en",
        )
        self.assertIn('<html lang="en">', page)
        self.assertIn("<title>User Guide</title>", page)
        self.assertNotIn("Tested Scope", page)
        self.assertNotIn("Internal notes", page)
        self.assertIn('<a target="_blank" href="https://example.com">', page)


class BilingualI18nTest(UserProfileEnvMixin, unittest.TestCase):
    """中英双语全链路测试：语言持久化、前后端词典一致性、英文提示词/日志/安装包。"""

    def setUp(self):
        import i18n
        self.i18n = i18n
        self.home = self.use_temp_home()
        prev_env = os.environ.pop("OV_PERSONAL_LANG", None)
        self.i18n.reset_runtime_language()

        def cleanup():
            self.i18n.reset_runtime_language()
            if prev_env is not None:
                os.environ["OV_PERSONAL_LANG"] = prev_env
            else:
                os.environ.pop("OV_PERSONAL_LANG", None)

        self.addCleanup(cleanup)

    def test_language_persistence_preserves_upgrade_state(self):
        server_manager.save_upgrade_state(server_manager.UPGRADE_DONE)
        self.assertEqual(self.i18n.set_language("en"), "en")
        self.i18n.reset_runtime_language()
        self.assertEqual(self.i18n.get_language(), "en")
        self.assertEqual(server_manager.load_upgrade_state(), server_manager.UPGRADE_DONE)
        server_manager.save_upgrade_state(server_manager.UPGRADE_REINDEX_PENDING)
        self.assertEqual(self.i18n.load_saved_language(), "en")

    def test_english_backend_messages_prompts_and_changelog(self):
        import agent_prompt
        self.i18n.set_language("en")
        err = server_manager.check_workspace_ascii(Path("D:\\记忆"))
        self.assertIn("non-ASCII", err)

        agents = {a["harness"]: a for a in agent_catalog.detect_all_agents("en")}
        self.assertEqual(agents["dsh-desktop"]["name"], "DeepSeek Harness (Desktop)")
        self.assertEqual(agents["antigravity"]["name"], "Antigravity (incl. agy)")
        self.assertEqual(agents["claude"]["mode"], agent_catalog.MODE_FULL_EN)
        self.assertEqual(agents["workbuddy"]["mode"], agent_catalog.MODE_MCP_ONLY_EN)

        prompt = agent_prompt.build_agent_prompt("copilot", "GitHub Copilot", "http://127.0.0.1:19330", lang="en")
        self.assertIn("[Server Info]", prompt)
        self.assertIn("http://127.0.0.1:19330/mcp", prompt)
        self.assertIn('"servers"', prompt)
        self.assertNotIn("sk-", prompt.lower())

        en_releases = server_manager.read_changelog("en")
        self.assertIn(server_manager.read_app_version(), [r["version"] for r in en_releases])
        self.assertEqual(en_releases[0]["sections"][0]["title"], "New")

    def test_desktop_api_set_language_updates_window_and_tray(self):
        import types
        sys.modules.setdefault("webview", types.ModuleType("webview"))
        import desktop

        class FakeWin:
            def __init__(self):
                self.title = ""

            def set_title(self, title):
                self.title = title

        class FakeTray:
            def __init__(self):
                self.title = ""
                self.updated = 0

            def update_menu(self):
                self.updated += 1

        win = FakeWin()
        tray = FakeTray()
        api = desktop.Api(manager=server_manager.ServerManager(log_dir=self.home / "logs"),
                          window_ref={"window": win, "tray_icon": tray})
        res = api.set_language("en")
        self.assertEqual(res, {"ok": True, "language": "en"})
        self.assertEqual(win.title, "OpenViking Personal")
        self.assertIn("OpenViking Personal", tray.title)
        self.assertEqual(tray.updated, 1)

        res_zh = api.set_language("zh")
        self.assertEqual(res_zh, {"ok": True, "language": "zh"})
        self.assertEqual(win.title, "OpenViking 个人版")

    def test_frontend_i18n_keys_are_complete_and_in_sync(self):
        import re
        html = (Path(__file__).resolve().parent.parent / "app" / "ui" / "index.html").read_text(encoding="utf-8")
        # 提取 I18N.zh 与 I18N.en 两个对象块内的全部键
        match = re.search(r"const I18N = \{\s*zh:\s*\{(.*?)\n\s*\},\s*en:\s*\{(.*?)\n\s*\},\s*\};", html, re.S)
        self.assertIsNotNone(match, "I18N dictionary not found in index.html")
        key_pat = re.compile(r"^\s*'([a-zA-Z0-9_.]+)'\s*:", re.M)
        zh_keys = set(key_pat.findall(match.group(1)))
        en_keys = set(key_pat.findall(match.group(2)))
        self.assertEqual(zh_keys - en_keys, set(), f"Missing EN keys: {zh_keys - en_keys}")
        self.assertEqual(en_keys - zh_keys, set(), f"Missing ZH keys: {en_keys - zh_keys}")

        # 校验所有 data-i18n* 属性与脚本内 t('key') 调用都在词典里
        attr_keys = set(re.findall(r'data-i18n(?:-(?:html|placeholder|title))?="([^"]+)"', html))
        call_keys = set(re.findall(r"\bt\(\s*'([a-zA-Z0-9_.]+)'", html))
        missing = (attr_keys | call_keys) - zh_keys
        self.assertEqual(missing, set(), f"Undefined i18n keys referenced in index.html: {missing}")

    def test_installer_and_readmes_are_bilingual(self):
        root = Path(__file__).resolve().parent.parent
        iss = (root / "packaging" / "openviking-personal.iss").read_text(encoding="utf-8-sig")
        self.assertIn('Name: "english"', iss)
        self.assertIn('Name: "chinesesimp"', iss)
        self.assertIn('ValueName: "Language"', iss)

        readme_en = (root / "README.md").read_text(encoding="utf-8")
        readme_zh = (root / "README_ZH.md").read_text(encoding="utf-8")
        self.assertIn("README_ZH.md", readme_en)
        self.assertIn("README.md", readme_zh)
        self.assertIn("https://github.com/volcengine/OpenViking", readme_en)
        self.assertIn("https://github.com/volcengine/OpenViking", readme_zh)


if __name__ == "__main__":
    unittest.main()
