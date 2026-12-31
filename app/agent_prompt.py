"""生成「发给智能体、让它自行接入 OpenViking」的提示词（支持中英双语）。

一键接入只覆盖配置位置固定的客户端；VS Code 内置 Copilot 等配置位置不固定的客户端，
就把这份提示词复制给目标智能体，由它在自己的环境里完成接入。提示词里只含服务地址，不含任何密钥。"""
from __future__ import annotations

from typing import Optional

try:
    from .i18n import is_en
except ImportError:  # 直接以脚本运行
    from i18n import is_en

# 仅 MCP 接入没有 Hook，不会自动召回和保存记忆，需要靠自定义指令提醒模型主动调用
USAGE_RULE_TEXT = (
    "涉及历史决策、我的偏好或项目背景时，先调用 OpenViking 的 search（检索）工具查一下；"
    "当我明确说“记住”某件事时，调用 OpenViking 的记忆写入工具保存。"
)
USAGE_RULE_TEXT_EN = (
    "Whenever past decisions, my preferences, or project context are relevant, call OpenViking's "
    "search tool first; when I explicitly ask you to 'remember' something, save it using OpenViking's memory tool."
)

HARNESS_COPILOT = "copilot"
HARNESS_WORKBUDDY = "workbuddy"


def _json_snippet(mcp_url: str, root_key: str = "mcpServers") -> str:
    return (
        "{\n"
        f'  "{root_key}": {{\n'
        '    "openviking": {\n'
        '      "type": "http",\n'
        f'      "url": "{mcp_url}"\n'
        "    }\n"
        "  }\n"
        "}"
    )


def _target_section(harness: str, mcp_url: str, english: bool) -> str:
    """各客户端专属的配置位置说明；未知客户端让智能体自己查找。"""
    if english:
        if harness == HARNESS_COPILOT:
            return (
                "[Target: GitHub Copilot (VS Code Chat / Copilot CLI)]\n"
                "- VS Code: The user-level MCP config file is %APPDATA%\\Code\\User\\mcp.json "
                "(or %APPDATA%\\Code - Insiders\\User\\mcp.json for Insiders). Note that its root key is "
                "servers, not mcpServers:\n"
                f"{_json_snippet(mcp_url, 'servers')}\n"
                "- If the file already exists, add/update only openviking under servers and keep everything else. "
                "Create the file if it does not exist.\n"
                "- If you are Copilot CLI, configure ~/.copilot/mcp-config.json using the root key mcpServers:\n"
                f"{_json_snippet(mcp_url)}\n"
                "- After editing, ask me to run 'MCP: List Servers' in VS Code to confirm openviking is running "
                "and visible in Chat Agent mode's Tools list."
            )
        if harness == HARNESS_WORKBUDDY:
            return (
                "[Target: WorkBuddy]\n"
                "- The config file is ~/.workbuddy/mcp.json (root key mcpServers) with the entry below. "
                "After writing it, also trust the server in ~/.workbuddy/mcp-approvals.json or ask me to enable "
                "it manually in WorkBuddy's MCP settings:\n"
                f"{_json_snippet(mcp_url)}"
            )
        return (
            "[Target: This Agent]\n"
            "- First check your own official documentation or settings UI for the exact MCP config file path — do not guess.\n"
            "- The JSON structure varies by client (root key may be mcpServers or servers), typically:\n"
            f"{_json_snippet(mcp_url)}"
        )

    if harness == HARNESS_COPILOT:
        return (
            "【目标：GitHub Copilot（VS Code 内置会话 / Copilot CLI）】\n"
            "- VS Code：用户级 MCP 配置文件是 %APPDATA%\\Code\\User\\mcp.json（Insiders 版为 "
            "%APPDATA%\\Code - Insiders\\User\\mcp.json）。注意这个文件的根键是 servers，不是 mcpServers：\n"
            f"{_json_snippet(mcp_url, 'servers')}\n"
            "- 文件已存在时，只在 servers 下新增/更新 openviking，保留其余内容；文件不存在时再新建。\n"
            "- 如果你是 Copilot CLI，配置在 ~/.copilot/mcp-config.json，根键是 mcpServers：\n"
            f"{_json_snippet(mcp_url)}\n"
            "- 改完后让我在 VS Code 里执行「MCP: List Servers」确认 openviking 已启动，"
            "并在 Chat 的 Agent 模式「工具」列表里能看到 OpenViking 的工具。"
        )
    if harness == HARNESS_WORKBUDDY:
        return (
            "【目标：WorkBuddy】\n"
            "- 配置文件是 ~/.workbuddy/mcp.json（根键 mcpServers），条目如下；"
            "写入后还需要在 ~/.workbuddy/mcp-approvals.json 里信任该服务，或让我在 WorkBuddy 的 MCP 设置里手动启用：\n"
            f"{_json_snippet(mcp_url)}"
        )
    return (
        "【目标：当前这个智能体】\n"
        "- 请先查清你自己的 MCP 配置文件位置（官方文档或你的设置界面），不要猜测路径。\n"
        "- 条目格式因客户端而异（根键可能是 mcpServers 或 servers），通常是：\n"
        f"{_json_snippet(mcp_url)}"
    )


def build_agent_prompt(harness: str, agent_name: str, url: str, lang: Optional[str] = None) -> str:
    """生成接入提示词；url 是 OpenViking 服务根地址（如 http://127.0.0.1:19330）。"""
    mcp_url = f"{url}/mcp"
    english = is_en(lang)
    if english:
        return "\n".join([
            f"Please connect my locally running OpenViking (personal memory store) to yourself ({agent_name}) "
            "so you can search and save my memories during conversations.",
            "",
            "[Server Info]",
            f"- Server URL: {url}",
            f"- MCP Endpoint (HTTP): {mcp_url}",
            f"- Health Check: {url}/health",
            "- The server runs locally in development mode and does not require a token or credential.",
            "",
            _target_section(harness, mcp_url, True),
            "",
            "[Steps]",
            "1. Check the health endpoint first to verify the server is reachable. If unreachable, tell me "
            "'Please click Start in OpenViking Personal first' instead of starting the server yourself.",
            "2. Before modifying any config file, back up the original file in the same directory (.bak with timestamp).",
            "3. Add or update only the entry named openviking. Do not delete or overwrite other MCP servers or fields, "
            "and keep the JSON valid.",
            "4. Tell me which file you modified and whether I need to restart the client or open a new session.",
            "5. After I open a new session, I will verify using OpenViking's search or health tool; verification counts "
            "only when the tools work in a new session, not merely when the file is written.",
            "",
            "[Notes]",
            "- If you lack file/terminal access or cannot find the config location, give me clear manual instructions "
            "instead of guessing.",
            "- Do not read, print, or upload my other secrets or unrelated settings.",
            "- MCP-only integration provides tools without automatic recall/save hooks; please also add this rule to "
            f"your custom instructions: {USAGE_RULE_TEXT_EN}",
        ])

    return "\n".join([
        f"请帮我把本机已运行的 OpenViking（个人记忆库）接入到你自己（{agent_name}）里，让你在对话中能检索和保存我的记忆。",
        "",
        "【服务信息】",
        f"- 服务地址：{url}",
        f"- MCP 地址（HTTP）：{mcp_url}",
        f"- 健康检查：{url}/health",
        "- 服务运行在我本机，已是开发模式，不需要 API Key。",
        "",
        _target_section(harness, mcp_url, False),
        "",
        "【请按以下步骤做】",
        "1. 先访问健康检查地址确认服务可达。不可达就告诉我“请先在 OpenViking 桌面端点击启动服务”，不要自己启动服务。",
        "2. 修改配置前，先把原配置文件备份到同目录（文件名加 .bak 和时间戳）。",
        "3. 只新增或更新名为 openviking 的条目，不删除、不覆盖其他 MCP 服务和其他字段，并确保 JSON 仍然合法。",
        "4. 完成后告诉我：改了哪个文件、是否需要重启客户端或新开会话。",
        "5. 我新开会话后，会用 OpenViking 的 search 或 health 工具验证；以“新会话里工具可用”为准，不以“文件已写入”为准。",
        "",
        "【注意】",
        "- 如果你没有文件读写或终端能力，或找不到配置位置，请直接告诉我手动操作的步骤，不要编造结果。",
        "- 不要读取、打印或上传我的其他密钥和无关配置。",
        f"- 这种接入只提供 MCP 工具，没有自动召回和保存；请再在你的自定义指令/规则里加一句：{USAGE_RULE_TEXT}",
    ])
