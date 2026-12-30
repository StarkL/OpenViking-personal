"""从 OpenViking 源码仓库的指定版本，重建运行时里的智能体安装器与离线插件包。

产物：
    build\\runtime\\installer\\            官方安装器引擎（installer.zip 解包后的内容）
    build\\runtime\\marketplace.zip        离线插件包
    build\\runtime\\plugins-source.json    本次使用的源码版本与提交号

源码用 git archive 按版本导出到临时目录，不会切换或改动仓库当前分支。
默认版本取运行时里 openviking 的版本号（tag：v<版本>），让插件和服务端保持一致。

用法（工程根目录）：
    build\\runtime\\python\\python.exe -s -B scripts\\build_plugins.py --repo <OpenViking 源码目录>
"""
from __future__ import annotations

import argparse
import datetime
import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNTIME = ROOT / "build" / "runtime"
MARKETPLACE_STAGE = ROOT / "build" / "marketplace"
# 与官方 .github/scripts/stage-memory-plugin-marketplace.sh 的目录清单一致
MARKETPLACE_DIRS = (
    ".claude-plugin",
    ".agents",
    "agent-hook-plugin",
    "opencode-plugin",
    "pi-coding-agent-extension",
    "memory-plugin-shared",
)
# 生成插件需要的源码目录（sync.mjs 还会写入 agent-plugins）
SOURCE_PATHS = ("examples", "agent-plugins", ".github/scripts")
ENGINE_TOP_DIR = "openviking-installer/"


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, encoding="utf-8"
    )
    return result.stdout.strip()


def export_source(repo: Path, ref: str, workdir: Path) -> Path:
    archive = workdir / "source.zip"
    # 关闭换行转换，保证同一版本每次导出的内容一致
    git(repo, "-c", "core.autocrlf=false", "archive", "--format=zip", "-o", str(archive), ref, *SOURCE_PATHS)
    source = workdir / "source"
    with zipfile.ZipFile(archive) as bundle:
        bundle.extractall(source)
    return source


def run_node(source: Path, *args: str) -> None:
    subprocess.run([str(RUNTIME / "node" / "node.exe"), *args], cwd=source, check=True)


def stage_marketplace(source: Path) -> None:
    """拷出插件目录并用官方脚本检查完整性。"""
    if MARKETPLACE_STAGE.exists():
        shutil.rmtree(MARKETPLACE_STAGE)
    for name in MARKETPLACE_DIRS:
        shutil.copytree(
            source / "examples" / name,
            MARKETPLACE_STAGE / name,
            ignore=shutil.ignore_patterns("node_modules", ".git"),
        )
    run_node(source, ".github/scripts/check-marketplace-archive.mjs", str(MARKETPLACE_STAGE), *MARKETPLACE_DIRS)


def write_marketplace_zip() -> None:
    with zipfile.ZipFile(RUNTIME / "marketplace.zip", "w", zipfile.ZIP_DEFLATED) as bundle:
        for path in sorted(MARKETPLACE_STAGE.rglob("*")):
            bundle.write(path, path.relative_to(MARKETPLACE_STAGE).as_posix())


def install_engine(source: Path, workdir: Path, version: str) -> None:
    """用官方脚本打出 installer.zip，再解包覆盖运行时里的安装器。"""
    engine_zip = workdir / "installer.zip"
    run_node(source, ".github/scripts/build-installer-zip.mjs", str(engine_zip), version)
    target = RUNTIME / "installer"
    if target.exists():
        shutil.rmtree(target)
    with zipfile.ZipFile(engine_zip) as bundle:
        for entry in bundle.infolist():
            relative = entry.filename.removeprefix(ENGINE_TOP_DIR)
            if entry.is_dir() or not relative:
                continue
            path = target / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(bundle.read(entry))


def installed_openviking_version() -> str:
    found = next((RUNTIME / "python" / "Lib" / "site-packages").glob("openviking-*.dist-info"))
    return found.name.removeprefix("openviking-").removesuffix(".dist-info")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", required=True, help="OpenViking 源码仓库目录")
    parser.add_argument("--ref", help="tag、分支或提交号，默认 v<运行时里的 openviking 版本>")
    args = parser.parse_args()

    repo = Path(args.repo).resolve()
    ref = args.ref or f"v{installed_openviking_version()}"
    commit = git(repo, "rev-parse", "--short=12", f"{ref}^{{commit}}")
    print(f"插件来源：{ref}（{commit}）")

    with tempfile.TemporaryDirectory() as folder:
        workdir = Path(folder)
        source = export_source(repo, ref, workdir)
        run_node(source, "examples/memory-plugin-shared/sync.mjs")
        stage_marketplace(source)
        write_marketplace_zip()
        install_engine(source, workdir, ref.removeprefix("v"))

    record = {"ref": ref, "commit": commit, "built": str(datetime.date.today())}
    (RUNTIME / "plugins-source.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    print("完成：installer、marketplace.zip、plugins-source.json 已更新")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
    main()
