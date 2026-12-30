"""打包前整理并校验便携运行时（build/runtime）。

做三件事，任何一步失败都以非零退出码中断打包：
1. 给 openviking 的 embedder 包补上火山引擎 SDK 的可选导入（幂等）。
2. 清理“包目录已被裁剪、.dist-info 仍残留”的孤儿元数据（--remove-orphans）。
3. 在隔离模式（不读用户级 site-packages）下做真实导入冒烟测试。

用法（用便携运行时自带的 Python 执行）：
    build\\runtime\\python\\python.exe -s scripts\\prepare_runtime.py --runtime build\\runtime --remove-orphans
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

# 启动服务时会被无条件导入的模块；任何一个缺依赖，服务都会启动即失败
SMOKE_IMPORTS = [
    "openviking.models.embedder",
    "openviking.parse.accessors",
    "openviking.server.bootstrap",
    "openviking.server.app",
    "openviking_cli.server_bootstrap",
]

# 打包必须保留的第三方包（顶层模块名）；裁剪时误删会导致启动失败
REQUIRED_PACKAGES = ["lark_oapi"]

# 已被整体裁剪（目录删除、RECORD 也被清空）但元数据残留的发行包；RECORD 里没有任何安装内容，
# 只能按名字认定。volcengine-python-sdk 约 479 MB，个人版走 OpenAI 兼容网关不需要它
TRIMMED_DISTRIBUTION_PREFIXES = ("volcengine_python_sdk-",)

EMBEDDER_ORIGINAL = """from openviking.models.embedder.volcengine_embedders import (
    VolcengineDenseEmbedder,
    VolcengineHybridEmbedder,
    VolcengineSparseEmbedder,
)
"""
EMBEDDER_PATCHED = """try:
    from openviking.models.embedder.volcengine_embedders import (
        VolcengineDenseEmbedder,
        VolcengineHybridEmbedder,
        VolcengineSparseEmbedder,
    )
except ImportError:  # 火山引擎 SDK 未随包携带（个人版走 OpenAI 兼容网关，不需要它）
    VolcengineDenseEmbedder = None
    VolcengineHybridEmbedder = None
    VolcengineSparseEmbedder = None
"""


def patch_embedder_init(site_packages: Path) -> str:
    """让 embedder 包在缺少火山引擎 SDK 时仍可导入，返回处理结果描述。"""
    target = site_packages / "openviking" / "models" / "embedder" / "__init__.py"
    if not target.is_file():
        return f"跳过：未找到 {target}"
    text = target.read_text(encoding="utf-8")
    if EMBEDDER_PATCHED in text:
        return "已是补丁状态"
    if EMBEDDER_ORIGINAL not in text:
        return "警告：embedder/__init__.py 结构与预期不同，未打补丁（请人工确认）"
    target.write_text(text.replace(EMBEDDER_ORIGINAL, EMBEDDER_PATCHED), encoding="utf-8")
    return "已打补丁"


SESSION_KEY_ORIGINAL = '''    def safe_name(self):
        return f"{self.type}__{self.channel_id}__{self.chat_id}"
'''
# vikingbot 把 safe_name 直接当 OpenViking 会话 ID，而服务端会用它建本地目录；
# Web 聊天的 chat_id 含 ":"，Windows 目录名不允许，提交记忆会报 os error 123。把 Windows 非法字符换成 "_"
SESSION_KEY_PATCHED = '''    def safe_name(self):
        import re

        return re.sub(r'[<>:"/\\\\|?*\\x00-\\x1f]', "_", f"{self.type}__{self.channel_id}__{self.chat_id}")
'''


def patch_session_key_safe_name(site_packages: Path) -> str:
    """让 vikingbot 的会话名不含 Windows 非法字符，返回处理结果描述。"""
    target = site_packages / "vikingbot" / "config" / "schema.py"
    if not target.is_file():
        return f"跳过：未找到 {target}"
    text = target.read_text(encoding="utf-8")
    if SESSION_KEY_PATCHED in text:
        return "已是补丁状态"
    if SESSION_KEY_ORIGINAL not in text:
        return "警告：vikingbot schema.py 结构与预期不同，未打补丁（请人工确认）"
    target.write_text(text.replace(SESSION_KEY_ORIGINAL, SESSION_KEY_PATCHED), encoding="utf-8")
    return "已打补丁"


def dist_info_top_levels(dist_info: Path) -> set[str]:
    """从 RECORD 读出该发行包安装的顶层目录/模块名（忽略元数据与脚本）。"""
    record = dist_info / "RECORD"
    names: set[str] = set()
    if not record.is_file():
        return names
    for line in record.read_text(encoding="utf-8", errors="replace").splitlines():
        path = line.split(",", 1)[0].replace("\\", "/")
        first = path.split("/", 1)[0]
        if not first or first == ".." or first.endswith(".dist-info") or first == "__pycache__":
            continue
        names.add(first)
    return names


def find_orphan_dist_infos(site_packages: Path) -> list[Path]:
    """找出所有安装内容都已不存在的 .dist-info（包被裁剪但元数据残留）。"""
    orphans = []
    for dist_info in sorted(site_packages.glob("*.dist-info")):
        tops = dist_info_top_levels(dist_info)
        if tops and not any((site_packages / name).exists() for name in tops):
            orphans.append(dist_info)
        elif not tops and dist_info.name.startswith(TRIMMED_DISTRIBUTION_PREFIXES):
            orphans.append(dist_info)
    return orphans


def smoke_test(python: Path, site_packages: Path) -> list[str]:
    """隔离模式下逐个导入关键模块，返回失败描述列表。"""
    env = os.environ.copy()
    env["PYTHONPATH"] = str(site_packages)
    env["PYTHONNOUSERSITE"] = "1"  # 不能让开发机用户目录里的包掩盖缺失
    failures = []
    for module in SMOKE_IMPORTS:
        try:
            proc = subprocess.run(
                [str(python), "-s", "-c", f"import {module}"],
                env=env, capture_output=True, text=True, timeout=180,
            )
        except subprocess.TimeoutExpired:
            failures.append(f"{module}: 导入超过 180 秒未完成")
            continue
        if proc.returncode != 0:
            last = (proc.stderr or proc.stdout).strip().splitlines()[-1:] or ["(无输出)"]
            failures.append(f"{module}: {last[0]}")
    return failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", required=True, help="便携运行时根目录（含 python\\）")
    parser.add_argument("--remove-orphans", action="store_true", help="删除孤儿 .dist-info")
    args = parser.parse_args()

    runtime = Path(args.runtime).resolve()
    python = runtime / "python" / "python.exe"
    site_packages = runtime / "python" / "Lib" / "site-packages"
    if not python.is_file() or not site_packages.is_dir():
        print(f"[错误] 运行时不完整：{runtime}", file=sys.stderr)
        return 1

    print(f"[1/3] embedder 补丁：{patch_embedder_init(site_packages)}")
    print(f"      vikingbot 会话名补丁：{patch_session_key_safe_name(site_packages)}")

    orphans = find_orphan_dist_infos(site_packages)
    if args.remove_orphans:
        for item in orphans:
            shutil.rmtree(item, ignore_errors=True)
    print(f"[2/3] 孤儿 .dist-info：{len(orphans)} 个" + ("（已删除）" if args.remove_orphans and orphans else ""))
    for item in orphans:
        print(f"      - {item.name}")

    missing = [name for name in REQUIRED_PACKAGES if not (site_packages / name).exists()]
    if missing:
        print(f"[错误] 必需的包缺失：{', '.join(missing)}（请用运行时 pip 安装，不要从白名单里裁掉）", file=sys.stderr)
        return 1

    failures = smoke_test(python, site_packages)
    if failures:
        print("[3/3] 导入冒烟测试失败：", file=sys.stderr)
        for item in failures:
            print(f"      - {item}", file=sys.stderr)
        return 1
    print(f"[3/3] 导入冒烟测试通过（{len(SMOKE_IMPORTS)} 个模块）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
