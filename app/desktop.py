"""OpenViking 个人版桌面壳：pywebview 窗口 + 系统托盘 + 服务生命周期。

关闭窗口时隐藏到托盘，服务继续在后台运行；托盘右键菜单可真正退出并停止服务。
"""

from __future__ import annotations

import contextlib
import functools
import os
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Optional

import webview

try:
    from .server_manager import (
        APP_NAME,
        check_workspace_ascii,
        NO_BACKUP_DATA_MESSAGE,
        no_backup_data_message,
        SERVICE_START_TIMEOUT_SECONDS,
        WorkspacePathError,
        http_json,
        runtime_root,
        user_home,
        DEFAULT_EMBEDDING_DIMENSION,
        DEFAULT_HOST,
        DEFAULT_PORT,
        ServerManager,
        ensure_ca_bundle,
        ensure_stable_node,
        is_bot_healthy,
        is_dimension_usable,
        is_server_healthy,
        load_ov_conf,
        load_ovcli_conf,
        ov_conf_path,
        ov_home,
        read_app_version,
        read_changelog,
        read_file_tail_view,
        save_ov_conf,
        save_ovcli_conf,
        server_url,
    )
    from .agent_prompt import build_agent_prompt
    from .agent_catalog import AGENT_SPECS
    from .error_log import error_log_path, install_excepthooks, record_error
    from .i18n import app_name, get_language, init_desktop_language, is_en, set_language, tr
except ImportError:  # 直接以脚本运行
    from server_manager import (
        APP_NAME,
        check_workspace_ascii,
        NO_BACKUP_DATA_MESSAGE,
        no_backup_data_message,
        SERVICE_START_TIMEOUT_SECONDS,
        WorkspacePathError,
        http_json,
        runtime_root,
        user_home,
        DEFAULT_EMBEDDING_DIMENSION,
        DEFAULT_HOST,
        DEFAULT_PORT,
        ServerManager,
        ensure_ca_bundle,
        ensure_stable_node,
        is_bot_healthy,
        is_dimension_usable,
        is_server_healthy,
        load_ov_conf,
        load_ovcli_conf,
        ov_conf_path,
        ov_home,
        read_app_version,
        read_changelog,
        read_file_tail_view,
        save_ov_conf,
        save_ovcli_conf,
        server_url,
    )
    from agent_prompt import build_agent_prompt
    from agent_catalog import AGENT_SPECS
    from error_log import error_log_path, install_excepthooks, record_error
    from i18n import app_name, get_language, init_desktop_language, is_en, set_language, tr

APP_DIR = Path(__file__).resolve().parent
UI_ERROR_REPORT_LIMIT = 20  # 单次运行最多记录的界面脚本错误条数


OPERATION_NAMES_EN = {
    "启动服务": "starting the service",
    "停止服务": "stopping the service",
    "重启服务": "restarting the service",
    "保存设置": "saving settings",
    "导出备份": "exporting backup",
    "导入备份": "importing backup",
    "重建索引": "rebuilding index",
    "升级向量维度": "upgrading vector dimension",
    "迁移数据": "migrating data",
}


def describe_http_failure(status_code: int, body: str) -> str:
    """把网关返回的失败整理成可读文字，并对常见原因给出提示。"""
    text = f"HTTP {status_code}: {body[:200]}"
    if status_code in (401, 403):
        return text + tr("（提示：API Key 无效或无权限）", " (Hint: invalid or unauthorized API Key)")
    if status_code in (400, 404) and "model" in body.lower():
        return text + tr(
            "（提示：模型名请填接口里的标识，通常为小写、无空格，不是显示名）",
            " (Hint: use the exact API model ID — usually lowercase without spaces, not the display name)",
        )
    return text


def _post_probe(client, url: str, api_key: str, body: dict):
    return client.post(
        url, headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}, json=body)


def probe_embedding(client, gateway: str, api_key: str, model: str) -> dict:
    """向向量模型发一条最小请求，返回 {"ok", "message"}（成功时带维度）。"""
    try:
        response = _post_probe(client, f"{gateway}/embeddings", api_key,
                               {"model": model, "input": ["ping"], "encoding_format": "float"})
        if response.status_code != 200:
            return {"ok": False, "message": describe_http_failure(response.status_code, response.text)}
        data = response.json()
        dimension = len(data["data"][0]["embedding"]) if data.get("data") else 0
        return {"ok": True, "message": tr(f"连接成功（{dimension} 维）", f"Connected ({dimension} dims)"), "dimension": dimension}
    except Exception as exc:
        return {"ok": False, "message": f"{type(exc).__name__}: {exc}"}


def probe_chat(client, gateway: str, api_key: str, model: str) -> dict:
    """向大模型发一条最小请求，返回 {"ok", "message"}。"""
    try:
        response = _post_probe(client, f"{gateway}/chat/completions", api_key,
                               {"model": model, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 1})
        if response.status_code != 200:
            return {"ok": False, "message": describe_http_failure(response.status_code, response.text)}
        return {"ok": True, "message": tr("连接成功", "Connected")}
    except Exception as exc:
        return {"ok": False, "message": f"{type(exc).__name__}: {exc}"}


def exclusive_operation(name: str):
    """让 Api 方法互斥执行：已有操作进行中时不排队，直接返回忙碌提示（界面按钮与托盘菜单共用）。"""
    def decorator(method):
        @functools.wraps(method)
        def wrapper(self, *args, **kwargs):
            if not self._operation_lock.acquire(blocking=False):
                op_zh = self._operation_name
                op_en = OPERATION_NAMES_EN.get(op_zh, op_zh)
                message = tr(
                    f"正在{op_zh}，请等它完成后再操作",
                    f"Currently {op_en}. Please wait until it finishes.",
                )
                return {"ok": False, "busy": True, "message": message, "error": message}
            self._operation_name = name
            try:
                return method(self, *args, **kwargs)
            finally:
                self._operation_name = ""
                self._operation_lock.release()
        return wrapper
    return decorator


class Api:
    """暴露给前端的 JS API（window.pywebview.api.*）。"""

    def __init__(self, manager: ServerManager, window_ref: dict) -> None:
        self._mgr = manager
        self._window_ref = window_ref
        self._operation_lock = threading.Lock()  # 服务启停、迁移、备份等改动服务状态的操作同一时刻只能有一个
        self._operation_name = ""  # 正在执行的操作名，用于提示"正在xxx"
        self._ui_error_count = 0  # 本次运行已记录的界面脚本错误条数
        self._upgrade_active = False  # 启动流程进行中（其间可能自动升级向量维度），界面据此决定是否继续轮询
        self._upgrade_message = ""  # 向量维度升级结束后给用户看的结果

    def _report_error(self, operation: str, exc: Optional[BaseException] = None, message: str = "",
                      with_server_log: bool = True) -> None:
        """把异常或失败连同当前配置上下文写入 error_log（不含密钥），自身绝不抛异常。"""
        try:
            settings = self._mgr.read_settings()
            context = {
                "服务地址": f"{settings['host']}:{settings['port']}",
                "服务健康": is_server_healthy(settings["host"], settings["port"]),
                "已配置": settings.get("configured"),
                "大模型": settings.get("chat_model"),
                "大模型网关主机": urllib.parse.urlparse(settings.get("gateway") or "").hostname or "",
                "向量模型": settings.get("embedding_model"),
                "向量维度": settings.get("embedding_dimension"),
                "数据目录": settings.get("workspace"),
                "正在执行的操作": self._operation_name,
            }
            tail = self._mgr.read_log_tail() if with_server_log else ""
        except Exception:
            context, tail = {}, ""
        record_error(operation, exc, context, tail, message)

    def report_ui_error(self, message: str, stack: str = "") -> bool:
        """界面里未捕获的脚本错误也记进 error_log；同一次运行最多记录 UI_ERROR_REPORT_LIMIT 条，防止刷屏。"""
        if self._ui_error_count >= UI_ERROR_REPORT_LIMIT:
            return False
        self._ui_error_count += 1
        self._report_error("界面脚本错误", message=f"{str(message)[:500]}\n{str(stack)[:2000]}", with_server_log=False)
        return True

    # ---------- 语言 ----------
    def get_language(self) -> str:
        return get_language()

    def set_language(self, lang: str) -> dict:
        chosen = set_language(lang, persist=True)
        win = self._window_ref.get("window")
        if win is not None and hasattr(win, "set_title"):
            try:
                win.set_title(app_name(chosen))
            except Exception:
                pass
        tray = self._window_ref.get("tray_icon")
        if tray is not None:
            try:
                tray.title = f"{app_name(chosen)} v{read_app_version()}"
                if hasattr(tray, "update_menu"):
                    tray.update_menu()
            except Exception:
                pass
        return {"ok": True, "language": chosen}

    # ---------- 状态 ----------
    def get_status(self) -> dict:
        settings = self._mgr.read_settings()
        host, port = settings["host"], settings["port"]
        running = is_server_healthy(host, port)
        return {
            "running": running,
            "starting": self._mgr.is_starting(running),
            "bot_running": is_bot_healthy(host, port),
            "host": host,
            "port": port,
            "settings": settings,
            "configured": settings.get("configured", False),
            "version": read_app_version(),
            "language": get_language(),
            "upgrade": {
                "active": self._upgrade_active,
                "message": (self._mgr.progress or tr("正在升级向量维度…", "Upgrading vector dimension...")) if self._mgr.upgrading else self._upgrade_message,
                "running": self._mgr.upgrading,
            },
        }

    # ---------- 启动流程 ----------
    @exclusive_operation("启动服务")
    def _boot_services(self) -> None:
        """应用启动时：老安装先升级向量维度，再拉起服务（仅在已配置时）。"""
        try:
            self._upgrade_embedding_dimension()
            settings = self._mgr.read_settings()
            if settings.get("configured") and not is_server_healthy(settings["host"], settings["port"]):
                self._mgr.start(with_bot=True)
        except Exception as exc:
            self._report_error("启动时自动拉起服务异常", exc)
        finally:
            self._upgrade_active = False

    def _upgrade_embedding_dimension(self) -> None:
        """老安装一次性改用默认向量维度并重建索引；出错不阻塞后续启动服务。"""
        self._operation_name = "升级向量维度"  # 被拦下的按钮据此提示
        try:
            outcome = self._mgr.upgrade_embedding_dimension(self._probe_saved_embedding_dimension)
        except Exception as exc:
            self._report_error("升级向量维度异常", exc)
            self._upgrade_message = tr(
                f"升级向量维度失败：{type(exc).__name__}: {exc}；下次启动会继续",
                f"Failed to upgrade vector dimension: {type(exc).__name__}: {exc}; will retry on next launch.",
            )
            return
        finally:
            self._operation_name = "启动服务"
        if outcome is None:
            return
        if outcome.get("ok"):
            self._upgrade_message = tr(
                f"默认向量维度已改为 {DEFAULT_EMBEDDING_DIMENSION}。{outcome.get('message', '')}",
                f"Default vector dimension updated to {DEFAULT_EMBEDDING_DIMENSION}. {outcome.get('message', '')}",
            )
            return
        self._report_error("升级向量维度后重建索引失败", message=str(outcome.get("message"))[:1000])
        self._upgrade_message = tr(
            f"向量维度已改为 {DEFAULT_EMBEDDING_DIMENSION}，但{outcome.get('message')}",
            f"Vector dimension updated to {DEFAULT_EMBEDDING_DIMENSION}, but {outcome.get('message')}",
        )

    def get_stale_agents(self) -> list[dict]:
        """已接入但仍指向旧服务地址的智能体，供界面提示「需重新接入」。"""
        try:
            return self._mgr.stale_agents()
        except Exception:
            return []

    def get_overview(self) -> dict:
        data = self._mgr.overview()
        data["settings"] = self._mgr.read_settings()
        return data

    # ---------- 服务控制 ----------
    def _start_result(self, ok: bool) -> dict:
        """启动/重启的统一返回：成功带端口变化信息，失败带日志末尾与日志目录。"""
        settings = self._mgr.read_settings()
        running = is_server_healthy(settings["host"], settings["port"])
        result: dict[str, Any] = {"ok": ok and running, "running": running, "port": settings["port"]}
        if self._mgr.last_port_change:
            result["port_change"] = self._mgr.last_port_change
        if not result["ok"]:
            result["message"] = tr("服务未能启动，请查看下方日志", "Service failed to start. Check the log below.")
            result["log_tail"] = self._mgr.read_log_tail()
            result["log_dir"] = str(self._mgr.log_dir())
            self._report_error("服务启动失败", message="服务进程拉起后未在超时时间内通过健康检查")
        return result

    @exclusive_operation("启动服务")
    def start_server(self) -> dict:
        return self._start_and_report(restart=False)

    @exclusive_operation("停止服务")
    def stop_server(self) -> dict:
        self._mgr.stop()
        return {"ok": True}

    @exclusive_operation("重启服务")
    def restart_server(self) -> dict:
        return self._start_and_report(restart=True)

    def _start_and_report(self, *, restart: bool) -> dict:
        """启动（或先停止再启动）服务并等待就绪，返回统一的启动结果。"""
        try:
            if restart:
                self._mgr.stop()
                time.sleep(1.0)
            self._mgr.start(with_bot=True)
            settings = self._mgr.read_settings()
            ok = self._mgr.wait_ready(settings["host"], settings["port"], timeout=SERVICE_START_TIMEOUT_SECONDS)
        except WorkspacePathError as exc:
            return {"ok": False, "running": False, "message": str(exc)}
        except Exception as exc:
            self._report_error("重启服务异常" if restart else "启动服务异常", exc)
            return {"ok": False, "running": False, "message": f"{type(exc).__name__}: {exc}",
                    "log_tail": self._mgr.read_log_tail(), "log_dir": str(self._mgr.log_dir())}
        return self._start_result(ok)

    def read_logs(self, source: str = "server") -> dict:
        """日志页：返回服务日志（source=server）或异常日志（source=error）的末尾内容（只读固定上限的尾部）。"""
        if source == "error":
            return read_file_tail_view(error_log_path())
        return self._mgr.read_log_view()

    def get_changelog(self) -> dict:
        """更新日志页：返回当前版本号和各版本的改动。"""
        return {"current": read_app_version(), "releases": read_changelog(get_language())}

    def open_log_dir(self) -> bool:
        """在资源管理器中打开日志目录。"""
        try:
            log_dir = self._mgr.log_dir()
            log_dir.mkdir(parents=True, exist_ok=True)
            os.startfile(str(log_dir))  # noqa: S606 仅打开本机目录
            return True
        except Exception:
            return False

    def get_progress(self) -> str:
        """长耗时操作（迁移、备份、重建索引）的当前进度文字。"""
        return self._mgr.progress

    def get_reindex_counts(self) -> Optional[dict]:
        """重建索引的已向量化/预计总条数；没有在重建时返回 None。"""
        return self._mgr.reindex_counts

    # ---------- 配置 ----------
    @exclusive_operation("保存设置")
    def save_settings(self, payload: dict) -> dict:
        try:
            mismatch = self._check_embedding_dimension(payload)
        except Exception:
            mismatch = None
        if mismatch:
            return mismatch
        try:
            return self._mgr.save_settings(payload)
        except Exception as exc:
            self._report_error("保存设置异常", exc)
            message = f"{type(exc).__name__}: {exc}"
            return {"ok": False, "message": message, "error": message}

    # ---------- 备份、恢复与索引 ----------
    def _pick_file(self, dialog_name: str, **options: Any) -> str:
        """打开系统文件对话框，返回所选路径（取消时为空字符串）。"""
        win = self._window_ref.get("window")
        if win is None:
            return ""
        dialog = getattr(webview.FileDialog, dialog_name)
        # 默认目录（如被重定向的「文档」）不存在时，系统对话框会弹「位置不可用」，改为不指定
        if not Path(options.get("directory", "")).is_dir():
            options.pop("directory", None)
        picked = win.create_file_dialog(dialog, **options)
        if not picked:
            return ""
        return str(picked[0] if isinstance(picked, (list, tuple)) else picked)

    @exclusive_operation("导出备份")
    def export_backup(self) -> dict:
        try:
            if not self._mgr.has_backup_data():
                return {"ok": False, "message": no_backup_data_message()}
            prefix = tr("OpenViking备份", "OpenViking-backup")
            default_name = f"{prefix}-{time.strftime('%Y%m%d-%H%M%S')}.zip"
            file_filter = tr("OpenViking 备份 (*.zip)", "OpenViking Backup (*.zip)")
            destination = self._pick_file(
                "SAVE", directory=str(user_home() / "Documents"), save_filename=default_name,
                file_types=(file_filter,))
            if not destination:
                return {"ok": True, "cancelled": True}
            return self._mgr.export_backup(destination)
        except Exception as exc:
            self._report_error("导出备份异常", exc)
            return {"ok": False, "message": f"{type(exc).__name__}: {exc}"}

    @exclusive_operation("导入备份")
    def import_backup(self) -> dict:
        try:
            file_filter = tr("OpenViking 备份 (*.zip)", "OpenViking Backup (*.zip)")
            source = self._pick_file(
                "OPEN", directory=str(user_home() / "Documents"), file_types=(file_filter,))
            if not source:
                return {"ok": True, "cancelled": True}
            return self._mgr.import_backup(source)
        except Exception as exc:
            self._report_error("导入备份异常", exc)
            return {"ok": False, "message": f"{type(exc).__name__}: {exc}"}

    @exclusive_operation("重建索引")
    def rebuild_index(self) -> dict:
        try:
            result = self._mgr.rebuild_index()
        except Exception as exc:
            self._report_error("重建索引异常", exc)
            return {"ok": False, "message": f"{type(exc).__name__}: {exc}"}
        if not result.get("ok") and not result.get("cancelled"):
            self._report_error("重建索引失败", message=str(result.get("message") or result)[:1000])
        return result

    def cancel_reindex(self) -> bool:
        """放弃等待重建索引（不走互斥锁：重建期间其他操作被锁，只有它能解开）。"""
        self._mgr.reindex_cancel.set()
        return True

    def choose_directory(self, start_dir: str = "") -> dict:
        """打开系统文件夹选择框，返回选中的目录（取消时为空）。"""
        win = self._window_ref.get("window")
        if win is None:
            return {"ok": False, "path": ""}
        try:
            import webview
            initial = Path(start_dir).expanduser() if start_dir else user_home()
            folder_dialog = getattr(getattr(webview, "FileDialog", None), "FOLDER", None) or webview.FOLDER_DIALOG
            result = win.create_file_dialog(folder_dialog, directory=str(initial))
            if result and len(result) > 0:
                chosen = Path(str(result[0]))
                path_error = check_workspace_ascii(chosen)
                if path_error:
                    return {"ok": True, "path": "", "rejected": path_error}
                return {"ok": True, "path": str(chosen)}
            return {"ok": True, "path": ""}
        except Exception as exc:
            return {"ok": False, "path": "", "message": f"{type(exc).__name__}: {exc}"}

    def _resolve_endpoints(self, payload: dict) -> tuple[str, str, str, str]:
        """返回 (大模型网关, 大模型 Key, 向量网关, 向量 Key)；界面不回填已保存的 Key，留空沿用 ov.conf 里的；向量侧留空沿用大模型。"""
        gateway = (payload.get("gateway") or "").strip().rstrip("/")
        api_key = (payload.get("api_key") or "").strip() or self._mgr.saved_api_key()
        embedding_gateway = (payload.get("embedding_gateway") or "").strip().rstrip("/")
        embedding_key = (payload.get("embedding_api_key") or "").strip()
        if not embedding_gateway:
            embedding_gateway, embedding_key = gateway, embedding_key or api_key
        else:
            embedding_key = embedding_key or self._mgr.saved_embedding_api_key()
        return gateway, api_key, embedding_gateway, embedding_key

    def _probe_embedding_dimension(self, gateway: str, api_key: str, model: str) -> Optional[int]:
        """实测向量模型默认返回的维度；请求失败返回 None。"""
        import httpx
        ca = ensure_ca_bundle()
        with httpx.Client(timeout=30.0, verify=ca if ca else True, trust_env=False) as client:
            probe = probe_embedding(client, gateway, api_key, model)
        return probe.get("dimension") if probe.get("ok") else None

    def _probe_saved_embedding_dimension(self) -> Optional[int]:
        """按已保存的配置实测向量维度。"""
        settings = self._mgr.read_settings()
        gateway = (settings["embedding_gateway"] or settings["gateway"]).rstrip("/")
        return self._probe_embedding_dimension(gateway, self._mgr.saved_embedding_api_key(), settings["embedding_model"])

    def _check_embedding_dimension(self, payload: dict) -> Optional[dict]:
        """向量模型或维度变更时实测一次返回维度；配置维度用不了就拒绝保存（否则重建索引会反复失败并熔断）。

        OpenAI 兼容接口（provider=openai）请求时不会带 dimensions 参数，模型返回自己的默认维度，
        比配置长时由服务端截断（仅可缩短的模型适用）。实测失败（网络等）时不拦截，交给后续流程处理。
        """
        current = self._mgr.read_settings()
        model = (payload.get("embedding_model") or "").strip() or current["embedding_model"]
        dimension = int(payload.get("embedding_dimension") or current["embedding_dimension"])
        if (model, dimension) == (current["embedding_model"], int(current["embedding_dimension"])):
            return None
        _, _, embedding_gateway, embedding_key = self._resolve_endpoints(payload)
        if not embedding_gateway or not embedding_key or not model:
            return None
        actual = self._probe_embedding_dimension(embedding_gateway, embedding_key, model)
        if not actual or is_dimension_usable(model, actual, dimension):
            return None
        return {
            "error": tr(
                f"向量模型「{model}」实测返回 {actual} 维，与填写的 {dimension} 维不一致，已拒绝保存。"
                f"请把向量维度改为 {actual}。",
                f"Embedding model '{model}' returned {actual} dimensions, which does not match the configured {dimension}. "
                f"Changes were rejected — please set Dimension to {actual}.",
            ),
            "actual_dimension": actual,
        }

    def test_connection(self, payload: dict) -> dict:
        """分别测试大模型与向量模型；向量模型的网关/Key 留空时沿用大模型。"""
        gateway, api_key, embedding_gateway, embedding_key = self._resolve_endpoints(payload)
        if not gateway or not api_key:
            return {"ok": False, "message": tr("请填写大模型的网关地址和 API Key", "Please enter the LLM gateway URL and API Key.")}
        # target 指定只测其中一个模型；缺省两个都测（兼容旧调用）
        target = payload.get("target")
        try:
            import httpx
            ca = ensure_ca_bundle()
            # 走 OpenViking 自己的 httpx 逻辑，保证证书与代理行为一致
            with httpx.Client(timeout=30.0, verify=ca if ca else True, trust_env=False) as client:
                result = {}
                if target in (None, "embedding"):
                    model = (payload.get("embedding_model") or "").strip()
                    item = probe_embedding(client, embedding_gateway, embedding_key, model)
                    wanted = int(payload.get("embedding_dimension") or 0)
                    if wanted and item.get("dimension"):
                        item["dimension_ok"] = is_dimension_usable(model, item["dimension"], wanted)
                    result["embedding"] = item
                if target in (None, "chat"):
                    result["chat"] = probe_chat(client, gateway, api_key, (payload.get("chat_model") or "").strip())
        except Exception as exc:
            self._report_error("测试模型连接异常", exc, with_server_log=False)
            failure = {"ok": False, "message": f"{type(exc).__name__}: {exc}"}
            result = {name: failure for name in ("embedding", "chat") if target in (None, name)}
        result["ok"] = all(item["ok"] for item in result.values())
        return result

    # ---------- 记忆与资源 ----------
    def list_memories(self, limit: int = 50) -> list[dict]:
        try:
            settings = self._mgr.read_settings()
            base = server_url(settings["host"], settings["port"])
            listing = http_json(
                f"{base}/api/v1/fs/ls?uri=viking://user/default/memories&recursive=true", timeout=10.0
            )
            items: list[dict] = []
            for leaf in (listing.get("result") or []):
                if leaf.get("isDir"):
                    continue
                uri = leaf.get("uri", "")
                items.append({
                    "uri": uri,
                    "name": leaf.get("rel_path") or leaf.get("name") or Path(uri).name,
                    "abstract": (leaf.get("abstract") or "").strip(),
                    "modTime": leaf.get("modTime", ""),
                })
                if len(items) >= limit:
                    return items
            return items
        except Exception:
            return []

    # ---------- 客户端接入 ----------
    def detect_agents(self) -> list[dict]:
        agents = self._mgr.detect_agents()
        return agents

    def install_agents(self, payload: dict) -> dict:
        """官方安装器（Node）加载到 Claude Code/Codex/Copilot 等；兼容客户端用 HTTP MCP。"""
        try:
            result = self._install_agents(payload)
        except Exception as exc:
            self._report_error("智能体接入异常", exc, with_server_log=False)
            return {"ok": False, "output": tr(
                f"[错误] 接入失败：{type(exc).__name__}: {exc}",
                f"[Error] Integration failed: {type(exc).__name__}: {exc}",
            )}
        if not result.get("ok") and result.get("output"):
            harnesses = ",".join(payload.get("harnesses") or [])
            self._report_error("智能体接入失败", message=f"客户端：{harnesses}\n{result['output']}", with_server_log=False)
        return result

    def get_agent_prompt(self, harness: str = "") -> dict:
        """生成「发给智能体、让它自行接入」的提示词；harness 为空时生成通用版本。"""
        settings = self._mgr.read_settings()
        url = server_url(settings["host"], settings["port"])
        lang = get_language()
        spec = next((item for item in AGENT_SPECS if item.harness == harness), None)
        name = spec.display_name(lang) if spec else tr("当前这个智能体", "this agent", lang)
        return {"ok": True, "name": name, "prompt": build_agent_prompt(harness, name, url, lang=lang)}

    def _install_agents(self, payload: dict) -> dict:
        try:
            from . import extra_agents
        except ImportError:
            import extra_agents
        harnesses = payload.get("harnesses") or []
        if not harnesses:
            return {"ok": False, "message": tr("未选择客户端", "No client selected")}
        settings = self._mgr.read_settings()
        url = server_url(settings["host"], settings["port"])
        mcp_url = f"{url}/mcp"
        logs: list[str] = []
        ok = True

        # 1) 官方安装器覆盖的客户端
        official = [h for h in harnesses if h != "workbuddy"]
        if official:
            install_root = RUNTIME_ROOT / "installer"
            install_js = install_root / "memory-plugin-shared" / "installer" / "install.mjs"
            if not install_js.is_file():
                logs.append(tr(f"[错误] 未找到安装器：{install_js}", f"[Error] Installer not found: {install_js}"))
                ok = False
            else:
                # 用 node 副本运行安装器：写进智能体配置的 node 路径来自 PATH 首个 node / 运行者自身，
                # 指向副本才不会在升级覆盖安装时被开着的会话占用
                node_for_agents = ensure_stable_node()
                env = self._mgr.build_env(node=node_for_agents)
                logs.append(tr(f"[node] 智能体将使用：{node_for_agents}", f"[node] Agents will use: {node_for_agents}"))
                env["OPENVIKING_SKIP_VERSION_CHECK"] = "1"
                # 运行安装包内置的安装器副本，不再联网拉取并重执行发布版安装器
                env["OPENVIKING_INSTALLER_REEXEC"] = "0"
                bundle_zip = RUNTIME_ROOT / "marketplace.zip"
                if bundle_zip.is_file():
                    env["OPENVIKING_MARKETPLACE_ARCHIVE_URL"] = bundle_zip.as_uri()
                env["OPENVIKING_URL"] = url
                cmd = [
                    str(node_for_agents),
                    str(install_js),
                    "--yes",
                    "--lang", "en" if is_en() else "zh",
                    "--source", "archive",
                    "--harness", ",".join(official),
                    "--url", url,
                ]
                import subprocess
                dsh_shim = extra_agents.dsh_command_shim(env) if "dsh" in official else contextlib.nullcontext()
                try:
                    with dsh_shim:
                        proc = subprocess.Popen(
                            cmd,
                            cwd=str(user_home()),
                            env=env,
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        )
                        try:
                            out, _ = proc.communicate(timeout=600)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            out, _ = proc.communicate()
                            logs.append((out or "") + tr("\n[错误] 官方安装器执行超时（600 秒）", "\n[Error] Official installer timed out (600s)"))
                            ok = False
                        else:
                            logs.append(out or "")
                            if proc.returncode != 0:
                                ok = False
                except Exception as exc:
                    ok = False
                    logs.append(tr(
                        f"[错误] 官方安装器执行失败：{type(exc).__name__}: {exc}",
                        f"[Error] Official installer failed: {type(exc).__name__}: {exc}",
                    ))

        # 2) WorkBuddy：写 ~/.workbuddy/mcp.json
        if "workbuddy" in harnesses:
            r = extra_agents.install_workbuddy(mcp_url, lang=get_language())
            logs.append(("[WorkBuddy] " + r.get("message", "")))
            ok = ok and bool(r.get("ok"))

        return {"ok": ok, "output": "\n".join(logs)}

    # ---------- 管理界面 ----------
    def open_studio(self) -> bool:
        settings = self._mgr.read_settings()
        url = f"{server_url(settings['host'], settings['port'])}/studio/"
        try:
            import webbrowser
            webbrowser.open(url)
            return True
        except Exception:
            return False

    # ---------- 托盘 ----------
    def hide_to_tray(self) -> None:
        win = self._window_ref.get("window")
        if win is not None:
            win.hide()

    def quit_app(self) -> None:
        self._window_ref["quit"] = True
        try:
            self._mgr.stop()
        except Exception:
            pass
        win = self._window_ref.get("window")
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass
        os._exit(0)


# Windows 命名对象：互斥锁保证只有一个桌面实例，事件用于让新实例唤醒已在托盘里的旧窗口
SINGLE_INSTANCE_MUTEX_NAME = "Local\\OpenVikingPersonal.SingleInstance"
SHOW_WINDOW_EVENT_NAME = "Local\\OpenVikingPersonal.ShowWindow"
ERROR_ALREADY_EXISTS = 183
EVENT_MODIFY_STATE = 0x0002
_single_instance_handles: list = []  # 持有句柄，进程存活期间互斥锁与事件不能被回收


def acquire_single_instance() -> bool:
    """首个实例返回 True；已有实例时通知它显示窗口，并返回 False 让新进程退出。"""
    if os.name != "nt":
        return True
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateEventW.restype = wintypes.HANDLE
    kernel32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.OpenEventW.restype = wintypes.HANDLE
    kernel32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.SetEvent.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    mutex = kernel32.CreateMutexW(None, False, SINGLE_INSTANCE_MUTEX_NAME)
    if mutex and ctypes.get_last_error() != ERROR_ALREADY_EXISTS:
        # 自动复位事件：旧实例的监听线程每被唤醒一次就显示一次窗口
        show_event = kernel32.CreateEventW(None, False, False, SHOW_WINDOW_EVENT_NAME)
        _single_instance_handles.extend([mutex, show_event])
        return True
    existing_event = kernel32.OpenEventW(EVENT_MODIFY_STATE, False, SHOW_WINDOW_EVENT_NAME)
    if existing_event:
        kernel32.SetEvent(existing_event)
        kernel32.CloseHandle(existing_event)
    return False


def watch_show_window_requests(window_ref: dict) -> None:
    """后台线程：新实例启动时被唤醒，把隐藏在托盘的主窗口显示出来。"""
    if os.name != "nt" or len(_single_instance_handles) < 2:
        return
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    show_event = _single_instance_handles[1]
    infinite = 0xFFFFFFFF
    wait_object_0 = 0

    def runner() -> None:
        while kernel32.WaitForSingleObject(show_event, infinite) == wait_object_0:
            win = window_ref.get("window")
            if win is not None:
                try:
                    win.restore()
                    win.show()
                except Exception:
                    pass

    threading.Thread(target=runner, daemon=True).start()


RUNTIME_ROOT = runtime_root()


def app_icon_path() -> Optional[Path]:
    """应用图标：优先 app/assets/openviking.ico，其次安装目录下的 assets。"""
    candidates = [
        APP_DIR / "assets" / "openviking.ico",
        APP_DIR.parent / "assets" / "openviking.ico",
    ]
    for c in candidates:
        if c.is_file():
            return c
    return None


def start_tray(api: Api, window_ref: dict) -> bool:
    """启动系统托盘图标（pystray），在后台线程运行；依赖缺失返回 False（此时关闭窗口应直接退出）。"""
    try:
        from PIL import Image, ImageDraw
        import pystray
    except Exception:
        return False

    def make_image():
        icon_path = app_icon_path()
        if icon_path is not None:
            try:
                return Image.open(icon_path).convert("RGBA")
            except Exception:
                pass
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle([4, 4, 60, 60], radius=14, fill=(26, 26, 26, 255))
        draw.text((18, 16), "OV", fill=(255, 255, 255, 255))
        return img

    def on_open(icon, item):
        win = window_ref.get("window")
        if win is not None:
            win.show()

    def on_studio(icon, item):
        api.open_studio()

    def on_restart(icon, item):
        threading.Thread(target=api.restart_server, daemon=True).start()

    def on_exit(icon, item):
        icon.stop()
        api.quit_app()

    menu = pystray.Menu(
        pystray.MenuItem(lambda item: tr("打开 OpenViking 个人版", "Open OpenViking Personal"), on_open, default=True),
        pystray.MenuItem(lambda item: tr("打开 OpenViking 管理界面", "Open OpenViking Studio"), on_studio),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(lambda item: tr("重启服务", "Restart Service"), on_restart),
        pystray.MenuItem(lambda item: tr("退出", "Quit"), on_exit),
    )
    icon = pystray.Icon("openviking", make_image(), f"{app_name()} v{read_app_version()}", menu)
    window_ref["tray_icon"] = icon

    def runner():
        # 延迟一点，等窗口初始化完成
        time.sleep(1.5)
        icon.run()

    threading.Thread(target=runner, daemon=True).start()
    return True


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--headless", action="store_true", help="不创建窗口，仅启动服务")
    args = parser.parse_args()
    install_excepthooks()  # 未捕获的异常也沉淀到 error_log
    init_desktop_language()

    if not args.headless and not acquire_single_instance():
        return 0  # 已有实例在运行，已通知其显示窗口

    manager = ServerManager()
    window_ref: dict[str, Any] = {"window": None, "quit": False}
    api = Api(manager, window_ref)

    # 首次启动自动写最小配置，并启动服务
    ensure_ca_bundle()
    html_path = APP_DIR / "ui" / "index.html"
    if not html_path.is_file():
        print(f"未找到界面文件：{html_path}", file=sys.stderr)
        return 1

    if args.headless:
        api._boot_services()
        time.sleep(3)
        return 0

    window = webview.create_window(
        app_name(),
        url=html_path.as_uri(),
        js_api=api,
        width=1120,
        height=860,
        min_size=(900, 700),
        confirm_close=False,
        text_select=True,  # pywebview 默认禁止选中文字；放开后日志、报错等内容可选中复制
    )
    window_ref["window"] = window
    watch_show_window_requests(window_ref)

    # 关闭窗口 → 最小化到托盘；只有托盘菜单「退出」才真正退出
    def on_closing():
        # 托盘不可用时放行关闭，否则窗口隐藏后无法再唤出
        if not window_ref.get("tray_ready"):
            return True
        # 返回 False 阻止窗口销毁，改为隐藏
        win = window_ref.get("window")
        if win is not None:
            try:
                win.hide()
            except Exception:
                pass
        return False

    try:
        window.events.closing += on_closing
    except Exception:
        pass

    window_ref["tray_ready"] = start_tray(api, window_ref)
    # 后台拉起服务：升级向量维度要重建索引，耗时较长，不能挡住窗口
    api._upgrade_active = True
    threading.Thread(target=api._boot_services, daemon=True).start()
    icon = app_icon_path()
    webview.start(debug=False, private_mode=False, storage_path=str(ov_home() / "ui"),
                  icon=str(icon) if icon else None)
    # webview.start 返回意味着窗口被销毁（通常是用户真正退出）
    api.quit_app()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
