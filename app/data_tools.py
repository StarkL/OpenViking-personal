"""数据备份、恢复与向量索引重建（不依赖界面，便于单独测试）。

备份包是一个 zip：根目录的 openviking-backup.json 记录格式与向量模型，数据放在 data/ 下，
内容即「数据目录」(workspace) 的完整副本；不包含 ov.conf，因此不会带出 API Key。
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
import urllib.error
import urllib.parse
import zipfile
from pathlib import Path
from typing import Callable, Optional

try:
    from .i18n import tr
except ImportError:  # 直接以脚本运行
    from i18n import tr

BACKUP_FORMAT = 1
MANIFEST_NAME = "openviking-backup.json"
DATA_PREFIX = "data/"
LOCK_FILE_NAME = ".openviking.lock"  # 服务运行时的锁文件，不属于数据
VECTOR_DIR_NAME = "vectordb"  # 向量索引目录，可由源数据重建
REINDEX_URI = "viking://"  # 服务端把空路径视为全局命名空间，即全部数据
REINDEX_POLL_SECONDS = 2.0
REINDEX_TIMEOUT_SECONDS = 3600.0
TERMINAL_TASK_STATUSES = {"completed", "failed", "cancelled"}
# 任务停在 queued 且向量化条数超过该秒数不增长，视为卡死（如向量接口熔断后服务端无限重新入队）
# 注意：服务端执行期间 stage 一直是 queued，不能只凭 stage 判断
REINDEX_STALL_SECONDS = 180.0
HTTP_CONFLICT = 409  # 服务端已有重建索引任务在执行（queue_workers.reindex.max_concurrent = 1）
EMBEDDING_QUEUE_NAME = "Embedding"  # 服务端队列状态表里的向量化队列
SESSION_DIR_NAME = "sessions"  # 会话归档目录，不参与重建索引
DIRECTORY_SUMMARY_NAMES = (".abstract.md", ".overview.md")  # 目录摘要文件，虽是隐藏文件也会生成向量


def _timestamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def embedding_signature(model: str, dimension: int) -> dict:
    return {"model": str(model or ""), "dimension": int(dimension or 0)}


# ---------- 备份 ----------

def export_backup(workspace: Path, destination: Path, embedding: dict) -> dict:
    """把数据目录打包到 destination（.zip）。调用前应已停止服务，保证文件一致。"""
    if not workspace.is_dir():
        return {"ok": False, "message": tr(f"数据目录不存在：{workspace}", f"Data directory does not exist: {workspace}")}
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp_path = destination.with_name(destination.name + ".tmp")
    files = 0
    try:
        with zipfile.ZipFile(temp_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(workspace.rglob("*")):
                if not path.is_file() or path.name == LOCK_FILE_NAME:
                    continue
                archive.write(path, DATA_PREFIX + path.relative_to(workspace).as_posix())
                files += 1
            manifest = {
                "format": BACKUP_FORMAT,
                "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "embedding": embedding,
                "files": files,
            }
            archive.writestr(MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, indent=2))
        temp_path.replace(destination)
    except Exception as exc:
        temp_path.unlink(missing_ok=True)
        return {"ok": False, "message": tr(
            f"导出失败：{type(exc).__name__}: {exc}",
            f"Export failed: {type(exc).__name__}: {exc}",
        )}
    return {"ok": True, "path": str(destination), "files": files, "size": destination.stat().st_size}


def _is_safe_member(name: str) -> bool:
    """压缩包内路径不能是绝对路径、含盘符冒号的任意一段或包含 ..（防止解压越界）。"""
    normalized = name.replace("\\", "/")
    parts = normalized.split("/")
    return not (normalized.startswith("/") or any(":" in part for part in parts) or ".." in parts)


def inspect_backup(archive_path: Path) -> dict:
    """校验备份包并返回清单；不合法时抛 ValueError。"""
    if not zipfile.is_zipfile(archive_path):
        raise ValueError(tr(
            "不是有效的备份文件（需要由「导出备份」生成的 .zip）",
            "Not a valid backup file (expected a .zip created by Export Backup)",
        ))
    with zipfile.ZipFile(archive_path) as archive:
        names = archive.namelist()
        if MANIFEST_NAME not in names:
            raise ValueError(tr(
                "备份文件缺少清单，可能不是 OpenViking 个人版导出的备份",
                "Backup manifest is missing — this may not be an OpenViking Personal backup",
            ))
        try:
            manifest = json.loads(archive.read(MANIFEST_NAME).decode("utf-8"))
        except Exception as exc:
            raise ValueError(tr(f"备份清单损坏：{exc}", f"Corrupted backup manifest: {exc}")) from exc
        if manifest.get("format") != BACKUP_FORMAT:
            raise ValueError(tr(
                f"不支持的备份格式版本：{manifest.get('format')}",
                f"Unsupported backup format version: {manifest.get('format')}",
            ))
        unsafe = [n for n in names if not _is_safe_member(n)]
        if unsafe:
            raise ValueError(tr(f"备份包含不安全的路径：{unsafe[0]}", f"Backup contains an unsafe path: {unsafe[0]}"))
        if not any(n.startswith(DATA_PREFIX) and not n.endswith("/") for n in names):
            raise ValueError(tr("备份中没有数据文件", "No data files found in the backup"))
        bad_member = archive.testzip()
        if bad_member:
            raise ValueError(tr(f"备份文件已损坏（{bad_member}）", f"Backup archive is corrupted ({bad_member})"))
    return manifest


def restore_backup(archive_path: Path, workspace: Path, current_embedding: dict) -> dict:
    """用备份替换数据目录；原目录改名保留，失败时自动回滚。调用前应已停止服务。

    备份时的向量模型/维度与当前不同，则丢弃备份里的向量索引（needs_reindex=True），
    由调用方在服务启动后重建。
    """
    try:
        manifest = inspect_backup(archive_path)
    except ValueError as exc:
        return {"ok": False, "message": str(exc)}

    stamp = _timestamp()
    staging = workspace.with_name(f"{workspace.name}.restoring-{stamp}")
    previous = workspace.with_name(f"{workspace.name}.before-restore-{stamp}")
    try:
        staging.mkdir(parents=True)
        with zipfile.ZipFile(archive_path) as archive:
            for member in archive.namelist():
                if not member.startswith(DATA_PREFIX) or member.endswith("/"):
                    continue
                target = staging / member[len(DATA_PREFIX):]
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as source, open(target, "wb") as sink:
                    shutil.copyfileobj(source, sink)
    except Exception as exc:
        shutil.rmtree(staging, ignore_errors=True)
        return {"ok": False, "message": tr(
            f"解压备份失败：{type(exc).__name__}: {exc}",
            f"Failed to extract backup: {type(exc).__name__}: {exc}",
        )}

    needs_reindex = manifest.get("embedding") != current_embedding
    if needs_reindex:
        shutil.rmtree(staging / VECTOR_DIR_NAME, ignore_errors=True)

    moved_previous = False
    try:
        if workspace.exists():
            workspace.rename(previous)
            moved_previous = True
        staging.rename(workspace)
    except Exception as exc:
        if moved_previous and not workspace.exists():
            previous.rename(workspace)
        shutil.rmtree(staging, ignore_errors=True)
        return {"ok": False, "message": tr(
            f"替换数据目录失败，已回滚：{type(exc).__name__}: {exc}",
            f"Failed to replace data directory (rolled back): {type(exc).__name__}: {exc}",
        )}
    return {
        "ok": True,
        "needs_reindex": needs_reindex,
        "previous": str(previous) if moved_previous else "",
        "files": manifest.get("files", 0),
    }


# ---------- 向量索引 ----------

def archive_vector_index(workspace: Path) -> Optional[Path]:
    """把现有向量索引目录改名留档并返回新路径；没有索引时返回 None。调用前应已停止服务。"""
    index_dir = workspace / VECTOR_DIR_NAME
    if not index_dir.is_dir():
        return None
    archived = workspace / f"{VECTOR_DIR_NAME}.bak-{_timestamp()}"
    index_dir.rename(archived)
    return archived


def workspace_has_data(workspace: Path) -> bool:
    """数据目录里是否已有源数据（viking 目录非空），没有数据时换模型无需重建。"""
    source_dir = workspace / "viking"
    return source_dir.is_dir() and any(source_dir.iterdir())


class ReindexError(RuntimeError):
    pass


def count_vector_sources(workspace: Path) -> int:
    """按磁盘源文件估算要生成的向量条数（旧索引已清空时靠它得到总数）。"""
    total = 0
    for _, dir_names, file_names in os.walk(workspace / "viking"):
        dir_names[:] = [name for name in dir_names if name != SESSION_DIR_NAME]
        total += sum(1 for name in file_names
                     if not name.startswith(".") or name in DIRECTORY_SUMMARY_NAMES)
    return total


def estimate_vector_total(base_url: str, http_json: Callable[..., object], workspace: Path) -> int:
    """预计向量总条数：现有索引条数与磁盘估算取大者（换模型后索引为空，重建到一半时索引不全）。"""
    try:
        indexed = int(http_json(f"{base_url}/api/v1/debug/vector/count", timeout=10.0)["result"]["count"])
    except Exception:
        indexed = 0
    return max(indexed, count_vector_sources(workspace))


def count_embedded(base_url: str, http_json: Callable[..., object]) -> Optional[int]:
    """读取向量化队列自服务启动以来累计处理的条数；读不到返回 None。

    接口返回的是文本表格，形如「| Embedding | Pending | In Progress | Processed | ... |」。
    """
    try:
        table = http_json(f"{base_url}/api/v1/observer/queue", timeout=10.0)["result"]["status"]
        rows = [[cell.strip() for cell in line.strip("|").split("|")]
                for line in table.splitlines() if line.startswith("|")]
        processed_column = rows[0].index("Processed")
        for row in rows:
            if row[0] == EMBEDDING_QUEUE_NAME:
                return int(row[processed_column])
    except Exception:
        return None
    return None


def run_reindex(
    base_url: str,
    http_json: Callable[..., object],
    on_progress: Optional[Callable[[str], None]] = None,
    timeout: float = REINDEX_TIMEOUT_SECONDS,
    cancel_event: Optional[threading.Event] = None,
    stall_seconds: float = REINDEX_STALL_SECONDS,
    workspace: Optional[Path] = None,
    on_counts: Optional[Callable[[int, int], None]] = None,
) -> dict:
    """调用服务端重建全部向量索引并等待完成。http_json 即 server_manager.http_json。

    - 服务端已有重建任务（409，如重启后自动恢复）时不算失败，改为接管该任务继续等待；
    - cancel_event 被置位或任务长时间停在 queued 无进展时，停止死等并抛出 ReindexError；
    - 传入 workspace 时才估算总条数；on_counts(已向量化, 预计总数) 供界面画进度条，总数 0 表示未知。
    """
    def report(text: str) -> None:
        if on_progress:
            on_progress(text)

    report(tr("正在提交重建索引任务…", "Submitting reindex task..."))
    total = estimate_vector_total(base_url, http_json, workspace) if workspace else 0
    embedded_before = count_embedded(base_url, http_json)
    try:
        submitted = http_json(
            f"{base_url}/api/v1/content/reindex",
            method="POST",
            body={"uri": REINDEX_URI, "mode": "vectors_only", "force": True, "wait": False},
            timeout=30.0,
        )
        task_id = ((submitted or {}).get("result") or {}).get("task_id")
        if not task_id:
            raise ReindexError(tr(f"服务端没有返回任务号：{submitted}", f"Server did not return a task ID: {submitted}"))
    except urllib.error.HTTPError as exc:
        if exc.code != HTTP_CONFLICT:
            raise
        report(tr("后台已有重建索引任务正在执行，等待其完成…", "A reindex task is already running in the background; waiting for completion..."))
        total = 0  # 接管时不知道之前做了多少，只显示接管后的条数
        task_id = _find_active_reindex_task(base_url, http_json)
        if not task_id:
            return {"ok": True, "already_running": True, "message": tr(
                "后台已有重建索引任务正在执行，请稍后刷新状态查看结果",
                "A reindex task is already running in the background. Please refresh status later to check the result.",
            )}

    deadline = time.time() + timeout
    task_path = f"{base_url}/api/v1/tasks/{urllib.parse.quote(str(task_id))}"
    last_signature = None
    last_change_at = time.time()
    while time.time() < deadline:
        if cancel_event is not None and cancel_event.is_set():
            raise ReindexError(tr(
                "已取消等待重建索引（服务端任务可能仍在后台运行，可查看日志或停止服务后排查）",
                "Stopped waiting for reindex (the server task may still run in the background; check Logs or stop the service to troubleshoot).",
            ))
        task = ((http_json(task_path, timeout=10.0) or {}).get("result")) or {}
        status = str(task.get("status", ""))
        stage = str(task.get("stage") or "")
        if status in TERMINAL_TASK_STATUSES:
            if status != "completed":
                raise ReindexError(tr(
                    f"重建索引{status}：{task.get('error') or task.get('result') or ''}",
                    f"Reindex {status}: {task.get('error') or task.get('result') or ''}",
                ))
            return {"ok": True, "task_id": task_id, "result": task.get("result")}
        embedded = count_embedded(base_url, http_json)
        if embedded is None or embedded_before is None:
            report(tr(f"重建索引中（{status}）", f"Reindexing ({status})"))
        else:
            done = max(embedded - embedded_before, 0)
            if total:
                done = min(done, total)  # 队列里可能混有其他后台向量化任务
                report(tr(
                    f"重建索引中：已向量化 {done} / 预计 {total} 条",
                    f"Reindexing: {done} / ~{total} items embedded",
                ))
            else:
                report(tr(f"重建索引中：已向量化 {done} 条", f"Reindexing: {done} items embedded"))
            if on_counts:
                on_counts(done, total)
        signature = (status, stage, json.dumps(task.get("meta"), sort_keys=True, default=str), embedded)
        if signature != last_signature:
            last_signature, last_change_at = signature, time.time()
        elif stage == "queued" and time.time() - last_change_at > stall_seconds:
            raise ReindexError(tr(
                f"重建索引超过 {int(stall_seconds)} 秒没有任何进展，"
                "可能是向量模型接口异常或维度不匹配导致熔断，请查看日志，必要时停止服务后排查",
                f"Reindex made no progress for over {int(stall_seconds)}s. The embedding API may be failing or "
                "dimension mismatched; check Logs and stop the service if needed.",
            ))
        time.sleep(REINDEX_POLL_SECONDS)
    raise ReindexError(tr(
        "重建索引超时，服务端仍在后台处理，可稍后在管理界面查看任务状态",
        "Reindex timed out while still running on the server. Check Task Center in Studio later.",
    ))


def _find_active_reindex_task(base_url: str, http_json: Callable[..., object]) -> str:
    """查找服务端正在执行的重建索引任务号；找不到返回空字符串。"""
    try:
        listing = (http_json(f"{base_url}/api/v1/tasks?limit=50", timeout=10.0) or {}).get("result") or []
    except Exception:
        return ""
    items = listing.get("items", []) if isinstance(listing, dict) else listing
    for task in items:
        is_reindex = "reindex" in str(task.get("task_type", "")).lower()
        if is_reindex and str(task.get("status", "")) not in TERMINAL_TASK_STATUSES:
            return str(task.get("task_id") or "")
    return ""
