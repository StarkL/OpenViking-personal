"""运行异常日志：把桌面端遇到的异常连同上下文沉淀到 ~/.openviking/logs/error_log.log，
方便用户把这个文件发给开发者排查问题。写入过程自身绝不抛异常，也绝不记录 API Key 等密钥。"""
from __future__ import annotations

import platform
import re
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Optional

try:
    from .server_manager import ov_home, read_app_version
except ImportError:  # 直接以脚本运行
    from server_manager import ov_home, read_app_version

ERROR_LOG_NAME = "error_log.log"  # 异常日志文件名
ERROR_LOG_MAX_BYTES = 1024 * 1024  # 超过 1MB 就轮转为 .1 备份，只保留一份旧文件，避免无限增长
ERROR_LOG_SERVER_TAIL_LINES = 40  # 每条异常附带的服务日志末尾行数
ERROR_LOG_FIELD_MAX_CHARS = 4000  # 单个字段最多记录的字符数，防止超长内容撑大文件
ERROR_LOG_ENTRY_SEPARATOR = "=" * 78

# 脱敏规则：(匹配密钥形态的正则, 替换文本)，覆盖常见的 sk- 开头 Key、Bearer 令牌与 key=value / "key": "value" 形式
_REDACT_RULES = [
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"), "sk-***"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{8,}"), r"\1***"),
    (re.compile(
        r"(?i)([\"']?(?:api[_-]?key|apikey|token|secret|password|authorization)[\"']?\s*[:=]\s*[\"']?)"
        r"[^\s\"',}]{4,}"), r"\1***"),
]

_write_lock = threading.Lock()  # 多线程同时写同一个文件时串行化


def error_log_path() -> Path:
    return ov_home() / "logs" / ERROR_LOG_NAME


def redact_secrets(text: str) -> str:
    """把文本里形如密钥的内容替换为 ***。"""
    for pattern, replacement in _REDACT_RULES:
        text = pattern.sub(replacement, text)
    return text


def _clip(text: str) -> str:
    if len(text) <= ERROR_LOG_FIELD_MAX_CHARS:
        return text
    return text[:ERROR_LOG_FIELD_MAX_CHARS] + f"\n…（已截断，原长 {len(text)} 字符）"


def _rotate_if_needed(path: Path) -> None:
    try:
        if path.is_file() and path.stat().st_size >= ERROR_LOG_MAX_BYTES:
            backup = path.with_name(path.stem + ".1" + path.suffix)
            path.replace(backup)
    except OSError:
        pass


def format_entry(operation: str, exc: Optional[BaseException] = None, context: Optional[dict] = None,
                 server_log_tail: str = "", message: str = "") -> str:
    """拼装一条异常记录（已脱敏）。"""
    lines = [
        ERROR_LOG_ENTRY_SEPARATOR,
        f"时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"操作：{operation}",
        f"版本：{read_app_version()}  系统：{platform.platform()}  Python：{platform.python_version()}",
    ]
    if message:
        lines.append(f"说明：{_clip(message)}")
    if exc is not None:
        lines.append(f"异常：{type(exc).__name__}: {_clip(str(exc))}")
        stack = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        lines.append("堆栈：\n" + _clip(stack.rstrip()))
    if context:
        lines.append("上下文：")
        lines.extend(f"  {key} = {_clip(str(value))}" for key, value in context.items())
    if server_log_tail.strip():
        tail = "\n".join(server_log_tail.strip().splitlines()[-ERROR_LOG_SERVER_TAIL_LINES:])
        lines.append(f"服务日志末尾（最近 {ERROR_LOG_SERVER_TAIL_LINES} 行以内）：\n" + _clip(tail))
    return redact_secrets("\n".join(lines)) + "\n"


def record_error(operation: str, exc: Optional[BaseException] = None, context: Optional[dict] = None,
                 server_log_tail: str = "", message: str = "") -> bool:
    """写入一条异常记录；写入失败时静默返回 False，不影响主流程。"""
    try:
        entry = format_entry(operation, exc, context, server_log_tail, message)
        path = error_log_path()
        with _write_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            _rotate_if_needed(path)
            with open(path, "a", encoding="utf-8") as fp:
                fp.write(entry)
        return True
    except Exception:
        return False


def install_excepthooks() -> None:
    """兜底：主线程与子线程中没被捕获的异常也写入异常日志。"""
    previous_hook = sys.excepthook

    def main_hook(exc_type, exc_value, exc_tb):
        if exc_value is not None:
            record_error("未捕获的异常（主线程）", exc_value)
        previous_hook(exc_type, exc_value, exc_tb)

    sys.excepthook = main_hook

    def thread_hook(args: Any) -> None:
        if args.exc_value is not None:
            thread_name = args.thread.name if args.thread else "未知"
            record_error(f"未捕获的异常（线程 {thread_name}）", args.exc_value)

    threading.excepthook = thread_hook
