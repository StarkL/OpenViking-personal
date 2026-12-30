"""从便携运行时（build\\runtime）读取实际版本，生成依赖版本清单文档。

打包时由 build.ps1 调用；也可单独运行（工程根目录下）：
    build\\runtime\\python\\python.exe -s -B scripts\\generate_versions.py
"""
from __future__ import annotations

import base64
import csv
import datetime
import hashlib
import json
import subprocess
import winreg
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNTIME = ROOT / "build" / "runtime"
SITE_PACKAGES = RUNTIME / "python" / "Lib" / "site-packages"
OUTPUT = ROOT / "docs" / "OpenViking-依赖版本清单.md"

# 需要单独列出的关键依赖及其用途
KEY_PACKAGES = {
    "openviking": "核心服务，内含 VikingBot、Studio 网页界面和向量引擎",
    "openviking-sdk": "OpenViking 客户端开发包",
    "fastapi": "服务接口框架",
    "uvicorn": "服务进程",
    "litellm": "大模型与向量模型调用",
    "openai": "OpenAI 兼容接口",
    "httpx": "网络请求",
    "mcp": "MCP（智能体工具协议）",
    "numpy": "向量计算",
    "pywebview": "桌面窗口",
    "pythonnet": "桌面窗口调用系统 WebView2",
    "pystray": "托盘图标",
    "pillow": "图标处理",
    "pywin32": "Windows 系统接口",
}
# 做过 RECORD 校验的发行包：与官方安装内容不一致的文件会列出来
VERIFIED_PACKAGES = ["openviking", "openviking-sdk"]
# prepare_runtime.py 打的补丁，键为 site-packages 内的相对路径
KNOWN_PATCHES = {
    "openviking/models/embedder/__init__.py": "火山引擎 SDK 改为可选导入（该 SDK 已裁剪）",
    "vikingbot/config/schema.py": "会话名去掉 Windows 目录不允许的字符",
}


def normalize_name(name: str) -> str:
    """按 Python 包名规则归一化，让 `_` `.` 与 `-` 视为相同。"""
    return name.lower().replace("_", "-").replace(".", "-")


def read_packages() -> dict[str, tuple[str, str, Path]]:
    """读出全部 Python 包，返回 {归一化名: (原名, 版本, 元数据目录)}。"""
    packages = {}
    for dist_info in SITE_PACKAGES.glob("*.dist-info"):
        metadata = dist_info / "METADATA"
        if not metadata.is_file():
            continue
        headers = {}
        for line in metadata.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line:
                break  # 空行之后是长描述，不再有头字段
            key, _, value = line.partition(": ")
            headers.setdefault(key, value.strip())
        packages[normalize_name(headers["Name"])] = (headers["Name"], headers["Version"], dist_info)
    return packages


def changed_files(dist_info: Path) -> list[str]:
    """对照 RECORD 里的校验码，返回被改过或缺失的源文件。"""
    changed = []
    with open(dist_info / "RECORD", encoding="utf-8", newline="") as file:
        for row in csv.reader(file):
            path, checksum = row[0], row[1]
            # 只校验包自身的文件；元数据、启动脚本和缓存没有比对意义
            if not checksum or path.startswith("..") or ".dist-info/" in path or path.endswith(".pyc"):
                continue
            target = SITE_PACKAGES / path
            if not target.is_file():
                changed.append(path)
                continue
            algorithm, expected = checksum.split("=", 1)
            digest = hashlib.new(algorithm, target.read_bytes()).digest()
            if base64.urlsafe_b64encode(digest).rstrip(b"=").decode() != expected:
                changed.append(path)
    return sorted(changed)


def command_version(executable: Path) -> str:
    """运行 `<程序> --version` 取版本号。"""
    result = subprocess.run([str(executable), "--version"], capture_output=True, text=True, check=True)
    return result.stdout.strip().removeprefix("Python ").removeprefix("v")


def inno_setup_version() -> str:
    """从卸载注册表读本机 Inno Setup 版本（ISCC.exe 自身不带版本号）。"""
    key_path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Inno Setup 6_is1"
    locations = [
        (winreg.HKEY_CURRENT_USER, 0),
        (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY),
        (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY),
    ]
    for hive, view in locations:
        try:
            with winreg.OpenKey(hive, key_path, 0, winreg.KEY_READ | view) as key:
                return winreg.QueryValueEx(key, "DisplayVersion")[0]
        except OSError:
            continue
    return "未检测到"


def read_plugins() -> list[tuple[str, str, str]]:
    """读离线插件包里各插件的版本，返回 [(目录, 版本, 依赖说明)]。"""
    plugins = []
    with zipfile.ZipFile(RUNTIME / "marketplace.zip") as archive:
        for folder, manifest in (
            ("agent-hook-plugin", "plugin.json"),
            ("opencode-plugin", "package.json"),
            ("pi-coding-agent-extension", "package.json"),
        ):
            data = json.loads(archive.read(f"{folder}/{manifest}").decode("utf-8-sig"))
            requirements = [f"`{name}` {version}" for name, version in data.get("dependencies", {}).items()]
            requirements += [f"{name} {version}" for name, version in data.get("engines", {}).items()]
            plugins.append((folder, data["version"], "、".join(requirements) or "无"))
    return plugins


def plugin_source() -> str:
    """安装器与插件包的源码版本和提交号，由 build_plugins.py 记录。"""
    record = RUNTIME / "plugins-source.json"
    if not record.is_file():
        return "未记录（请用 `scripts/build_plugins.py` 重建插件）"
    data = json.loads(record.read_text(encoding="utf-8"))
    return f"`{data['ref']}`（提交 `{data['commit']}`，{data['built']} 生成）"


def table(header: list[str], rows: list[list[str]]) -> list[str]:
    """拼一张 Markdown 表格。"""
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    return lines + ["| " + " | ".join(row) + " |" for row in rows]


def render() -> str:
    """生成文档全文。"""
    packages = read_packages()
    app_version = (ROOT / "app" / "VERSION").read_text(encoding="utf-8").strip()
    installer_version = json.loads(
        (RUNTIME / "installer" / ".openviking-installer").read_text(encoding="utf-8-sig")
    )["version"]
    archive_hash = hashlib.sha256((RUNTIME / "marketplace.zip").read_bytes()).hexdigest()[:12]

    def version_of(name: str) -> str:
        return packages[name][1] if name in packages else "未安装"

    lines = [
        "# OpenViking 个人版依赖版本清单",
        "",
        "> **本文件由 `scripts/generate_versions.py` 生成，不要手改。** 打包时自动刷新。",
        f"> 生成日期：{datetime.date.today()}　安装包版本：{app_version}（取自 `app/VERSION`）",
        "",
        "## 1. 核心版本",
        "",
    ]
    lines += table(["组件", "版本", "位置"], [
        ["**OpenViking**", f"**{version_of('openviking')}**", "`build/runtime/python/Lib/site-packages`"],
        ["Python（便携版）", command_version(RUNTIME / "python" / "python.exe"), "`build/runtime/python`"],
        ["Node.js（便携版）", command_version(RUNTIME / "node" / "node.exe"), "`build/runtime/node`"],
        ["官方安装器引擎", installer_version, "`build/runtime/installer`"],
        ["离线插件包 `marketplace.zip`", f"SHA-256 前 12 位 `{archive_hash}`", "`build/runtime`"],
        ["安装器与插件的源码来源", plugin_source(), "OpenViking 源码仓库"],
    ])

    lines += ["", "## 2. 关键 Python 依赖", ""]
    lines += table(["包", "版本", "用途"], [
        [f"`{name}`", version_of(name), purpose] for name, purpose in KEY_PACKAGES.items()
    ])

    lines += ["", "## 3. 智能体接入插件（`marketplace.zip` 内）", ""]
    lines += table(["插件", "版本", "依赖要求"], [
        [f"`{folder}`", version, requirements] for folder, version, requirements in read_plugins()
    ])

    lines += ["", "## 4. 对官方安装内容的改动", "", "只看版本号不够：下列文件与官方发布的内容不一致。", ""]
    changes = []
    for name in VERIFIED_PACKAGES:
        for path in changed_files(packages[name][2]):
            changes.append([f"`{path}`", KNOWN_PATCHES.get(path, "**未登记的改动，请人工确认**")])
    lines += table(["文件", "说明"], changes) if changes else ["没有发现改动。"]
    lines += [
        "",
        f"校验范围：{'、'.join(f'`{name}`' for name in VERIFIED_PACKAGES)}（按各包 `RECORD` 里的校验码）。"
        "其他依赖未校验。另外，`volcengine-python-sdk` 已整体裁剪。",
        "",
        "## 5. 安装包之外的依赖",
        "",
    ]
    lines += table(["依赖", "版本", "说明"], [
        ["Inno Setup 6", inno_setup_version(), "打包机安装，工程未锁定版本"],
        [".NET Framework 4 `csc.exe`", "v4.0.30319", "打包机系统自带，编译启动器"],
        ["WebView2", "随用户系统", "不随包分发，桌面窗口依赖它"],
    ])

    lines += [
        "",
        "## 6. 怎么查版本",
        "",
        "在工程根目录运行（PowerShell）：",
        "",
        "```powershell",
        "build\\runtime\\python\\python.exe -s -m pip list          # 全部 Python 包",
        "build\\runtime\\python\\python.exe -s -m pip show openviking # 单个包及其依赖",
        "build\\runtime\\node\\node.exe --version                     # Node.js",
        "curl.exe -s http://127.0.0.1:1933/health                  # 正在运行的服务版本",
        "```",
        "",
        "已安装的电脑看 `%LOCALAPPDATA%\\Programs\\OpenVikingPersonal\\runtime`，结构相同。",
        "",
        "## 7. 目前记录不到的内容",
        "",
        "- 工程没有 `requirements.txt` 或锁文件，`build/runtime` 靠手工准备，换机器无法一键重建。",
        "- Python、Node.js 便携版的下载来源没有记录。",
        "",
        f"## 附录：全部 Python 包（{len(packages)} 个）",
        "",
    ]
    lines += table(["包", "版本"], [[packages[key][0], packages[key][1]] for key in sorted(packages)])
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    OUTPUT.write_text(render(), encoding="utf-8", newline="\n")
    print(f"      已更新 {OUTPUT.relative_to(ROOT)}")
