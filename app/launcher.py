"""OpenViking 个人版启动入口：用自带运行时启动桌面程序。"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def main() -> int:
    if getattr(sys, "frozen", False):
        app_dir = Path(sys.executable).resolve().parent
    else:
        app_dir = Path(__file__).resolve().parent
    runtime = Path(os.environ.get("OV_PERSONAL_RUNTIME") or (app_dir / "runtime"))
    python = runtime / "python" / "python.exe"
    if not python.is_file():
        python = Path(sys.executable)
    env = os.environ.copy()
    env["OV_PERSONAL_RUNTIME"] = str(runtime)
    env["PYTHONPATH"] = str(app_dir) + os.pathsep + str(python.parent / "Lib" / "site-packages")
    env["PYTHONUNBUFFERED"] = "1"
    # 避免子进程走系统代理访问本机
    no_proxy = env.get("NO_PROXY") or ""
    parts = [p.strip() for p in no_proxy.split(",") if p.strip()]
    for item in ("127.0.0.1", "localhost"):
        if item not in parts:
            parts.append(item)
    env["NO_PROXY"] = ",".join(parts)
    env["no_proxy"] = env["NO_PROXY"]
    env["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

    desktop = app_dir / "app" / "desktop.py"
    if not desktop.is_file():
        desktop = app_dir / "desktop.py"
    cmd = [str(python), str(desktop), *sys.argv[1:]]
    proc = subprocess.Popen(cmd, cwd=str(app_dir), env=env)
    return proc.wait()


if __name__ == "__main__":
    raise SystemExit(main())
