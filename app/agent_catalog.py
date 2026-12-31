"""OpenViking 支持的全部客户端智能体：本机检测，以及已接入智能体的服务地址一致性检查。

检测规则镜像官方安装器 catalog.mjs 的 detect 段（runtime/installer/memory-plugin-shared/installer/catalog.mjs），
并保留个人版此前已有的目录判定（如 ~/.claude、~/.codex），避免已检测到的客户端变成未检测到。
"""

from __future__ import annotations

import glob
import json
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

try:
    from .i18n import is_en, tr
except ImportError:  # 直接以脚本运行
    from i18n import is_en, tr

MODE_FULL = "完整集成"  # Hook / 插件 + MCP，自动召回与记录
MODE_MCP_ONLY = "仅 MCP"  # 只注册 MCP，由模型主动调用
MODE_FULL_EN = "Full Integration"
MODE_MCP_ONLY_EN = "MCP Only"

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def user_home() -> Path:
    return Path(os.environ.get("USERPROFILE") or Path.home())


def _expand(template: str) -> str:
    """展开路径模板：{home} 用户目录、{local} LocalAppData、{appdata} Roaming。"""
    local = os.environ.get("LOCALAPPDATA") or str(user_home() / "AppData" / "Local")
    appdata = os.environ.get("APPDATA") or str(user_home() / "AppData" / "Roaming")
    return template.replace("{home}", str(user_home())).replace("{local}", local).replace("{appdata}", appdata)


def _which_all(command: str) -> list[Path]:
    """在 PATH 中找出某命令的全部可执行文件（含 .cmd/.exe 等扩展名）。"""
    exts = [""] + [e.lower() for e in (os.environ.get("PATHEXT") or ".EXE;.CMD;.BAT").split(";") if e]
    hits: list[Path] = []
    for directory in (os.environ.get("PATH") or "").split(os.pathsep):
        if not directory:
            continue
        for ext in exts:
            candidate = Path(directory) / (command + ext)
            if candidate.is_file() and candidate not in hits:
                hits.append(candidate)
    return hits


@dataclass(frozen=True)
class AgentSpec:
    name: str
    harness: str  # 官方安装器的 --harness id；workbuddy 由个人版自行写 MCP 配置
    mode: str
    commands: tuple[str, ...] = ()  # PATH 上出现即视为已安装
    paths: tuple[str, ...] = ()  # 路径模板，存在即视为已安装（文件、目录或带 * 的通配）
    mcp_configs: tuple[str, ...] = field(default=())  # 可能写有 openviking MCP 地址的 JSON 配置
    name_en: str = ""

    def display_name(self, lang: Optional[str] = None) -> str:
        return self.name_en if (self.name_en and is_en(lang)) else self.name


AGENT_SPECS: tuple[AgentSpec, ...] = (
    AgentSpec("Claude Code", "claude", MODE_FULL, ("claude",),
              ("{home}/.claude", "{home}/.local/bin/claude.exe")),
    AgentSpec("Codex", "codex", MODE_FULL, ("codex",),
              ("{home}/.codex", "{local}/OpenAI/Codex/bin/*/codex.exe")),
    AgentSpec("GitHub Copilot", "copilot", MODE_FULL, (),
              ("{home}/.copilot",), mcp_configs=("{home}/.copilot/mcp-config.json",)),
    AgentSpec("DeepSeek Harness（桌面版）", "dsh-desktop", MODE_FULL, (),
              ("{home}/.dsh/profiles/desktop",
               "{local}/Programs/DeepSeek Harness/resources/runtime/cli/bin/dsh.cmd"),
              name_en="DeepSeek Harness (Desktop)"),
    # npm 安装的 dsh 与桌面版「管理 dsh 命令」安装的 dsh 都算命令行版，插件装进 web profile
    AgentSpec("DeepSeek Harness（命令行）", "dsh", MODE_FULL, ("dsh",), (),
              name_en="DeepSeek Harness (CLI)"),
    AgentSpec("Cursor", "cursor", MODE_FULL, ("cursor", "cursor-agent"),
              ("{local}/Programs/cursor", "{home}/.cursor"), mcp_configs=("{home}/.cursor/mcp.json",)),
    AgentSpec("TRAE", "trae", MODE_FULL, (),
              ("{local}/Programs/Trae", "{local}/Programs/TRAE", "{appdata}/Trae", "{home}/.trae"),
              mcp_configs=("{appdata}/Trae/User/mcp.json", "{home}/.trae/mcp.json")),
    AgentSpec("TRAE CN", "trae-cn", MODE_FULL, (),
              ("{local}/Programs/Trae CN", "{appdata}/Trae CN", "{home}/.trae-cn"),
              mcp_configs=("{appdata}/Trae CN/User/mcp.json", "{home}/.trae-cn/mcp.json")),
    AgentSpec("ZCode", "zcode", MODE_FULL, ("zcode",),
              ("{home}/.zcode",), mcp_configs=("{home}/.zcode/mcp.json",)),
    AgentSpec("MiniMax Code", "mcode", MODE_FULL, ("mcode",),
              ("{home}/.minimax",), mcp_configs=("{home}/.minimax/mcp.json",)),
    AgentSpec("Kimi Code", "kimicode", MODE_FULL, ("kimi",), ("{home}/.kimi-code",)),
    AgentSpec("CodeBuddy Code", "codebuddy", MODE_FULL, ("codebuddy",), ("{home}/.codebuddy",)),
    AgentSpec("Qoder CLI", "qoder", MODE_FULL, ("qodercli", "qoderclicn"),
              ("{home}/.qoder/bin/qodercli/qodercli.exe",)),
    # Antigravity：官方安装器认 agy 命令与 ~/.gemini/config；桌面版只建 ~/.gemini/antigravity，一并识别
    AgentSpec("Antigravity（含 agy）", "antigravity", MODE_FULL, ("agy",),
              ("{home}/.gemini/config", "{home}/.gemini/antigravity", "{local}/agy/bin/agy.exe"),
              mcp_configs=("{home}/.gemini/config/mcp_config.json",),
              name_en="Antigravity (incl. agy)"),
    AgentSpec("OpenCode", "opencode", MODE_FULL, ("opencode",), ()),
    AgentSpec("pi", "pi", MODE_FULL, ("pi",), ()),
    AgentSpec("WorkBuddy", "workbuddy", MODE_MCP_ONLY, (),
              ("{local}/Programs/WorkBuddy", "{home}/.workbuddy"),
              mcp_configs=("{home}/.workbuddy/mcp.json",)),
)


HOME_ENV_VARS = {"copilot": "COPILOT_HOME", "mcode": "MINIMAX_DATA_DIR"}  # harness id → 改配置目录的环境变量


def _path_exists(template: str) -> bool:
    expanded = _expand(template)
    if "*" in expanded:
        return bool(glob.glob(expanded))
    return os.path.exists(expanded)


def detect_agent(spec: AgentSpec) -> Optional[str]:
    """返回检测依据（命令或路径）；未检测到返回 None。"""
    for command in spec.commands:
        hits = _which_all(command)
        if hits:
            return str(hits[0])
    # 客户端允许用环境变量改配置目录时，以该目录为准
    custom_home = os.environ.get(HOME_ENV_VARS.get(spec.harness, ""))
    if custom_home and Path(custom_home).exists():
        return custom_home
    for template in spec.paths:
        if _path_exists(template):
            return _expand(template)
    return None


CONNECTION_NONE = "none"  # 未接入
CONNECTION_FULL = "full"  # 已接入（完整集成）：官方安装器的 Hook/插件目录存在，或客户端自身已启用插件
CONNECTION_MCP = "mcp"  # 已接入（仅 MCP）：只在客户端的 MCP 配置里登记了 openviking
# 官方安装器 agent-integrations 下的目录名与 harness id 不同的客户端
INTEGRATION_DIR_ALIASES = {"claude": ("claude-code",), "dsh-desktop": ("dsh",)}


def _has_openviking_mcp(config: Any) -> bool:
    """MCP 配置里是否登记了名称含 openviking 的服务（http 或 stdio 代理都算）。"""
    if not isinstance(config, dict):
        return False
    for key in ("mcpServers", "servers"):
        servers = config.get(key)
        if isinstance(servers, dict) and any("openviking" in str(name).lower() for name in servers):
            return True
    return False


# 下列客户端用自身的插件机制安装，官方安装器不为它们建 agent-integrations 目录（catalog.mjs 的 integrationDir: null）
PLUGIN_ID_PREFIX = "openviking-memory@"  # Claude Code / Codex 的插件 id：openviking-memory@<市场名>
DSH_PACKAGE = "@openviking/dsh-memory-plugin"  # DeepSeek Harness 的插件包名


def _config_dir(env_name: str, default: str) -> Path:
    """客户端配置目录：环境变量优先，否则用户目录下的默认位置。"""
    return Path(os.environ.get(env_name) or user_home() / default)


def _claude_plugin_enabled() -> bool:
    """Claude Code：插件清单里有 openviking，且没有在 settings.json 里停用。"""
    config_dir = _config_dir("CLAUDE_CONFIG_DIR", ".claude")
    installed = _read_json(config_dir / "plugins" / "installed_plugins.json")
    settings = _read_json(config_dir / "settings.json")
    plugins = installed.get("plugins", {}) if isinstance(installed, dict) else {}
    switches = settings.get("enabledPlugins", {}) if isinstance(settings, dict) else {}
    return any(name.startswith(PLUGIN_ID_PREFIX) and switches.get(name) is not False for name in plugins)


def _codex_plugin_enabled() -> bool:
    """Codex：config.toml 的 [plugins."openviking-memory@…"] 存在且未停用。"""
    path = Path(os.environ.get("CODEX_CONFIG_FILE") or _config_dir("CODEX_HOME", ".codex") / "config.toml")
    try:
        config = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    return any(
        name.startswith(PLUGIN_ID_PREFIX) and entry.get("enabled") is not False
        for name, entry in config.get("plugins", {}).items()
    )


def _dsh_plugin_enabled(profile: str) -> bool:
    """DeepSeek Harness：指定 profile（运行配置）的清单里启用了插件包。"""
    manifest = _read_json(_config_dir("DSH_HOME", ".dsh") / "profiles" / profile / "package.json")
    try:
        return DSH_PACKAGE in manifest["dsh"]["profile"]["bundles"]
    except (KeyError, TypeError):
        return False


def _opencode_plugin_installed() -> bool:
    plugins = user_home() / ".config" / "opencode" / "plugins"
    return (plugins / "openviking").is_dir() or (plugins / "openviking.js").is_file()


def _pi_extension_installed() -> bool:
    return (user_home() / ".pi" / "agent" / "extensions" / "openviking").is_dir()


NATIVE_PLUGIN_CHECKS: dict[str, Callable[[], bool]] = {
    "claude": _claude_plugin_enabled,
    "codex": _codex_plugin_enabled,
    "dsh": lambda: _dsh_plugin_enabled("web"),
    "dsh-desktop": lambda: _dsh_plugin_enabled("desktop"),
    "opencode": _opencode_plugin_installed,
    "pi": _pi_extension_installed,
}


def agent_connection(spec: AgentSpec) -> str:
    """判断某客户端当前的接入状态：完整集成 > 仅 MCP > 未接入。"""
    integrations = user_home() / ".openviking" / "agent-integrations"
    for dirname in (spec.harness, *INTEGRATION_DIR_ALIASES.get(spec.harness, ())):
        if (integrations / dirname).is_dir():
            return CONNECTION_FULL
    native_check = NATIVE_PLUGIN_CHECKS.get(spec.harness)
    if native_check and native_check():
        return CONNECTION_FULL
    for template in spec.mcp_configs:
        path = Path(_expand(template))
        if path.is_file() and _has_openviking_mcp(_read_json(path)):
            return CONNECTION_MCP
    return CONNECTION_NONE


DESKTOP_DSH_LAUNCHER_SUFFIX = "\\resources\\runtime\\cli\\bin\\dsh.cmd"  # DSH 桌面版自带命令的固定位置


def desktop_dsh_launcher() -> Optional[Path]:
    """PATH 上首个 dsh 来自 DSH 桌面版时返回它，否则返回 None。"""
    hits = _which_all("dsh")
    if hits and str(hits[0]).lower().endswith(DESKTOP_DSH_LAUNCHER_SUFFIX):
        return hits[0]
    return None


def detect_all_agents(lang: Optional[str] = None) -> list[dict]:
    """列出 OpenViking 支持的全部智能体，并标记本机是否检测到、是否已接入。"""
    english = is_en(lang)
    result = []
    for spec in AGENT_SPECS:
        via = detect_agent(spec)
        mode_text = (MODE_FULL_EN if spec.mode == MODE_FULL else MODE_MCP_ONLY_EN) if english else spec.mode
        result.append({
            "name": spec.display_name(lang),
            "harness": spec.harness,
            "mode": mode_text,
            "detected": via is not None,
            "via": via or "",
            "connection": agent_connection(spec),
        })
    return result


# ---------- 已接入智能体的服务地址检查 ----------

def _endpoint_key(url: str) -> tuple[str, int]:
    """把地址规整为 (主机, 端口)，localhost 与 127.0.0.1 视为同一主机。"""
    parts = urlsplit(url if "://" in url else f"http://{url}")
    host = (parts.hostname or "").lower()
    if host in LOOPBACK_HOSTS:
        host = "127.0.0.1"
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return host, port


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return None


def _mcp_server_urls(config: Any) -> list[str]:
    """取出 JSON 配置里名称含 openviking 的 MCP 服务的 url（stdio 代理没有 url，会被忽略）。"""
    urls: list[str] = []
    if not isinstance(config, dict):
        return urls
    for key in ("mcpServers", "servers"):
        servers = config.get(key)
        if not isinstance(servers, dict):
            continue
        for name, entry in servers.items():
            if "openviking" not in str(name).lower() or not isinstance(entry, dict):
                continue
            url = entry.get("url") or entry.get("serverUrl")
            if isinstance(url, str) and url:
                urls.append(url)
    return urls


def _persistent_user_env(name: str) -> str:
    """读取用户级环境变量（注册表 HKCU\\Environment），当前进程之外新开的程序会继承它。"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            value, _ = winreg.QueryValueEx(key, name)
            return str(value)
    except Exception:
        return ""


def _official_integration_installed() -> bool:
    """官方安装器接入过的标记：agent-integrations 下有宿主目录，或某个客户端已启用原生插件。"""
    integrations = user_home() / ".openviking" / "agent-integrations"
    if integrations.is_dir() and any(p.is_dir() and p.name != "memory-plugin-shared" for p in integrations.iterdir()):
        return True
    return any(check() for check in NATIVE_PLUGIN_CHECKS.values())


def check_agent_endpoints(server_url: str, lang: Optional[str] = None) -> list[dict]:
    """检查已接入 OpenViking 的智能体指向的服务地址是否与当前服务一致。

    返回 [{"name", "status": "ok" | "stale", "found", "source"}]，只包含确实读到地址的项。
    官方集成（Claude Code / Codex / Copilot 等）运行时读 ~/.openviking/ovcli.conf，
    MCP 直连型（WorkBuddy、Cursor 等）把地址写死在各自的 MCP 配置里。
    """
    expected = _endpoint_key(server_url)
    results: list[dict] = []

    def add(name: str, found: str, source: str) -> None:
        results.append({
            "name": name,
            "status": "ok" if _endpoint_key(found) == expected else "stale",
            "found": found,
            "source": source,
        })

    if _official_integration_installed():
        ovcli_path = user_home() / ".openviking" / "ovcli.conf"
        ovcli = _read_json(ovcli_path)
        # 没写 url 时官方集成会退回默认的 1933 端口
        found = (ovcli or {}).get("url") if isinstance(ovcli, dict) else None
        add(
            tr("官方集成（Claude Code / Codex / Copilot 等）",
               "Official integration (Claude Code / Codex / Copilot, etc.)", lang),
            found or "http://127.0.0.1:1933",
            str(ovcli_path),
        )
        for scope_zh, scope_en, value in (
            ("进程", "process", os.environ.get("OPENVIKING_URL", "")),
            ("用户", "user", _persistent_user_env("OPENVIKING_URL")),
        ):
            if value:
                add(
                    tr(f"环境变量 OPENVIKING_URL（{scope_zh}级，优先于 ovcli.conf）",
                       f"OPENVIKING_URL env var ({scope_en} scope, overrides ovcli.conf)", lang),
                    value,
                    "OPENVIKING_URL",
                )

    for spec in AGENT_SPECS:
        for template in spec.mcp_configs:
            path = Path(_expand(template))
            if not path.is_file():
                continue
            for url in _mcp_server_urls(_read_json(path)):
                add(spec.display_name(lang), url, str(path))
    return results


def stale_agent_endpoints(server_url: str, lang: Optional[str] = None) -> list[dict]:
    return [item for item in check_agent_endpoints(server_url, lang=lang) if item["status"] == "stale"]
