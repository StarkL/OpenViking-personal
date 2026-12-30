"""打包前的端到端冒烟：用运行时真实启动服务，并跑一次离线插件安装。

全程在临时的用户目录里进行：不读写你的 ~/.openviking 与智能体配置，不占用默认端口，
也不调用任何大模型接口（模型地址指向不存在的本机端口）。

用法（工程根目录）：
    build\\runtime\\python\\python.exe -s -B scripts\\smoke_runtime.py
升级过内核时，加上旧版运行时目录，验证旧版本写入的数据新版本能读出来：
    build\\runtime\\python\\python.exe -s -B scripts\\smoke_runtime.py --upgrade-from build\\runtime-backup-<旧版本>
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNTIME = ROOT / "build" / "runtime"
HOST = "127.0.0.1"
# 避开正式服务的 1933
PREFERRED_PORT = 19433
START_TIMEOUT_SECONDS = 180
# 没有服务监听的地址，保证冒烟过程不产生模型调用
UNREACHABLE_MODEL_URL = "http://127.0.0.1:9/v1"
# 升级兼容验证用的样例文件
COMPAT_DIR_URI = "viking://resources/compat"
COMPAT_FILE_URI = f"{COMPAT_DIR_URI}/note.md"
COMPAT_CONTENT = "升级兼容验证：这段文字由旧版本写入"


def isolated_env(home: Path) -> dict:
    env = dict(os.environ)
    for name in [key for key in env if key.upper().startswith(("OPENVIKING_", "OV_"))]:
        del env[name]
    env.update(
        USERPROFILE=str(home),
        HOME=str(home),
        APPDATA=str(home / "AppData" / "Roaming"),
        LOCALAPPDATA=str(home / "AppData" / "Local"),
        COPILOT_HOME=str(home / ".copilot"),
    )
    return env


def fetch(url: str, body: dict | None = None) -> tuple[int, str]:
    """直连本机服务；带 body 时按 JSON 发 POST。"""
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=60) as response:
        return response.status, response.read().decode("utf-8", errors="replace")


def wait_health(url: str, process: subprocess.Popen) -> dict:
    deadline = time.time() + START_TIMEOUT_SECONDS
    while time.time() < deadline and process.poll() is None:
        try:
            status, body = fetch(f"{url}/health")
            if status == 200:
                return json.loads(body)
        except (OSError, ValueError):
            pass
        time.sleep(1)
    raise RuntimeError("服务没有在限定时间内就绪")


@contextlib.contextmanager
def running_server(manager, runtime: Path, conf: Path, log: Path, url: str):
    """用指定运行时拉起服务，返回（子进程环境, /health 内容），退出时结束进程。"""
    # 环境变量决定子进程的 PYTHONPATH 指向哪一套运行时
    os.environ["OV_PERSONAL_RUNTIME"] = str(runtime)
    env = manager.ServerManager().build_env()
    command = [
        str(runtime / "python" / "python.exe"), "-s", "-B", str(ROOT / "app" / "server_entry.py"),
        "--config", str(conf),
    ]
    with open(log, "ab") as output:
        process = subprocess.Popen(command, cwd=str(conf.parent), env=env, stdout=output, stderr=subprocess.STDOUT)
    try:
        yield env, wait_health(url, process)
    finally:
        # 只结束本脚本拉起的进程树，不按端口或进程名清理，避免误杀已安装版
        manager.kill_pid_tree(process.pid)
        process.wait(timeout=30)


def write_compat_data(url: str) -> None:
    fetch(f"{url}/api/v1/fs/mkdir", {"uri": COMPAT_DIR_URI})
    fetch(f"{url}/api/v1/content/write", {"uri": COMPAT_FILE_URI, "content": COMPAT_CONTENT, "mode": "create"})


def check_compat_data(url: str) -> None:
    _, body = fetch(f"{url}/api/v1/content/read?uri={urllib.parse.quote(COMPAT_FILE_URI)}")
    if COMPAT_CONTENT not in str(json.loads(body).get("result")):
        raise RuntimeError("旧版本写入的内容读不出来")
    print("[通过] 旧版本写入的数据能正常读出")


def check_server(env: dict, health: dict, url: str, expected_version: str) -> None:
    version = str(health.get("version", "")).removeprefix("v")
    if version != expected_version:
        raise RuntimeError(f"/health 版本为 {version or '空'}，应为 {expected_version}")
    print(f"[通过] 服务启动，/health 版本 {version}")
    status, _ = fetch(f"{url}/studio/")
    print(f"[通过] /studio/ 页面返回 {status}")
    check_installer(env, url)


def check_memory_count(manager) -> None:
    """概览页记忆条数依赖内核接口，上游删改接口时在打包前拦下来。"""
    count = manager.ServerManager().overview()["memory_count"]
    if count is None:
        raise RuntimeError("概览页取不到记忆条数")
    print(f"[通过] 概览页记忆条数接口可用（{count} 条）")


def check_installer(env: dict, url: str) -> None:
    """按程序内一键接入的同款参数，向隔离目录安装 Copilot 插件。"""
    install_env = dict(
        env,
        OPENVIKING_SKIP_VERSION_CHECK="1",
        OPENVIKING_INSTALLER_REEXEC="0",
        OPENVIKING_MARKETPLACE_ARCHIVE_URL=(RUNTIME / "marketplace.zip").as_uri(),
        OPENVIKING_URL=url,
    )
    command = [
        str(RUNTIME / "node" / "node.exe"),
        str(RUNTIME / "installer" / "memory-plugin-shared" / "installer" / "install.mjs"),
        "--yes", "--lang", "zh", "--source", "archive", "--harness", "copilot", "--url", url,
    ]
    result = subprocess.run(
        command, cwd=env["USERPROFILE"], env=install_env, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
    )
    mcp_config = Path(env["COPILOT_HOME"]) / "mcp-config.json"
    if result.returncode != 0 or not mcp_config.is_file():
        print(result.stdout[-3000:] + result.stderr[-3000:])
        raise RuntimeError("离线插件安装失败")
    print("[通过] 安装器用离线插件包完成 Copilot 接入")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--upgrade-from", help="旧版运行时目录，验证其写入的数据新版本能读")
    args = parser.parse_args()
    old_runtime = Path(args.upgrade_from).resolve() if args.upgrade_from else None

    with tempfile.TemporaryDirectory(prefix="ov-smoke-", ignore_cleanup_errors=True) as folder:
        home = Path(folder)
        env = isolated_env(home)
        # 应用代码按环境变量定位用户目录，所以先改环境再导入
        os.environ.clear()
        os.environ.update(env)
        sys.path.insert(0, str(ROOT / "app"))
        import server_manager

        port = server_manager.find_available_port(HOST, PREFERRED_PORT)
        conf_data = server_manager.default_ov_conf(HOST, port)
        for section in (conf_data["vlm"], conf_data["embedding"]["dense"]):
            section.update(api_base=UNREACHABLE_MODEL_URL, api_key="smoke-test")
        conf_data["storage"]["workspace"] = str(home / "data")
        server_manager.save_ov_conf(conf_data)

        conf = server_manager.ov_conf_path()
        url = f"http://{HOST}:{port}"
        log = home / "server.log"
        dist_info = next((RUNTIME / "python" / "Lib" / "site-packages").glob("openviking-*.dist-info"))
        expected = dist_info.name.removeprefix("openviking-").removesuffix(".dist-info")
        try:
            if old_runtime:
                with running_server(server_manager, old_runtime, conf, log, url):
                    write_compat_data(url)
            with running_server(server_manager, RUNTIME, conf, log, url) as (env, health):
                check_server(env, health, url, expected)
                check_memory_count(server_manager)
                if old_runtime:
                    check_compat_data(url)
        except Exception:
            if log.is_file():
                print(log.read_text(encoding="utf-8", errors="replace")[-4000:])
            raise


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
    main()
