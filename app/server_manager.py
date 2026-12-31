"""OpenViking 服务进程管理：启停、健康检查、配置与数据目录管理。"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlsplit, urlunsplit

try:
    from .agent_catalog import detect_all_agents, stale_agent_endpoints, user_home
    from .data_tools import (
        archive_vector_index,
        embedding_signature,
        export_backup,
        inspect_backup,
        restore_backup,
        run_reindex,
        workspace_has_data,
    )
    from .i18n import is_en, load_personal_state, tr, update_personal_state
except ImportError:  # 直接以脚本运行
    from agent_catalog import detect_all_agents, stale_agent_endpoints, user_home
    from data_tools import (
        archive_vector_index,
        embedding_signature,
        export_backup,
        inspect_backup,
        restore_backup,
        run_reindex,
        workspace_has_data,
    )
    from i18n import is_en, load_personal_state, tr, update_personal_state

APP_NAME = "OpenViking 个人版"
DEFAULT_HOST = "127.0.0.1"
# 新安装的默认端口。1933 容易落入 Hyper-V/WSL2/Docker 的 Windows 保留端口段（WinError 10013）
DEFAULT_PORT = 19330
PORT_SEARCH_RANGE = 150  # 默认端口不可用时，向后顺延探测的端口个数（Windows 保留段可宽达 100）
MIN_USER_PORT = 1024  # 设置页允许填写的最小端口（低位端口需管理员权限）
BOT_PORT = 18790
BOT_SHELL_IMAGE = "vikingbot.exe"  # VikingBot 的启动壳，其子 python.exe 才监听 BOT_PORT
LOG_TAIL_LINES = 20  # 启动失败时展示的日志行数
LOG_VIEW_MAX_BYTES = 256 * 1024  # 日志页每次最多读取的尾部字节数，限制内存占用
LOG_VIEW_MAX_LINES = 500  # 日志页最多展示的行数
DEFAULT_LOG_NAME = "server.log"  # 服务日志文件名
SERVICE_START_TIMEOUT_SECONDS = 900  # 等待服务就绪的最长时间，与服务端等 VikingBot 的上限一致；进程退出会立即判失败
MEMORY_STATS_TIMEOUT_SECONDS = 15.0  # 概览页记忆条数接口的超时，慢机器首次查询较慢
NO_BACKUP_DATA_MESSAGE = "还没有可备份的数据：服务启动并产生记忆或资源后才有数据可导出。"
NO_BACKUP_DATA_MESSAGE_EN = "No data to back up yet: start the service and create memories or resources before exporting."


def no_backup_data_message(lang: Optional[str] = None) -> str:
    return tr(NO_BACKUP_DATA_MESSAGE, NO_BACKUP_DATA_MESSAGE_EN, lang)
# 默认大模型网关示例地址（OpenAI 兼容接口）：新安装预填，使用前按实际服务修改并补充 API Key
DEFAULT_GATEWAY = "https://api.example.com/v1"
DEFAULT_EMBEDDING_DIMENSION = 1024  # 默认向量维度
# 支持“缩短维度”的向量模型名前缀：实测维度大于配置值时，服务端截断后仍可用
SHORTENABLE_EMBEDDING_PREFIXES = ("text-embedding-3-",)
# 老安装一次性改用默认向量维度的进度：切换中 → 待重建索引 → 已完成（完成后不再改动用户配置）
UPGRADE_STATE_KEY = "embedding_dimension_upgrade"
UPGRADE_SWITCHING = "switching"
UPGRADE_REINDEX_PENDING = "reindex_pending"
UPGRADE_DONE = "done"


def read_app_version() -> str:
    """读取安装包版本号（app\\VERSION）；读不到时返回「未知」，不影响程序运行。"""
    try:
        return (Path(__file__).resolve().parent / "VERSION").read_text(encoding="utf-8").strip() or tr("未知", "unknown")
    except OSError:
        return tr("未知", "unknown")


CHANGELOG_NAME = "更新日志.md"  # 中文更新日志，界面「更新日志」页读它
CHANGELOG_NAME_EN = "CHANGELOG.md"  # 英文更新日志
CHANGELOG_TITLE_PATTERN = re.compile(r"^##\s+(?P<version>[^（(]+?)\s*(?:[（(](?P<date>[^）)]*)[）)])?\s*$")


def parse_changelog(text: str) -> list[dict]:
    """解析更新日志：「## 版本（日期）」「### 分类」「- 条目」三种行，其余忽略。"""
    releases: list[dict] = []
    section: Optional[dict] = None
    for line in text.splitlines():
        title = CHANGELOG_TITLE_PATTERN.match(line)
        if title:
            releases.append({"version": title["version"], "date": title["date"] or "", "sections": []})
            section = None
        elif line.startswith("### ") and releases:
            section = {"title": line[4:].strip(), "items": []}
            releases[-1]["sections"].append(section)
        elif line.startswith("- ") and section is not None:
            section["items"].append(line[2:].strip())
    return releases


def read_changelog(lang: Optional[str] = None) -> list[dict]:
    """读取随程序发布的更新日志（按语言选择英文或中文）；读不到时回退或返回空列表。"""
    base = Path(__file__).resolve().parent
    candidates = [CHANGELOG_NAME_EN, CHANGELOG_NAME] if is_en(lang) else [CHANGELOG_NAME, CHANGELOG_NAME_EN]
    for filename in candidates:
        try:
            text = (base / filename).read_text(encoding="utf-8-sig")
            # 维护说明写在 HTML 注释里，里面的示例行不能当成内容
            return parse_changelog(re.sub(r"<!--.*?-->", "", text, flags=re.S))
        except (OSError, UnicodeDecodeError):
            continue
    return []


def ov_home() -> Path:
    """OpenViking 的配置与数据根目录（~/.openviking）。"""
    return user_home() / ".openviking"


def ov_conf_path() -> Path:
    return ov_home() / "ov.conf"


def ovcli_conf_path() -> Path:
    return ov_home() / "ovcli.conf"


def runtime_root() -> Path:
    """运行时目录：安装包内的 runtime（python/node），开发时为项目 build/runtime。"""
    env = os.environ.get("OV_PERSONAL_RUNTIME")
    if env:
        return Path(env)
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "runtime"
    here = Path(__file__).resolve().parent
    candidates = [
        here.parent / "runtime",
        here.parent / "build" / "runtime",
    ]
    for c in candidates:
        if c.is_dir():
            return c
    return candidates[1]


def runtime_python() -> Path:
    exe = runtime_root() / "python" / "python.exe"
    if exe.is_file():
        return exe
    return Path(sys.executable)


def runtime_node() -> Path:
    for name in ("node.exe", "node"):
        exe = runtime_root() / "node" / name
        if exe.is_file():
            return exe
    return Path("node")


def stable_node_path() -> Path:
    """智能体配置里使用的 node 副本位置。放在安装目录之外，升级覆盖安装时不会被开着的会话占用。"""
    return ov_home() / "bin" / "node.exe"


def ensure_stable_node() -> Path:
    """把运行时 node 复制到稳定位置并返回路径。

    副本已是同一份（大小与修改时间一致）就不再复制；副本正被会话占用而无法更新时沿用旧副本，
    没有任何副本可用时回退到运行时自带的 node，不让接入因此失败。
    """
    source = runtime_node()
    target = stable_node_path()
    if not source.is_file():
        return source
    temp = target.with_name(target.name + ".new")
    try:
        if target.is_file():
            same_size = target.stat().st_size == source.stat().st_size
            same_time = int(target.stat().st_mtime) == int(source.stat().st_mtime)
            if same_size and same_time:
                return target
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, temp)  # copy2 保留修改时间，下次才能判断「已是同一份」
        os.replace(temp, target)
        return target
    except OSError:
        temp.unlink(missing_ok=True)
        return target if target.is_file() else source


def http_json(url: str, *, timeout: float = 3.0, method: str = "GET", body: Optional[dict] = None) -> Any:
    """直连本机回环地址（绕过系统代理）请求 JSON。"""
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read()
        return json.loads(raw.decode("utf-8")) if raw else None


def server_url(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> str:
    return f"http://{host}:{port}"


def is_server_healthy(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> bool:
    try:
        data = http_json(f"{server_url(host, port)}/health", timeout=2.0)
        return bool(isinstance(data, dict) and data.get("healthy"))
    except Exception:
        return False


def is_bot_healthy(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> bool:
    try:
        data = http_json(f"{server_url(host, port)}/bot/v1/health", timeout=2.0)
        return bool(isinstance(data, dict) and str(data.get("status")) == "healthy")
    except Exception:
        return False


def load_ov_conf() -> dict:
    p = ov_conf_path()
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        # 配置损坏时先备份原文件，避免随后用默认值覆盖导致 API Key 丢失
        shutil.copy2(p, p.with_name(f"{p.name}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}"))
        return {}


def save_ov_conf(data: dict) -> None:
    p = ov_conf_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    # 先写临时文件再替换，避免中途失败留下半截配置
    temp = p.with_name(p.name + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(p)


def personal_state_path() -> Path:
    """个人版自己的状态文件（不放进 ov.conf，避免服务端校验到未知字段）。"""
    return ov_home() / "personal-state.json"


def load_upgrade_state() -> str:
    try:
        return str(load_personal_state().get(UPGRADE_STATE_KEY) or "")
    except Exception:
        return ""


def save_upgrade_state(state: str) -> None:
    update_personal_state(**{UPGRADE_STATE_KEY: state})


def is_dimension_usable(model: str, actual: int, dimension: int) -> bool:
    """模型实测返回 actual 维时，能否按 dimension 维使用：维度相同，或可缩短的模型返回得更长。"""
    if actual == dimension:
        return True
    return actual > dimension and str(model).startswith(SHORTENABLE_EMBEDDING_PREFIXES)


def load_ovcli_conf() -> dict:
    p = ovcli_conf_path()
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_ovcli_conf(data: dict) -> None:
    p = ovcli_conf_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def resolve_workspace_path(workspace: str) -> Path:
    """把配置里的数据目录（支持 ~ 和环境变量）解析为绝对路径。"""
    text = (workspace or "").strip() or "~/.openviking/data"
    text = os.path.expandvars(text)
    if text.startswith("~"):
        text = str(user_home()) + text[1:]
    return Path(text).expanduser()


class WorkspacePathError(RuntimeError):
    """数据目录路径不被底层向量库支持。"""


def check_workspace_ascii(path: Path) -> str:
    """向量库引擎（C++）在 Windows 上打不开含中文等非 ASCII 字符的路径，返回错误信息（空字符串表示通过）。"""
    if str(path).isascii():
        return ""
    return tr(
        f"数据目录「{path}」含中文等非英文字符，底层向量库在 Windows 上无法打开。"
        "请在设置里改用纯英文路径（如 D:\\OpenViking-data）；用户名含中文时默认目录也不可用。",
        f"Data directory '{path}' contains non-ASCII characters, which the native vector database cannot open on Windows. "
        "Please choose an ASCII-only path in Settings (e.g., D:\\OpenViking-data).",
    )


def validate_workspace_target(old_workspace: str, new_workspace: str) -> str:
    """校验目标目录是否可迁移，返回错误信息（空字符串表示通过）。"""
    old_path = resolve_workspace_path(old_workspace)
    new_path = resolve_workspace_path(new_workspace)
    path_error = check_workspace_ascii(new_path)
    if path_error:
        return path_error
    try:
        old_resolved = old_path.resolve()
        new_resolved = new_path.resolve()
    except OSError:
        old_resolved, new_resolved = old_path, new_path
    if new_resolved == old_resolved:
        return ""
    if new_resolved in old_resolved.parents or old_resolved in new_resolved.parents:
        return tr(
            "新数据目录不能位于旧目录内部，也不能包含旧目录",
            "The new data directory cannot be inside or contain the current data directory.",
        )
    return ""


def migrate_workspace(old_workspace: str, new_workspace: str) -> dict:
    """把现有数据目录复制到新目录，旧目录保留作备份。调用前应先停止服务。"""
    old_path = resolve_workspace_path(old_workspace)
    new_path = resolve_workspace_path(new_workspace)
    validation_error = validate_workspace_target(old_workspace, new_workspace)
    if validation_error:
        return {"ok": False, "message": validation_error}
    try:
        old_resolved = old_path.resolve()
        new_resolved = new_path.resolve()
    except OSError:
        old_resolved, new_resolved = old_path, new_path
    if old_resolved == new_resolved:
        return {"ok": True, "copied": 0, "from": str(old_path), "to": str(new_path),
                "message": tr("数据目录未变化", "Data directory unchanged")}
    copied = 0
    try:
        new_path.mkdir(parents=True, exist_ok=True)
        if old_path.is_dir():
            for root, _dirs, files in os.walk(old_path):
                rel = Path(root).relative_to(old_path)
                dest_root = new_path / rel
                dest_root.mkdir(parents=True, exist_ok=True)
                for name in files:
                    if name == ".openviking.lock":
                        continue
                    shutil.copy2(Path(root) / name, dest_root / name)
                    copied += 1
    except Exception as exc:
        return {"ok": False, "message": tr(
            f"迁移数据失败：{type(exc).__name__}: {exc}",
            f"Failed to migrate data: {type(exc).__name__}: {exc}",
        )}
    return {"ok": True, "copied": copied, "from": str(old_path), "to": str(new_path),
            "message": tr(f"已复制 {copied} 个文件到新数据目录", f"Copied {copied} files to the new data directory")}


def listening_pids(port: int) -> list[int]:
    """返回本机正在监听指定 TCP 端口的进程 PID 列表（Windows 通过 netstat 查询）。"""
    pids: list[int] = []
    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        out = subprocess.run(
            ["netstat", "-ano", "-p", "TCP"],
            capture_output=True,
            text=True,
            errors="replace",  # 中文系统的表头不是 UTF-8，解码失败会让结果变空，导致误判端口已释放
            timeout=5,
            creationflags=creationflags,
        ).stdout or ""
        for line in out.splitlines():
            parts = line.split()
            if len(parts) < 5 or not parts[0].upper().startswith("TCP") or parts[3].upper() != "LISTENING":
                continue
            local = parts[1]
            if local.rsplit(":", 1)[-1] == str(port):
                try:
                    pids.append(int(parts[4]))
                except ValueError:
                    pass
    except Exception:
        pass
    return pids


def kill_pid_tree(pid: int) -> None:
    """结束进程及其子进程树（Windows 用 taskkill /T /F）。"""
    if pid <= 0:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            os.kill(pid, signal.SIGTERM)
    except Exception:
        pass


def process_image_path(pid: int) -> str:
    """返回进程的可执行文件完整路径；无权限或进程不存在时返回空字符串。"""
    if os.name != "nt" or pid <= 0:
        return ""
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    process_query_limited_information = 0x1000
    handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
    if not handle:
        return ""
    try:
        buffer = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buffer))
        if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return buffer.value
        return ""
    finally:
        kernel32.CloseHandle(handle)


def is_runtime_process(pid: int) -> bool:
    """进程是否来自 OpenViking 便携运行时（安装版或开发版的 runtime\\python、runtime\\node）。

    停止服务时只结束这类进程，避免端口被其他无关程序占用时误杀。
    """
    image = process_image_path(pid).replace("/", "\\").lower()
    return (
        "\\runtime\\python\\" in image
        or "\\runtime\\node\\" in image
        or "\\runtime\\bin\\" in image  # vikingbot.exe 等启动壳所在目录
    )


def find_pids_by_image_name(image_name: str) -> list[int]:
    """按进程映像名（如 vikingbot.exe）列出 PID，仅 Windows 可用。"""
    if os.name != "nt":
        return []
    try:
        output = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {image_name}", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
    except Exception:
        return []
    pids: list[int] = []
    for line in output.splitlines():
        columns = [item.strip('"') for item in line.split('","')]
        if len(columns) >= 2 and columns[0].strip('"').lower() == image_name.lower() and columns[1].isdigit():
            pids.append(int(columns[1]))
    return pids


def is_port_bindable(host: str, port: int) -> bool:
    """能否在该地址监听端口；被占用或落入系统保留段（WinError 10013）都返回 False。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind((host, port))
            return True
        except OSError:
            return False


def find_available_port(host: str, preferred: int, search_range: int = PORT_SEARCH_RANGE) -> Optional[int]:
    """从 preferred 起依次探测，返回第一个可监听的端口；全部不可用返回 None。"""
    for port in range(preferred, min(preferred + search_range, 65535)):
        if is_port_bindable(host, port):
            return port
    return None


def sync_port_in_confs(new_port: int) -> None:
    """服务端口变化后，同步 ov.conf 的 server.port 与 ovcli.conf 里指向本机的 url。"""
    conf = load_ov_conf()
    if conf:
        conf.setdefault("server", {})["port"] = new_port
        save_ov_conf(conf)
    cli_conf = load_ovcli_conf()
    url = cli_conf.get("url") if isinstance(cli_conf, dict) else None
    if not url:
        return
    parts = urlsplit(url)
    if (parts.hostname or "").lower() not in ("127.0.0.1", "localhost", "::1"):
        return  # 指向远端服务时不改
    host = parts.hostname if ":" not in (parts.hostname or "") else f"[{parts.hostname}]"
    cli_conf["url"] = urlunsplit((parts.scheme, f"{host}:{new_port}", parts.path, parts.query, parts.fragment))
    save_ovcli_conf(cli_conf)


def default_ov_conf(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> dict:
    return {
        "service_name": "openviking-server",
        "embedding": {
            "max_concurrent": 4,
            "max_retries": 3,
            "dense": {
                "provider": "openai",
                "api_base": DEFAULT_GATEWAY,
                "api_key": "",
                "model": "text-embedding-3-large",
                "dimension": DEFAULT_EMBEDDING_DIMENSION,
                "encoding_format": "float",
            },
        },
        "vlm": {
            "provider": "openai",
            "api_base": DEFAULT_GATEWAY,
            "api_key": "",
            "model": "deepseek-v4.1-flash",
            "max_concurrent": 4,
            "max_retries": 3,
            "timeout": 120,
        },
        "storage": {
            "workspace": "~/.openviking/data",
            "agfs": {"backend": "local"},
            "vectordb": {"name": "context", "backend": "local"},
        },
        "queue_workers": {
            "add_resource": {"max_concurrent": 2},
            "session_commit": {"max_concurrent": 2},
            "external_task": {"max_concurrent": 4},
            "reindex": {"max_concurrent": 1},
        },
        "server": {"host": host, "port": port, "cors_origins": []},
    }


def restrict_cors_origins() -> None:
    """ov.conf 未设置跨域来源时写入空列表：服务端默认放行任意网页（*），而本机 Studio 与接口同源，用不到跨域。"""
    conf = load_ov_conf()
    if not conf:
        return
    server = conf.setdefault("server", {})
    if "cors_origins" in server:
        return  # 用户自己设置过的值不覆盖
    server["cors_origins"] = []
    save_ov_conf(conf)


def ensure_ov_conf(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> dict:
    data = load_ov_conf()
    if data:
        return data
    data = default_ov_conf(host, port)
    save_ov_conf(data)
    return data


def read_file_tail_view(path: Path, max_bytes: int = LOG_VIEW_MAX_BYTES, max_lines: int = LOG_VIEW_MAX_LINES) -> dict:
    """读取文本文件末尾供日志页展示；只读固定上限的尾部，不会把整个文件载入内存。"""
    if not path.is_file():
        return {"path": str(path), "size": 0, "text": "", "truncated": False}
    try:
        size = path.stat().st_size
        with open(path, "rb") as fp:
            fp.seek(max(0, size - max_bytes))
            raw = fp.read()
    except OSError as exc:
        return {"path": str(path), "size": 0, "text": tr(f"读取日志失败：{exc}", f"Failed to read log: {exc}"), "truncated": False}
    lines = raw.decode("utf-8", errors="replace").splitlines()
    cut_by_bytes = size > max_bytes
    if cut_by_bytes and lines:
        lines = lines[1:]  # 起点可能落在一行中间，丢弃这个不完整的首行
    truncated = cut_by_bytes or len(lines) > max_lines
    return {"path": str(path), "size": size, "text": "\n".join(lines[-max_lines:]), "truncated": truncated}


def resolve_secret(raw: str) -> str:
    """解析配置里的密钥：支持 ${ENV} 引用，引用的环境变量未设置时视为空。"""
    if raw.startswith("${") and raw.endswith("}"):
        return os.environ.get(raw[2:-1], "")
    return raw


def model_signature(conf: dict) -> tuple:
    """大模型与向量模型的连接参数（网关、Key、模型名），用于判断改动后服务是否需要重启。"""
    vlm = conf.get("vlm") or {}
    dense = (conf.get("embedding") or {}).get("dense") or {}
    return tuple((section.get(field) or "") for section in (vlm, dense) for field in ("api_base", "api_key", "model"))


def apply_model_settings(conf: dict, payload: dict) -> None:
    """把设置页提交的模型参数写入 ov.conf。

    向量模型的网关/Key 留空表示沿用大模型：此前就是沿用的，大模型改了它跟着改；
    此前是单独配置的，清空网关则整体恢复为沿用。
    """
    vlm = conf.setdefault("vlm", {})
    dense = conf.setdefault("embedding", {}).setdefault("dense", {})
    old_gateway = vlm.get("api_base") or dense.get("api_base") or ""
    old_key = vlm.get("api_key") or dense.get("api_key") or ""
    gateway_inherited = (dense.get("api_base") or old_gateway) == old_gateway
    key_inherited = (dense.get("api_key") or old_key) == old_key

    new_gateway = payload.get("gateway") or old_gateway
    new_key = payload.get("api_key") or old_key
    vlm["api_base"] = new_gateway
    vlm["api_key"] = new_key
    if payload.get("chat_model"):
        vlm["model"] = payload["chat_model"]

    requested_gateway = payload.get("embedding_gateway")
    if requested_gateway is None:
        own_gateway = "" if gateway_inherited else dense["api_base"]
    else:
        own_gateway = requested_gateway.strip()
    resets_to_inherit = requested_gateway is not None and not own_gateway and not gateway_inherited
    own_key = (payload.get("embedding_api_key") or "").strip()
    if not own_key and not key_inherited and not resets_to_inherit:
        own_key = dense["api_key"]
    dense["api_base"] = own_gateway or new_gateway
    dense["api_key"] = own_key or new_key
    if payload.get("embedding_model"):
        dense["model"] = payload["embedding_model"]
    if payload.get("embedding_dimension"):
        dense["dimension"] = int(payload["embedding_dimension"])


def ensure_ca_bundle() -> Optional[str]:
    """把 Windows 系统受信任根证书与 certifi 合并，返回 PEM 路径。"""
    try:
        import ssl
        import certifi
    except Exception:
        return None
    try:
        pem_parts = []
        for der, enc, trust in ssl.enum_certificates("ROOT"):
            if trust is False:
                continue
            if enc == "x509_asn":
                pem_parts.append(ssl.DER_cert_to_PEM_cert(der))
        certifi_pem = Path(certifi.where()).read_text(encoding="utf-8")
        target = ov_home() / "certs" / "company-ca-bundle.pem"
        if target.is_file() and target.stat().st_size > 100_000:
            return str(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        merged = certifi_pem.rstrip() + "\n\n# === Windows system roots ===\n" + "".join(pem_parts)
        target.write_text(merged, encoding="utf-8")
        return str(target)
    except Exception:
        return None


class ServerManager:
    """管理便携运行时里的 OpenViking Server 与 VikingBot 子进程。"""

    def __init__(self, log_dir: Optional[Path] = None) -> None:
        self._proc: Optional[subprocess.Popen] = None
        self._log_dir = log_dir or ov_home() / "logs"
        self._log_fp = None
        self._log_path: Optional[Path] = None
        self._log_start_offset = 0  # 本次启动前日志文件的长度，用于只取本次启动产生的日志
        self.last_port_change: Optional[dict] = None  # 最近一次启动时端口被顺延的记录：{"old", "new"}
        self.progress = ""  # 长耗时操作（迁移、备份、重建索引）当前进度文字，供界面轮询
        self.reindex_counts: Optional[dict] = None  # 重建索引进度 {"done": 已向量化条数, "total": 预计总条数}
        self.reindex_cancel = threading.Event()  # 置位后，等待重建索引的轮询立即放弃
        self.upgrading = False  # 正在自动升级向量维度，界面据此显示进度横幅
        self._became_ready = False  # 本次拉起的服务是否通过过健康检查

    # ---------- 环境 ----------
    def build_env(self, node: Optional[Path] = None) -> dict:
        """构造子进程环境。node 指定时它所在目录排在 PATH 最前，官方安装器会把 PATH 上第一个 node 写进智能体配置。"""
        env = os.environ.copy()
        py = runtime_python()
        runtime_node_exe = runtime_node()
        bin_dir = runtime_root() / "bin"
        paths = [str(bin_dir), str(py.parent), str(runtime_node_exe.parent)]
        if node is not None and node.parent != runtime_node_exe.parent:
            paths.insert(0, str(node.parent))
        env["PATH"] = os.pathsep.join(paths + [env.get("PATH", "")])
        # 确保子进程使用便携运行时的 Python，避免误用系统 Python
        env["PYTHONPATH"] = str(py.parent / "Lib" / "site-packages")
        env["PYTHONUNBUFFERED"] = "1"
        # 中文 Windows 默认 GBK，强制 UTF-8 才能让日志与界面读取一致
        env["PYTHONUTF8"] = "1"
        # 不读取用户级 site-packages，避免机器上已有的包掩盖或污染便携运行时
        env["PYTHONNOUSERSITE"] = "1"
        # 本地回环直连，不走系统代理
        no_proxy = env.get("NO_PROXY") or ""
        parts = [p.strip() for p in no_proxy.split(",") if p.strip()]
        for item in ("127.0.0.1", "localhost"):
            if item not in parts:
                parts.append(item)
        env["NO_PROXY"] = ",".join(parts)
        env["no_proxy"] = env["NO_PROXY"]
        ca = ensure_ca_bundle()
        if ca:
            env["SSL_CERT_FILE"] = ca
        env["OPENVIKING_CONFIG_FILE"] = str(ov_conf_path())
        # 跳过 litellm 启动时的远程价格表拉取，避免启动耗时 10s+ 与离线失败
        env["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
        return env

    # ---------- 进程 ----------
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def is_starting(self, healthy: bool) -> bool:
        """进程已拉起但还没就绪过；就绪后偶尔一次健康检查超时不算启动中。"""
        if healthy:
            self._became_ready = True
        return not self._became_ready and self.is_running()

    def ensure_port_available(self) -> Optional[dict]:
        """启动前确认端口可监听；不可用时顺延到下一个空闲端口并同步配置，返回 {"old","new"}。"""
        settings = self.read_settings()
        host, port = settings["host"], int(settings["port"])
        if is_port_bindable(host, port):
            return None
        new_port = find_available_port(host, port + 1)
        if new_port is None:
            raise RuntimeError(tr(
                f"端口 {port} 不可用，且 {port + 1}-{port + PORT_SEARCH_RANGE} 范围内没有空闲端口",
                f"Port {port} is unavailable, and no free port was found in range {port + 1}-{port + PORT_SEARCH_RANGE}.",
            ))
        sync_port_in_confs(new_port)
        return {"old": port, "new": new_port}

    def start(self, *, with_bot: bool = True, log_name: str = "server.log") -> bool:
        self.last_port_change = None
        if self.is_running():
            return True
        settings = self.read_settings()
        path_error = check_workspace_ascii(resolve_workspace_path(settings["workspace"]))
        if path_error:
            raise WorkspacePathError(path_error)
        if is_server_healthy(settings["host"], settings["port"]):
            return True  # 该端口上已有可用的 OpenViking 服务（例如由另一个实例拉起）
            return True  # 该端口上已有可用的 OpenViking 服务（例如由另一个实例拉起）
        if any(is_runtime_process(pid) for pid in listening_pids(int(settings["port"]))):
            return True  # 便携运行时的服务进程正在占用该端口（还在初始化），不要当成端口冲突去顺延
        self.last_port_change = self.ensure_port_available()
        restrict_cors_origins()  # 覆盖安装的老配置在服务启动前补上
        py = runtime_python()
        self._log_dir.mkdir(parents=True, exist_ok=True)
        self._log_path = self._log_dir / log_name
        self._log_start_offset = self._log_path.stat().st_size if self._log_path.is_file() else 0
        self._log_fp = open(self._log_path, "ab")
        cmd = [str(py), str(Path(__file__).resolve().parent / "server_entry.py")]
        if with_bot:
            cmd.append("--with-bot")
        cmd += ["--config", str(ov_conf_path())]
        self._became_ready = False
        self._proc = subprocess.Popen(
            cmd,
            cwd=str(user_home()),
            env=self.build_env(),
            stdout=self._log_fp,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        return True

    def log_dir(self) -> Path:
        return self._log_dir

    def read_log_tail(self, max_lines: int = LOG_TAIL_LINES) -> str:
        """读取本次启动以来日志的最后几行，用于展示启动失败原因。"""
        path = self._log_path
        if path is None or not path.is_file():
            return ""
        try:
            with open(path, "rb") as fp:
                fp.seek(self._log_start_offset)
                text = fp.read().decode("utf-8", errors="replace")
        except OSError:
            return ""
        return "\n".join(text.strip().splitlines()[-max_lines:])

    def read_log_view(self, max_bytes: int = LOG_VIEW_MAX_BYTES, max_lines: int = LOG_VIEW_MAX_LINES) -> dict:
        """读取服务日志文件末尾，供日志页展示；只读固定上限的尾部，不会把整个日志载入内存。"""
        return read_file_tail_view(self._log_path or (self._log_dir / DEFAULT_LOG_NAME), max_bytes, max_lines)

    def stop(self, timeout: float = 15.0) -> None:
        proc = self._proc
        if proc is not None and proc.poll() is None:
            # terminate() 在 Windows 上只硬杀父进程，会留下 vikingbot.exe 等子进程；改为整棵进程树一起结束
            kill_pid_tree(proc.pid)
            try:
                proc.wait(timeout=timeout)
            except Exception:
                pass
        self._proc = None
        if self._log_fp is not None:
            try:
                self._log_fp.close()
            except Exception:
                pass
            self._log_fp = None
        # 兜底：如果服务/机器人不是本进程拉起的（例如由已安装版拉起的），
        # 按监听端口找到并结束其进程树，避免迁移数据时仍有进程占用文件。
        # 只结束来自便携运行时的进程，端口被无关程序占用时不误杀。
        settings = self.read_settings()
        ports = [settings["port"], BOT_PORT]
        own_pid = os.getpid()
        for port in dict.fromkeys(ports):
            for pid in listening_pids(port):
                if pid != own_pid and is_runtime_process(pid):
                    kill_pid_tree(pid)
        # 再按映像名清理没有监听端口的残留壳进程（升级安装时会占用 runtime\bin 下的文件）
        for pid in find_pids_by_image_name(BOT_SHELL_IMAGE):
            if pid != own_pid and is_runtime_process(pid):
                kill_pid_tree(pid)
        self._wait_ports_free(ports, timeout=timeout)

    def _wait_ports_free(self, ports: list[int], timeout: float = 15.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not any(listening_pids(port) for port in dict.fromkeys(ports)):
                return True
            time.sleep(0.5)
        return False

    def wait_ready(self, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, timeout: float = 90.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if is_server_healthy(host, port):
                return True
            if self._proc is not None and self._proc.poll() is not None:
                return False
            time.sleep(1.0)
        return False

    def restart(self, *, with_bot: bool = True) -> bool:
        self.stop()
        time.sleep(1.0)
        self.start(with_bot=with_bot)
        return self.wait_ready()

    # ---------- 配置读写 ----------
    def read_settings(self) -> dict:
        conf = load_ov_conf()
        emb = (conf.get("embedding") or {}).get("dense") or {}
        vlm = conf.get("vlm") or {}
        storage = conf.get("storage") or {}
        server = conf.get("server") or {}
        llm_gateway = vlm.get("api_base") or emb.get("api_base") or DEFAULT_GATEWAY
        llm_key_raw = vlm.get("api_key") or emb.get("api_key") or ""
        emb_gateway = emb.get("api_base") or ""
        emb_key_raw = emb.get("api_key") or ""
        return {
            "host": server.get("host", DEFAULT_HOST),
            "port": server.get("port", DEFAULT_PORT),
            "gateway": llm_gateway,
            "chat_model": vlm.get("model", "deepseek-v4.1-flash"),
            "api_key_set": bool(resolve_secret(llm_key_raw)),
            # 向量模型的网关/Key 与大模型相同视为"沿用"，界面留空显示
            "embedding_gateway": emb_gateway if emb_gateway != llm_gateway else "",
            "embedding_api_key_set": bool(emb_key_raw != llm_key_raw and resolve_secret(emb_key_raw)),
            "embedding_model": emb.get("model", "text-embedding-3-large"),
            "embedding_dimension": emb.get("dimension", DEFAULT_EMBEDDING_DIMENSION),
            "workspace": storage.get("workspace", "~/.openviking/data"),
            "configured": bool(llm_gateway and resolve_secret(llm_key_raw)),
        }

    def set_progress(self, text: str) -> None:
        self.progress = text

    def set_reindex_counts(self, done: int, total: int) -> None:
        self.reindex_counts = {"done": done, "total": total}

    def _requested_port(self, payload: dict, current_port: int) -> tuple[Optional[int], str]:
        """解析设置页提交的新端口，返回 (新端口或 None 表示不变, 错误信息)。"""
        raw = payload.get("port")
        if raw in (None, ""):
            return None, ""
        try:
            port = int(raw)
        except (TypeError, ValueError):
            return None, tr("端口必须是数字", "Port must be a number")
        if not MIN_USER_PORT <= port <= 65535:
            return None, tr(f"端口范围应为 {MIN_USER_PORT}-65535", f"Port must be between {MIN_USER_PORT} and 65535")
        if port == int(current_port):
            return None, ""
        if not is_port_bindable(DEFAULT_HOST, port):
            return None, tr(
                f"端口 {port} 已被占用或被系统保留，请换一个",
                f"Port {port} is in use or reserved by the system. Please choose another.",
            )
        return port, ""

    def saved_api_key(self) -> str:
        """已保存的大模型 API Key（支持 ${ENV} 引用），未配置返回空字符串。"""
        conf = load_ov_conf()
        dense = (conf.get("embedding") or {}).get("dense") or {}
        return resolve_secret((conf.get("vlm") or {}).get("api_key") or dense.get("api_key") or "")

    def saved_embedding_api_key(self) -> str:
        """已保存的向量模型 API Key；没有单独配置时就是大模型的 Key。"""
        dense = (load_ov_conf().get("embedding") or {}).get("dense") or {}
        return resolve_secret(dense.get("api_key") or "") or self.saved_api_key()

    def save_settings(self, payload: dict) -> dict:
        conf = load_ov_conf() or default_ov_conf()
        self.last_port_change = None
        settings = self.read_settings()
        old_ws = settings["workspace"]
        new_ws = (payload.get("workspace") or "").strip()
        error = ""
        migration: Optional[dict] = None
        reindex: Optional[dict] = None

        workspace_changed = False
        if new_ws and new_ws != old_ws:
            workspace_error = validate_workspace_target(old_ws, new_ws)
            if workspace_error:
                error = workspace_error
            else:
                workspace_changed = True
        new_port, port_error = self._requested_port(payload, settings["port"])
        error = error or port_error

        requested_model = (payload.get("embedding_model") or "").strip() or settings["embedding_model"]
        requested_dimension = int(payload.get("embedding_dimension") or settings["embedding_dimension"])
        embedding_changed = embedding_signature(requested_model, requested_dimension) != embedding_signature(
            settings["embedding_model"], settings["embedding_dimension"])
        effective_ws = new_ws if workspace_changed else old_ws
        # 换向量模型/维度后旧索引不可用，数据目录里有源数据时才需要重建
        reindex_needed = embedding_changed and workspace_has_data(resolve_workspace_path(old_ws))

        was_running = is_server_healthy(settings["host"], settings["port"])
        model_before = model_signature(conf)
        stopped = False
        if workspace_changed or new_port is not None or embedding_changed:
            # 先停止服务（会顺带结束占用端口的外部服务进程与 VikingBot），再改数据目录/端口/索引
            self.set_progress(tr("正在停止服务…", "Stopping service..."))
            self.stop()
            stopped = True
        if workspace_changed:
            self.set_progress(tr("正在迁移数据目录…", "Migrating data directory..."))
            migration = migrate_workspace(old_ws, new_ws)
            if not migration.get("ok"):
                error = migration.get("message") or tr("数据目录迁移失败", "Data directory migration failed")
                effective_ws = old_ws
            else:
                conf.setdefault("storage", {})["workspace"] = new_ws
        if embedding_changed:
            archived = archive_vector_index(resolve_workspace_path(effective_ws))
            if reindex_needed:
                reindex = {"archived": str(archived) if archived else ""}

        apply_model_settings(conf, payload)
        save_ov_conf(conf)
        if new_port is not None:
            sync_port_in_confs(new_port)

        # 不自动启动/重启服务：需要停服的改动（迁移、端口、向量模型）做完后保持停止，由用户手动点「启动」
        if reindex is not None:
            reindex["message"] = tr(
                "旧向量索引已留档。请点击「启动」，服务运行后再点「重建索引」",
                "Old vector index archived. Click Start, then click Rebuild Index once the service is running.",
            )

        result = self.read_settings()
        result["restarted"] = False
        result["stopped"] = stopped
        # 服务仍在运行时改了模型相关配置：新配置要等手动重启才生效
        result["needs_restart"] = bool(was_running and not stopped and model_signature(conf) != model_before)
        if migration is not None:
            result["migration"] = migration
        if reindex is not None:
            result["reindex"] = reindex
        port_change = self.last_port_change or (
            {"old": int(settings["port"]), "new": new_port} if new_port is not None else None)
        if port_change:
            result["port_change"] = port_change
        if error:
            result["error"] = error
        self.set_progress("")
        return result

    def _reindex_after_restart(self, service_ready: bool) -> dict:
        """服务重启后重建向量索引；服务没起来则说明原因，留待手动「重建索引」。"""
        if not service_ready:
            return {"ok": False, "message": tr(
                "服务未能启动，旧索引已留档；启动成功后请点击「重建索引」",
                "Service failed to start; old index was archived. Start the service and then click Rebuild Index.",
            )}
        settings = self.read_settings()
        self.reindex_cancel.clear()
        try:
            outcome = run_reindex(
                server_url(settings["host"], settings["port"]), http_json, self.set_progress,
                cancel_event=self.reindex_cancel, workspace=self._workspace_path(),
                on_counts=self.set_reindex_counts)
            if outcome.get("already_running"):
                return {"ok": True, "message": outcome["message"]}
            # 手动重建成功同样算完成维度升级，下次启动不必再重建
            if load_upgrade_state() == UPGRADE_REINDEX_PENDING:
                save_upgrade_state(UPGRADE_DONE)
            return {"ok": True, "message": tr("向量索引已重建", "Vector index rebuilt.")}
        except Exception as exc:
            return {"ok": False, "message": tr(
                f"重建索引失败：{type(exc).__name__}: {exc}；可稍后点击「重建索引」重试",
                f"Reindex failed: {type(exc).__name__}: {exc}. You can retry later via Rebuild Index.",
            )}
        finally:
            self.reindex_counts = None

    # ---------- 老安装升级向量维度 ----------
    def _needs_dimension_upgrade(self, probe_dimension: Callable[[], Optional[int]]) -> Optional[bool]:
        """True 需要切换；False 无需切换；None 暂时判断不了（如向量接口不可达），下次启动再试。"""
        if not ov_conf_path().is_file():
            return False  # 全新安装，之后生成的配置本来就是默认维度
        if not load_ov_conf():
            return None  # 配置损坏，等用户修好
        settings = self.read_settings()
        if int(settings["embedding_dimension"]) <= DEFAULT_EMBEDDING_DIMENSION:
            return False
        model = str(settings["embedding_model"])
        if not settings["configured"]:
            return model.startswith(SHORTENABLE_EMBEDDING_PREFIXES)
        actual = probe_dimension()
        if not actual:
            return None
        return is_dimension_usable(model, actual, DEFAULT_EMBEDDING_DIMENSION)

    def _switch_to_default_dimension(self) -> None:
        """停服务 → 旧索引改名留档 → 写入默认维度。可重复执行（中途退出后续做）。"""
        self.set_progress(tr("正在停止服务…", "Stopping service..."))
        self.stop()
        workspace = self._workspace_path()
        has_data = workspace_has_data(workspace)
        archive_vector_index(workspace)
        conf = load_ov_conf()
        conf.setdefault("embedding", {}).setdefault("dense", {})["dimension"] = DEFAULT_EMBEDDING_DIMENSION
        save_ov_conf(conf)
        save_upgrade_state(UPGRADE_REINDEX_PENDING if has_data else UPGRADE_DONE)

    def upgrade_embedding_dimension(self, probe_dimension: Callable[[], Optional[int]]) -> Optional[dict]:
        """老安装一次性改用默认向量维度并重建索引；返回重建结果，没有重建时返回 None。

        probe_dimension 返回当前向量模型实测维度（不可达时返回 None）。中途失败，下次启动续做。
        """
        state = load_upgrade_state()
        if state == UPGRADE_DONE:
            return None
        if state not in (UPGRADE_SWITCHING, UPGRADE_REINDEX_PENDING):
            needed = self._needs_dimension_upgrade(probe_dimension)
            if needed is None:
                return None
            if not needed:
                save_upgrade_state(UPGRADE_DONE)
                return None
            state = UPGRADE_SWITCHING
            save_upgrade_state(state)
        self.upgrading = True
        try:
            if state == UPGRADE_SWITCHING:
                self._switch_to_default_dimension()
            if load_upgrade_state() != UPGRADE_REINDEX_PENDING or not self.read_settings()["configured"]:
                return None
            self.set_progress(tr("正在启动服务…", "Starting service..."))
            self.start(with_bot=True)
            settings = self.read_settings()
            ready = self.wait_ready(settings["host"], settings["port"], timeout=SERVICE_START_TIMEOUT_SECONDS)
            return self._reindex_after_restart(ready)
        finally:
            self.upgrading = False
            self.set_progress("")

    # ---------- 备份、恢复与重建索引 ----------
    def _workspace_path(self) -> Path:
        return resolve_workspace_path(self.read_settings()["workspace"])

    def _embedding_now(self) -> dict:
        settings = self.read_settings()
        return embedding_signature(settings["embedding_model"], settings["embedding_dimension"])

    def has_backup_data(self) -> bool:
        """数据目录存在且非空才有东西可备份（全新安装、服务从未启动过时没有）。"""
        workspace = self._workspace_path()
        return workspace.is_dir() and any(workspace.iterdir())

    def export_backup(self, destination: str) -> dict:
        """停服务 → 打包数据目录 → 按原状态恢复服务。"""
        if not self.has_backup_data():
            return {"ok": False, "message": no_backup_data_message()}
        settings = self.read_settings()
        was_running = is_server_healthy(settings["host"], settings["port"])
        try:
            self.set_progress(tr("正在停止服务…", "Stopping service..."))
            self.stop()
            self.set_progress(tr("正在打包数据…", "Archiving data..."))
            result = export_backup(self._workspace_path(), Path(destination), self._embedding_now())
        finally:
            if was_running and self.read_settings()["configured"]:
                self.set_progress(tr("正在重新启动服务…", "Restarting service..."))
                self.start(with_bot=True)
                current = self.read_settings()
                self.wait_ready(current["host"], current["port"], timeout=SERVICE_START_TIMEOUT_SECONDS)
            self.set_progress("")
        return result

    def import_backup(self, source: str) -> dict:
        """停服务 → 替换数据目录（原目录留档）→ 重启服务 →（模型不同时）重建索引。"""
        archive_path = Path(source)
        try:
            inspect_backup(archive_path)
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}
        settings = self.read_settings()
        was_running = is_server_healthy(settings["host"], settings["port"])
        self.set_progress(tr("正在停止服务…", "Stopping service..."))
        self.stop()
        self.set_progress(tr("正在恢复数据…", "Restoring data..."))
        result = restore_backup(archive_path, self._workspace_path(), self._embedding_now())
        if was_running and self.read_settings()["configured"]:
            self.set_progress(tr("正在重新启动服务…", "Restarting service..."))
            self.start(with_bot=True)
            current = self.read_settings()
            ready = self.wait_ready(current["host"], current["port"], timeout=SERVICE_START_TIMEOUT_SECONDS)
            result["restarted"] = ready
            if result.get("ok") and result.get("needs_reindex"):
                result["reindex"] = self._reindex_after_restart(ready)
        self.set_progress("")
        return result

    def rebuild_index(self) -> dict:
        """在服务运行时重建全部向量索引。"""
        settings = self.read_settings()
        if not is_server_healthy(settings["host"], settings["port"]):
            return {"ok": False, "message": tr("服务未运行，请先启动服务", "Service is not running. Please start it first.")}
        result = self._reindex_after_restart(True)
        self.set_progress("")
        return result

    # ---------- 概览数据 ----------
    def overview(self) -> dict:
        settings = self.read_settings()
        host, port = settings["host"], settings["port"]
        result: dict[str, Any] = {
            "running": is_server_healthy(host, port),
            "bot_running": is_bot_healthy(host, port),
            "host": host,
            "port": port,
            "memory_count": None,  # None 表示没取到（服务未运行或取数失败），界面显示“—”
            "resource_count": 0,
            "agents": [agent for agent in self.detect_agents() if agent["detected"]],
            "recent_memories": [],
        }
        if not result["running"]:
            return result
        try:
            # 0.6.0 起内核删除了记忆统计接口，改数向量库里“记忆”类型的记录（含少量目录摘要，与旧口径接近）
            memory_filter = json.dumps({"op": "must", "field": "context_type", "conds": ["memory"]})
            counted = http_json(
                f"{server_url(host, port)}/api/v1/debug/vector/count?filter={urllib.parse.quote(memory_filter)}",
                timeout=MEMORY_STATS_TIMEOUT_SECONDS,
            )
            result["memory_count"] = int(counted["result"]["count"])
        except Exception:
            pass
        return result

    def detect_agents(self) -> list[dict]:
        """OpenViking 支持的全部智能体，detected 标记本机是否检测到。"""
        return detect_all_agents()

    def stale_agents(self) -> list[dict]:
        """已接入但指向旧服务地址的智能体（端口变化后需重新接入）。"""
        settings = self.read_settings()
        return stale_agent_endpoints(server_url(settings["host"], settings["port"]))
