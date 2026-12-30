"""在干净的 Windows 环境（如 GitHub Actions）自动组装 build\\runtime 便携运行时。

完成以下步骤：
1. 复制独立的便携 Python 到 build\\runtime\\python
2. 安装 openviking[bot] 与桌面壳依赖，并裁剪体积庞大的无用依赖（如 volcengine-python-sdk）
3. 下载官方便携版 Node.js 24，仅保留 node.exe 到 build\\runtime\\node
4. 在 build\\runtime\\bin 生成相对路径启动壳（.cmd + C# 编译的 .exe）
5. 调用 scripts\\build_plugins.py 从上游 OpenViking 仓库生成 installer 与 marketplace.zip

用法：
    python scripts\\assemble_runtime.py --python-dir <独立 Python 目录> --upstream-repo <OpenViking 源码目录> --openviking-version 0.6.0
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RUNTIME = ROOT / "build" / "runtime"

# 桌面壳与脚本所需依赖（不含 openviking 本体）
DESKTOP_PACKAGES = [
    "pywebview",
    "pystray",
    "pillow",
    "pywin32",
    "pythonnet",
    "markdown-it-py",
    "certifi",
    "lark-oapi",
]

# 个人版走 OpenAI 兼容网关，裁掉体积巨大的火山引擎 / k8s / twisted 依赖
TRIMMED_PREFIXES = (
    "volcengine-python-sdk",
    "volcengine-ark-runtime",
    "volcenginesdk-",
    "volcenginesdkcore",
    "kubernetes",
    "twisted",
)

# 便携 Python 中桌面壳与服务均不使用的标准库/开发目录
PRUNE_PYTHON_SUBDIRS = (
    "include",
    "libs",
    "tcl",
    "Lib/test",
    "Lib/idlelib",
    "Lib/tkinter",
    "Lib/turtledemo",
    "Lib/ensurepip",
    "Lib/pydoc_data",
)

NODE_INDEX_URL = "https://nodejs.org/dist/index.json"

# 极简 C# 控制台转发器：定位同目录 ..\python\python.exe，不写死绝对路径
SHIM_CS = r"""using System;
using System.Diagnostics;
using System.IO;
using System.Text;

class Shim {
    static string Quote(string arg) {
        if (string.IsNullOrEmpty(arg)) return "\"\"";
        if (arg.IndexOfAny(new char[] { ' ', '\t', '\n', '\v', '"' }) < 0) return arg;
        var sb = new StringBuilder();
        sb.Append('"');
        int bs = 0;
        foreach (char c in arg) {
            if (c == '\\') { bs++; }
            else if (c == '"') { sb.Append('\\', bs * 2 + 1); sb.Append('"'); bs = 0; }
            else { if (bs > 0) { sb.Append('\\', bs); bs = 0; } sb.Append(c); }
        }
        if (bs > 0) sb.Append('\\', bs * 2);
        sb.Append('"');
        return sb.ToString();
    }

    static int Main(string[] args) {
        string binDir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
        string python = Path.GetFullPath(Path.Combine(binDir, "..\\python\\python.exe"));
        var sb = new StringBuilder("-s -m __MODULE__");
        foreach (string a in args) {
            sb.Append(' ').Append(Quote(a));
        }
        var psi = new ProcessStartInfo(python, sb.ToString()) {
            UseShellExecute = false
        };
        using (var proc = Process.Start(psi)) {
            proc.WaitForExit();
            return proc.ExitCode;
        }
    }
}
"""


def run(cmd: list[str], env: dict[str, str] | None = None) -> None:
    print(f"  > {' '.join(cmd)}", flush=True)
    subprocess.run(cmd, check=True, env=env)


def find_csc() -> Path:
    for candidate in (
        Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"),
        Path(r"C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe"),
    ):
        if candidate.is_file():
            return candidate
    raise SystemExit("未找到 .NET Framework 4 csc.exe")


def latest_node24_zip_url() -> tuple[str, str]:
    with urllib.request.urlopen(NODE_INDEX_URL, timeout=30) as resp:
        releases = json.load(resp)
    for item in releases:
        ver = item.get("version", "")
        files = item.get("files", [])
        if ver.startswith("v24.") and "win-x64-zip" in files:
            return ver, f"https://nodejs.org/dist/{ver}/node-{ver}-win-x64.zip"
    raise SystemExit("未在 nodejs.org 找到 v24.x Windows x64 便携包")


def install_node(runtime: Path) -> None:
    node_dir = runtime / "node"
    node_exe = node_dir / "node.exe"
    if node_exe.is_file():
        print("[3/5] 已有便携 node.exe，跳过下载")
        return
    ver, url = latest_node24_zip_url()
    print(f"[3/5] 下载便携 Node.js {ver} ({url}) ...")
    node_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "node.zip"
        urllib.request.urlretrieve(url, archive)
        with zipfile.ZipFile(archive) as zf:
            member = next(name for name in zf.namelist() if name.endswith("/node.exe"))
            node_exe.write_bytes(zf.read(member))


def normalize(name: str) -> str:
    return name.lower().replace("_", "-").replace(".", "-")


def trim_packages(python: Path, env: dict[str, str]) -> None:
    out = subprocess.run(
        [str(python), "-s", "-m", "pip", "list", "--format=json"],
        check=True, capture_output=True, text=True, env=env,
    ).stdout
    installed = json.loads(out)
    to_remove = [
        pkg["name"]
        for pkg in installed
        if normalize(pkg["name"]).startswith(TRIMMED_PREFIXES)
    ]
    if to_remove:
        print(f"      裁剪大包：{', '.join(to_remove)}")
        run([str(python), "-s", "-m", "pip", "uninstall", "-y", *to_remove], env=env)


def prune_python_runtime(python_dir: Path) -> None:
    """清理便携 Python 中运行时用不到的测试集、开发头文件、调试符号与字节码缓存。"""
    removed_dirs = 0
    for rel in PRUNE_PYTHON_SUBDIRS:
        target = python_dir / rel
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
            removed_dirs += 1

    pycache_count = 0
    for cache_dir in list(python_dir.rglob("__pycache__")):
        if cache_dir.is_dir():
            shutil.rmtree(cache_dir, ignore_errors=True)
            pycache_count += 1

    pdb_count = 0
    for pdb in python_dir.rglob("*.pdb"):
        if pdb.is_file():
            pdb.unlink(missing_ok=True)
            pdb_count += 1

    print(f"      瘦身清理：移除 {removed_dirs} 个开发/测试目录、{pycache_count} 个 __pycache__、{pdb_count} 个 .pdb")


def build_bin_launchers(runtime: Path) -> None:
    print("[4/5] 生成 runtime\\bin 启动壳 ...")
    bin_dir = runtime / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    csc = find_csc()
    targets = [
        ("openviking-server", "openviking_cli.server_bootstrap"),
        ("vikingbot", "vikingbot"),
    ]
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        for name, module in targets:
            (bin_dir / f"{name}.cmd").write_text(
                f'@echo off\r\n"%~dp0..\\python\\python.exe" -s -m {module} %*\r\n',
                encoding="utf-8",
            )
            cs_file = tmp_dir / f"{name}.cs"
            cs_file.write_text(SHIM_CS.replace("__MODULE__", module), encoding="utf-8")
            run([
                str(csc), "/nologo", "/optimize+", "/target:exe",
                f"/out:{bin_dir / (name + '.exe')}",
                str(cs_file),
            ])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--python-dir", type=Path, required=True, help="独立便携 Python 3.12 目录（含 python.exe）")
    parser.add_argument("--upstream-repo", type=Path, required=True, help="上游 OpenViking Git 仓库目录")
    parser.add_argument("--openviking-version", default="0.6.0", help="要安装的 PyPI openviking 版本")
    parser.add_argument("--upstream-ref", help="上游插件源码 tag/commit，默认 v<openviking-version>")
    parser.add_argument("--runtime", type=Path, default=DEFAULT_RUNTIME, help="输出运行时目录")
    args = parser.parse_args()

    runtime = args.runtime.resolve()
    python_dst = runtime / "python"

    print(f"[1/5] 复制便携 Python 到 {python_dst} ...")
    if runtime.exists():
        shutil.rmtree(runtime)
    runtime.mkdir(parents=True, exist_ok=True)
    shutil.copytree(args.python_dir.resolve(), python_dst)

    python = python_dst / "python.exe"
    if not python.is_file():
        raise SystemExit(f"无效的便携 Python 目录：{python_dst}")

    # 移除 uv 便携 Python 自带的 PEP 668 标记，允许在隔离的便携运行时内执行 pip 安装/卸载
    for marker in (python_dst / "EXTERNALLY-MANAGED", python_dst / "Lib" / "EXTERNALLY-MANAGED"):
        if marker.is_file():
            marker.unlink()

    env = {**os.environ, "PYTHONNOUSERSITE": "1", "PYTHONUTF8": "1"}

    print(f"[2/5] 安装 openviking[bot]=={args.openviking_version} 与桌面依赖 ...")
    run([str(python), "-s", "-m", "pip", "install", "--upgrade", "pip"], env=env)
    run([
        str(python), "-s", "-m", "pip", "install",
        "--no-warn-script-location", "--no-compile",
        f"openviking[bot]=={args.openviking_version}",
        *DESKTOP_PACKAGES,
    ], env=env)
    trim_packages(python, env)

    # 移除 pip 生成的含硬编码路径的 Scripts 目录
    scripts_dir = python_dst / "Scripts"
    if scripts_dir.exists():
        shutil.rmtree(scripts_dir)

    prune_python_runtime(python_dst)

    install_node(runtime)
    build_bin_launchers(runtime)

    ref = args.upstream_ref or f"v{args.openviking_version}"
    print(f"[5/5] 从上游仓库 {args.upstream_repo} ({ref}) 构建安装器与离线插件包 ...")
    run([
        str(python), "-s", "-B", str(ROOT / "scripts" / "build_plugins.py"),
        "--repo", str(args.upstream_repo.resolve()),
        "--ref", ref,
    ], env=env)

    print(f"完成：便携运行时已就绪 -> {runtime}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
    main()
