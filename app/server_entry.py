"""OpenViking 服务启动入口（个人版包装）。

相比直接运行 openviking_cli.server_bootstrap，多做两件事：
1. 先显式登记 .js/.css 等 MIME 类型。Windows 上 Python 的 mimetypes 会读注册表，
   注册表被改坏时 /studio/ 的 JS 会以 text/plain 返回，被浏览器的模块脚本严格校验拒载。
2. 启动失败时把完整 traceback 写进日志。官方入口只打印异常类型（raise ... from None），
   但原异常仍保存在 __context__ 里，这里取出来打印，供界面展示失败原因。
"""

from __future__ import annotations

import mimetypes
import runpy
import sys
import traceback

# 服务端静态资源必须使用的 MIME 类型，不受系统注册表影响
REQUIRED_MIME_TYPES = {
    ".js": "application/javascript",
    ".mjs": "application/javascript",
    ".css": "text/css",
    ".wasm": "application/wasm",
}


def register_mime_types() -> None:
    for extension, mime in REQUIRED_MIME_TYPES.items():
        mimetypes.add_type(mime, extension)


def main() -> None:
    register_mime_types()
    try:
        runpy.run_module("openviking_cli.server_bootstrap", run_name="__main__", alter_sys=True)
    except SystemExit as exit_signal:
        cause = exit_signal.__context__
        if cause is not None:
            traceback.print_exception(type(cause), cause, cause.__traceback__, file=sys.stderr)
            sys.stderr.flush()
        raise
    except Exception:
        traceback.print_exc()
        sys.stderr.flush()
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
