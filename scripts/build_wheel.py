"""从 OpenViking 源码编译 Windows 版 wheel（Python 安装包）。

只使用 build\\toolchain 下的便携工具链（rustup、msvc、mingw64、perl、nasm、venv 六个子目录，需手工准备），
环境变量只对本次构建的子进程生效，不改系统 PATH 和注册表。
源码在 build\\toolchain\\src 的独立副本里编译，不污染原仓库。

注意：尚未完整跑通。部分杀毒软件可能把编译中间产物误报为木马，需先给
build\\toolchain\\target 加排除项。

用法：build\\toolchain\\venv\\Scripts\\python.exe scripts\\build_wheel.py --ref main --node-dir <Node 24 目录>
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLCHAIN = ROOT / "build" / "toolchain"
SOURCE_COPY = TOOLCHAIN / "src" / "OpenViking"
# Rust 编译缓存放在源码副本之外，清理源码时保留，下次增量编译
CARGO_TARGET = TOOLCHAIN / "target"
WHEEL_DIR = ROOT / "build" / "wheels"
VENV_PYTHON = TOOLCHAIN / "venv" / "Scripts" / "python.exe"

# Rust 依赖包走国内镜像直连；内容由 Cargo.lock 里的校验和保证
CARGO_CONFIG = """[source.crates-io]
replace-with = "rsproxy-sparse"

[source.rsproxy-sparse]
registry = "sparse+https://rsproxy.cn/index/"

[net]
retry = 10
"""

# 缺任何一项都说明某个原生模块或页面没编进去
REQUIRED_WHEEL_FILES = (
    "openviking/bin/ov.exe",
    "openviking/lib/ragfs_python*.pyd",
    "openviking/lib/ov_svr_python*.pyd",
    "openviking/storage/vectordb/engine/_*.pyd",
    "openviking/web_studio/dist/index.html",
)


def output_of(command: list[str], env: dict[str, str] | None = None) -> str:
    """执行命令并返回标准输出（去掉首尾空白）。"""
    return subprocess.run(command, check=True, capture_output=True, text=True, env=env).stdout.strip()


def with_msvc_environment(base_env: dict[str, str]) -> dict[str, str]:
    """叠加便携版 MSVC（微软 C++ 编译器与 Windows SDK）的环境变量。"""
    setup_script = TOOLCHAIN / "msvc" / "setup_x64.bat"
    # 批处理设置的变量只在同一个 cmd 进程里可见，所以执行后立刻打印全部变量带回来
    dumped = subprocess.run(
        f'call "{setup_script}" && set',
        shell=True,
        check=True,
        capture_output=True,
        text=True,
        encoding="mbcs",
        env=base_env,
    ).stdout
    env = {}
    for line in dumped.splitlines():
        key, separator, value = line.partition("=")
        if separator and key:
            env[key.upper()] = value
    if "VCTOOLSINSTALLDIR" not in env:
        sys.exit(f"未能加载 MSVC 环境：{setup_script}")
    return env


def build_environment(node_dir: Path, proxy: str, jobs: int) -> dict[str, str]:
    """组装构建子进程的环境变量。"""
    env = {key.upper(): value for key, value in os.environ.items()}
    tool_dirs = [
        TOOLCHAIN / "venv" / "Scripts",
        TOOLCHAIN / "cargo" / "bin",
        TOOLCHAIN / "mingw64" / "bin",
        # 只加 perl 本体；它自带的 gcc 不能进 PATH，否则会抢走 MinGW
        TOOLCHAIN / "perl" / "perl" / "bin",
        # NASM 汇编器：视频编码库 av-scenechange 和加密库 aws-lc 编译时需要
        TOOLCHAIN / "nasm",
        node_dir,
    ]
    env["PATH"] = os.pathsep.join([*(str(path) for path in tool_dirs), env["PATH"]])
    env.update(
        RUSTUP_HOME=str(TOOLCHAIN / "rustup"),
        CARGO_HOME=str(TOOLCHAIN / "cargo"),
        CARGO_TARGET_DIR=str(CARGO_TARGET),
        CARGO_BUILD_JOBS=str(jobs),
        # 缺原生模块时直接失败，不产出残缺的包
        OV_REQUIRE_RAGFS_BUILD="1",
        PYTHONUTF8="1",
        # npm 下载缓存放在源码副本之外，清理源码后不用重新下载
        NPM_CONFIG_CACHE=str(TOOLCHAIN / "npm-cache"),
        # 前端依赖走国内镜像直连；内容由 package-lock.json 里的校验和保证
        NPM_CONFIG_REGISTRY="https://registry.npmmirror.com",
        NPM_CONFIG_FETCH_RETRIES="6",
    )
    if proxy:
        env.update(HTTP_PROXY=proxy, HTTPS_PROXY=proxy, NO_PROXY="rsproxy.cn,.npmmirror.com,127.0.0.1,localhost")
    return with_msvc_environment(env)


def checkout_source(repository: Path, ref: str) -> str:
    """把指定版本检出到独立源码副本，返回提交号。"""
    commit = output_of(["git", "-C", str(repository), "rev-parse", f"{ref}^{{commit}}"])
    if not (SOURCE_COPY / ".git").is_dir():
        subprocess.run(["git", "clone", "--quiet", str(repository), str(SOURCE_COPY)], check=True)
    git = ["git", "-C", str(SOURCE_COPY)]
    subprocess.run([*git, "fetch", "--quiet", "--force", "--tags", "origin"], check=True)
    subprocess.run([*git, "checkout", "--quiet", "--force", "--detach", commit], check=True)
    # 只清理构建副本里的上次产物，保证包里没有旧文件
    subprocess.run([*git, "clean", "-fdxq"], check=True)
    return commit


def resolve_version(env: dict[str, str]) -> str:
    """按上游 CI 的规则推算版本号（标签之后的提交记为 devN 开发版）。"""
    script = "from scripts.build_support.versioning import resolve_openviking_version as r; print(r())"
    return subprocess.run(
        [str(VENV_PYTHON), "-c", script],
        check=True,
        capture_output=True,
        text=True,
        cwd=SOURCE_COPY,
        env=env,
    ).stdout.strip()


def missing_wheel_files(wheel: Path) -> list[str]:
    """返回 wheel 里缺失的必备文件模式。"""
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
    return [pattern for pattern in REQUIRED_WHEEL_FILES if not fnmatch.filter(names, pattern)]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repository", type=Path, default=ROOT.parent / "OpenViking")
    parser.add_argument("--ref", default="main", help="分支、标签或提交号")
    parser.add_argument("--node-dir", type=Path, required=True, help="Node ≥20.19 的目录（需带 npm）")
    parser.add_argument("--proxy", default="http://127.0.0.1:7890", help="传空字符串表示不用代理")
    parser.add_argument("--jobs", type=int, default=6, help="Rust 并行编译数")
    args = parser.parse_args()

    commit = checkout_source(args.repository, args.ref)
    env = build_environment(args.node_dir, args.proxy, args.jobs)
    (TOOLCHAIN / "cargo" / "config.toml").write_text(CARGO_CONFIG, encoding="utf-8")

    version = resolve_version(env)
    env.update(OPENVIKING_VERSION=version, SETUPTOOLS_SCM_PRETEND_VERSION_FOR_OPENVIKING=version)

    WHEEL_DIR.mkdir(parents=True, exist_ok=True)
    log_path = WHEEL_DIR / "build.log"
    print(f"编译 {version}（{commit[:12]}），日志：{log_path}", flush=True)
    with log_path.open("w", encoding="utf-8", errors="replace") as log:
        result = subprocess.run(
            [str(VENV_PYTHON), "-m", "build", "--wheel", "--no-isolation", "--outdir", str(WHEEL_DIR)],
            cwd=SOURCE_COPY,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    if result.returncode != 0:
        tail = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-60:]
        sys.exit("\n".join(tail) + f"\n编译失败，完整日志见 {log_path}")

    wheel = max(WHEEL_DIR.glob(f"openviking-{version}-*.whl"), key=lambda path: path.stat().st_mtime)
    missing = missing_wheel_files(wheel)
    if missing:
        sys.exit(f"wheel 缺少：{', '.join(missing)}")
    print(f"完成：{wheel}")


if __name__ == "__main__":
    main()
