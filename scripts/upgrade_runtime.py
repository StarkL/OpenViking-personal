"""把便携运行时（build\\runtime）里的 openviking 升级到 PyPI 上的指定版本，或本地的 whl 安装包。

运行时是裁剪过的（删掉了火山引擎 SDK、kubernetes 等大包），直接 pip install -U 会把它们装回来，
所以这里只换 openviking 本体，再补上“新版本真正新增、且不在裁剪名单里”的依赖。

用法（工程根目录）：
    build\\runtime\\python\\python.exe -s -B scripts\\upgrade_runtime.py --check --proxy http://127.0.0.1:7890
    build\\runtime\\python\\python.exe -s -B scripts\\upgrade_runtime.py --proxy http://127.0.0.1:7890
    build\\runtime\\python\\python.exe -s -B scripts\\upgrade_runtime.py --wheel <GitHub Actions 编出的 whl> --proxy http://127.0.0.1:7890
升级前会把整个运行时备份到 <运行时目录>-backup-<旧版本>，出问题时删掉运行时、把备份改回原名即可回滚。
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
from pathlib import Path

from build_wheel import missing_wheel_files

ROOT = Path(__file__).resolve().parent.parent
WHEEL_DIR = ROOT / "build" / "wheels"
PYPI_URL = "https://pypi.org/pypi/openviking/json"
# 个人版安装的附加组件（VikingBot），决定依赖清单
EXTRAS = "bot"
# 故意裁掉的依赖（按名字前缀，小写）：个人版走 OpenAI 兼容网关用不到，装回来会让安装包大几百 MB
TRIMMED_PREFIXES = ("volcengine-python-sdk", "volcengine-ark-runtime", "volcenginesdk-", "kubernetes", "twisted")


def normalize(name: str) -> str:
    return name.lower().replace("_", "-").replace(".", "-")


class Runtime:
    """一个便携运行时目录，以及在它里面执行 pip 的方式。"""

    def __init__(self, root: Path, proxy: str | None) -> None:
        self.root = root
        self.python = root / "python" / "python.exe"
        self.site_packages = root / "python" / "Lib" / "site-packages"
        self.scripts_dir = root / "python" / "Scripts"
        self.proxy = proxy

    def installed_version(self) -> str:
        found = sorted(self.site_packages.glob("openviking-*.dist-info"))
        if len(found) != 1:
            raise SystemExit(f"[错误] 运行时里应当只有一个 openviking 版本，实际：{[p.name for p in found]}")
        return found[0].name.removeprefix("openviking-").removesuffix(".dist-info")

    def pip(self, *args: str, network: bool = False) -> None:
        command = [str(self.python), "-s", "-m", "pip", *args, "--disable-pip-version-check"]
        if network and self.proxy:
            command += ["--proxy", self.proxy]
        # 不能看到开发机用户目录里的包，否则 pip 会以为依赖已经装好
        subprocess.run(command, check=True, env={**os.environ, "PYTHONNOUSERSITE": "1"})


def latest_version(proxy: str | None) -> str:
    handlers = [urllib.request.ProxyHandler({"http": proxy, "https": proxy})] if proxy else []
    with urllib.request.build_opener(*handlers).open(PYPI_URL, timeout=30) as response:
        return json.load(response)["info"]["version"]


def plan_new_dependencies(runtime: Runtime, wheel: Path) -> list[str]:
    """预演安装，返回需要一并安装的依赖（已剔除裁剪名单），格式 名称==版本。"""
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder) / "report.json"
        runtime.pip(
            "install", f"openviking[{EXTRAS}] @ {wheel.as_uri()}",
            "--dry-run", "--quiet", "--report", str(report), network=True,
        )
        planned = json.loads(report.read_text(encoding="utf-8"))["install"]
    needed = []
    for item in planned:
        name = item["metadata"]["name"]
        key = normalize(name)
        if key != "openviking" and not key.startswith(TRIMMED_PREFIXES):
            needed.append(f"{name}=={item['metadata']['version']}")
    return needed


def upgrade(runtime: Runtime, target: str, wheel: Path | None = None) -> None:
    current = runtime.installed_version()
    backup = runtime.root.with_name(f"{runtime.root.name}-backup-{current}")
    if backup.exists():
        print(f"[1/4] 沿用已有备份：{backup}")
    else:
        print(f"[1/4] 备份运行时到 {backup} ...")
        shutil.copytree(runtime.root, backup)

    if wheel is None:
        print(f"[2/4] 下载 openviking {target} ...")
        runtime.pip("download", f"openviking=={target}", "--no-deps", "-d", str(WHEEL_DIR), network=True)
        wheel = next(WHEEL_DIR.glob(f"openviking-{target}-*.whl"))
    else:
        print(f"[2/4] 使用本地安装包：{wheel}")

    print("[3/4] 只安装本体与真正新增的依赖 ...")
    extra_packages = plan_new_dependencies(runtime, wheel)
    print(f"      新增或升级的依赖：{', '.join(extra_packages) or '无'}")
    had_scripts_dir = runtime.scripts_dir.exists()
    runtime.pip("install", "--no-deps", "--no-warn-script-location", str(wheel))
    if extra_packages:
        runtime.pip("install", "--no-deps", "--no-warn-script-location", *extra_packages, network=True)
    # pip 生成的启动程序写死了本机 Python 路径，发给别人用不了；程序用的是 runtime\bin 下的启动壳
    if not had_scripts_dir and runtime.scripts_dir.exists():
        shutil.rmtree(runtime.scripts_dir)

    print("[4/4] 重打补丁并做导入冒烟测试 ...")
    prepared = subprocess.run(
        [str(runtime.python), "-s", "-B", str(ROOT / "scripts" / "prepare_runtime.py"),
         "--runtime", str(runtime.root), "--remove-orphans"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env={**os.environ, "PYTHONUTF8": "1"},
    )
    print(prepared.stdout + prepared.stderr)
    # 补丁对不上只会打印“警告”，升级场景下必须当作失败处理
    if prepared.returncode != 0 or "警告" in prepared.stdout:
        raise SystemExit(f"[错误] 补丁或导入校验未通过，请处理后重跑，或用备份回滚：{backup}")
    print(f"完成：openviking {current} → {target}。确认无误后可删除备份 {backup}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--version", help="目标版本，默认 PyPI 最新正式版")
    source.add_argument("--wheel", type=Path, help="本地 whl 安装包（如 GitHub Actions 编出的开发版）")
    parser.add_argument("--runtime", default=str(ROOT / "build" / "runtime"), help="运行时目录")
    parser.add_argument("--proxy", help="下载代理，例如 http://127.0.0.1:7890")
    parser.add_argument("--check", action="store_true", help="只比较版本，不做任何修改")
    args = parser.parse_args()

    runtime = Runtime(Path(args.runtime).resolve(), args.proxy)
    current = runtime.installed_version()
    wheel = args.wheel.resolve() if args.wheel else None
    if wheel:
        # 本地包缺原生模块或页面时直接拒绝，避免打出残缺版本
        missing = missing_wheel_files(wheel)
        if missing:
            raise SystemExit(f"[错误] {wheel.name} 缺少：{', '.join(missing)}")
        # whl 文件名固定是 openviking-<版本>-<平台标签>.whl
        target = wheel.name.split("-")[1]
    else:
        target = args.version or latest_version(args.proxy)
    print(f"当前 openviking {current}，目标 {target}")
    if current == target:
        print("版本一致，无需升级")
    elif not args.check:
        upgrade(runtime, target, wheel)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
    main()
