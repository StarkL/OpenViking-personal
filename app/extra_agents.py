"""官方安装器未覆盖的情况：WorkBuddy 接入、DSH 桌面版提供的 dsh 命令。"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit

try:
    from .agent_catalog import desktop_dsh_launcher, user_home
    from .i18n import tr
except ImportError:  # 直接以脚本运行
    from agent_catalog import desktop_dsh_launcher, user_home
    from i18n import tr


@contextlib.contextmanager
def dsh_command_shim(env: dict) -> Iterator[None]:
    """让官方安装器接入桌面版提供的 dsh 命令；env 是安装器的环境变量，会被就地修改。

    官方安装器按路径认出桌面版启动器后会跳过命令行版，这里在 PATH 最前临时放一个同名转发脚本。
    """
    launcher = desktop_dsh_launcher()
    if launcher is None:
        yield
        return
    with tempfile.TemporaryDirectory(prefix="ov-dsh-") as shim_dir:
        # 批处理按系统代码页读取，安装路径含中文时也能找到
        (Path(shim_dir) / "dsh.cmd").write_text(f'@echo off\n"{launcher}" %*\n', encoding="mbcs")
        env["PATH"] = shim_dir + os.pathsep + env["PATH"]
        # 转发脚本挡住了 PATH 上的原启动器，接入桌面版时仍能找到它
        env.setdefault("OPENVIKING_DSH_DESKTOP_CLI", str(launcher))
        yield


def _mcp_entry(url: str) -> dict[str, Any]:
    return {"type": "http", "url": url}


def _js_url_origin(url: str) -> str:
    """按浏览器 URL.origin 规则取来源（协议 + 主机 + 非默认端口），用作 WorkBuddy 信任哈希输入。"""
    parts = urlsplit(url)
    scheme = (parts.scheme or "http").lower()
    host = (parts.hostname or "").lower()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    default_port = {"http": 80, "https": 443}.get(scheme)
    port = parts.port
    if port is not None and port != default_port:
        host = f"{host}:{port}"
    return f"{scheme}://{host}"


def _workbuddy_trust_key(mcp_url: str, server_id: str = "openviking") -> str:
    """WorkBuddy 的信任键：sha256(origin)::服务名，见安装包 McpTrustStore。"""
    digest = hashlib.sha256(_js_url_origin(mcp_url).encode("utf-8")).hexdigest()
    return f"{digest}::{server_id}"


def approve_workbuddy_server(mcp_url: str, server_id: str = "openviking") -> tuple[bool, bool]:
    """把 OpenViking 写入 WorkBuddy 的信任记录 mcp-approvals.json。

    返回 (是否写入成功, 是否原本已信任)。WorkBuddy 运行中会缓存快照，写入后需重启才生效。
    """
    path = user_home() / ".workbuddy" / "mcp-approvals.json"
    key = _workbuddy_trust_key(mcp_url, server_id)
    try:
        text = path.read_text(encoding="utf-8") if path.exists() else "{}"
        data = json.loads(text) if text.strip() else {}
    except Exception:
        return False, False  # 解析失败时不写入，避免覆盖用户已有的信任记录
    if not isinstance(data, dict):
        return False, False
    if key in data:
        return True, True
    data[key] = int(time.time() * 1000)
    try:
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return True, False
    except Exception:
        return False, False


def install_workbuddy(mcp_url: str, lang: str | None = None) -> dict[str, Any]:
    """把 OpenViking 的 HTTP MCP 写入 ~/.workbuddy/mcp.json，并登记首次连接信任。"""
    path = user_home() / ".workbuddy" / "mcp.json"
    if not path.parent.exists():
        return {"ok": False, "message": tr(
            "未找到 ~/.workbuddy，WorkBuddy 可能未安装或未启动过",
            "~/.workbuddy not found. WorkBuddy may not be installed or launched yet.",
            lang,
        )}
    backup = None
    try:
        text = path.read_text(encoding="utf-8") if path.exists() else "{}"
        data = json.loads(text) if text.strip() else {}
    except Exception as exc:
        return {"ok": False, "message": tr(
            f"读取 mcp.json 失败：{exc}",
            f"Failed to read mcp.json: {exc}",
            lang,
        )}
    servers = data.setdefault("mcpServers", {})
    config_changed = servers.get("openviking") != _mcp_entry(mcp_url)
    if config_changed:
        if path.exists():
            backup = path.with_name(f"mcp.json.bak-{time.strftime('%Y%m%d-%H%M%S')}")
            shutil.copy2(path, backup)
        servers["openviking"] = _mcp_entry(mcp_url)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    approved_ok, already_trusted = approve_workbuddy_server(mcp_url)
    if config_changed:
        head = tr(
            f"已写入 {path}" + (f"（备份：{backup.name}）" if backup else ""),
            f"Updated {path}" + (f" (backup: {backup.name})" if backup else ""),
            lang,
        )
    else:
        head = tr("WorkBuddy 已是最新配置", "WorkBuddy is already up to date", lang)
    if approved_ok and already_trusted:
        tail = tr("；信任记录已存在", "; trust entry already exists", lang)
    elif approved_ok:
        tail = tr(
            "；已自动登记信任（WorkBuddy 若已打开，请重启使其生效）",
            "; trust registered automatically (restart WorkBuddy if it is currently open)",
            lang,
        )
    else:
        tail = tr(
            "；未能自动登记信任，请在 WorkBuddy 的「连接器 → 自定义连接器」中对 openviking 点击「信任」",
            "; could not register trust automatically — click Trust for openviking in WorkBuddy under Connectors -> Custom Connectors",
            lang,
        )
    return {"ok": True, "message": head + tail}
