"""压测向量引擎在不同向量条数、维度下的内存、磁盘和检索耗时。

须用安装版自带的 Python 运行。测试向量是随机生成的，只写输出目录。

用法：
  python bench_dimension.py build <条数> <维度> <输出目录> <模板索引目录>
  python bench_dimension.py query <维度> <输出目录>

模板索引目录：现有的 vectordb\\context，只读取其中的表结构和索引定义。
query 须在新进程里运行，内存增量才准确。
"""
import copy
import ctypes
import ctypes.wintypes as wintypes
import json
import os
import sys
import time

import numpy as np
from openviking.storage.vectordb.collection.local_collection import get_or_create_local_collection

# 每条记录的正文，UTF-8 约 2.4KB，接近真实记忆文件大小
CONTENT = "这是一条用于压测的记忆正文，记录用户偏好、项目背景与处理结论。" * 26
BATCH_SIZE = 500  # 每批写入条数
QUERY_COUNT = 50  # 检索耗时的采样次数
TOP_K = 10  # 每次检索返回条数


class ProcessMemoryCounters(ctypes.Structure):
    """Windows 的进程内存计数结构（PROCESS_MEMORY_COUNTERS_EX）。"""

    _fields_ = [("cb", wintypes.DWORD), ("page_fault_count", wintypes.DWORD)] + [
        (name, ctypes.c_size_t)
        for name in (
            "peak_working_set", "working_set", "quota_peak_paged", "quota_paged",
            "quota_peak_non_paged", "quota_non_paged", "page_file", "peak_page_file", "private",
        )
    ]


def memory_mb():
    """返回当前进程的工作集、私有内存及其峰值，单位 MB。"""
    counters = ProcessMemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    kernel32 = ctypes.windll.kernel32
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    kernel32.K32GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb)
    return {
        "working_set": counters.working_set / 2**20,
        "private": counters.private / 2**20,
        "peak_private": counters.peak_page_file / 2**20,
    }


def folder_mb(path):
    """返回目录内全部文件大小，单位 MB。"""
    total = sum(
        os.path.getsize(os.path.join(root, name))
        for root, _, names in os.walk(path)
        for name in names
    )
    return total / 2**20


def unit_vectors(generator, count, dimension):
    """生成归一化的随机向量。"""
    vectors = generator.standard_normal((count, dimension), dtype=np.float32)
    return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)


def load_schema(template_dir, dimension):
    """读取现有索引的表结构和索引定义，改成目标维度。"""
    with open(os.path.join(template_dir, "collection_meta.json"), encoding="utf-8") as file:
        collection_meta = json.load(file)
    # 这些字段由引擎创建时生成，带上会与新表冲突
    for key in ("FieldsCount", "FieldsDict", "Dimension", "PrimaryKey", "VectorKey", "SparseVectorKey"):
        collection_meta.pop(key, None)
    for field in collection_meta["Fields"]:
        field.pop("FieldID", None)
        if field["FieldType"] == "vector":
            field["Dim"] = dimension
    with open(os.path.join(template_dir, "index", "default", "index_meta.json"), encoding="utf-8") as file:
        index_meta = json.load(file)
    index_meta.pop("CollectionName", None)
    # 与线上一致：暴力检索、int8 量化、内积
    index_meta["VectorIndex"] = {"IndexType": "flat", "Distance": "ip", "Quant": "int8"}
    index_meta["ScalarIndex"] = [field["FieldName"] for field in index_meta["ScalarIndex"]]
    return collection_meta, index_meta


def build(count, dimension, output_dir, template_dir):
    """写入指定条数的测试记录，打印写入耗时和磁盘占用。"""
    collection_meta, index_meta = load_schema(template_dir, dimension)
    collection = get_or_create_local_collection(meta_data=copy.deepcopy(collection_meta), path=output_dir)
    collection.create_index("default", index_meta)
    generator = np.random.default_rng(1)
    started = time.time()
    for start in range(0, count, BATCH_SIZE):
        size = min(BATCH_SIZE, count - start)
        rows = []
        for number, vector in enumerate(unit_vectors(generator, size, dimension), start):
            rows.append({
                "id": f"{number:032x}",
                "uri": f"viking://user/default/memories/entities/bench/m{number}.md",
                "type": "file",
                "context_type": "memory",
                "vector": vector.tolist(),
                "created_at": "2026-12-01T00:00:00Z",
                "updated_at": "2026-12-01T00:00:00Z",
                "active_count": 0,
                "level": 2,
                "name": f"m{number}.md",
                "description": "",
                "tags": "",
                "abstract": CONTENT[:200],
                "content": CONTENT,
                "account_id": "default",
                "owner_user_id": "default",
            })
        collection.upsert_data(rows)
    collection.close()
    print(json.dumps({
        "build_seconds": time.time() - started,
        "disk_mb": folder_mb(output_dir),
        "index_mb": folder_mb(os.path.join(output_dir, "index")),
        "store_mb": folder_mb(os.path.join(output_dir, "store")),
    }))


def query(dimension, output_dir):
    """加载已建好的索引并检索，打印内存增量和耗时。"""
    baseline = memory_mb()  # 扣除 Python 和依赖库本身的占用
    started = time.time()
    collection = get_or_create_local_collection(path=output_dir)
    open_seconds = time.time() - started
    filters = {"op": "must", "field": "account_id", "conds": ["default"]}
    costs_ms, hit_count = [], 0
    for vector in unit_vectors(np.random.default_rng(2), QUERY_COUNT, dimension):
        started = time.perf_counter()
        result = collection.search_by_vector("default", vector.tolist(), limit=TOP_K, filters=filters)
        costs_ms.append((time.perf_counter() - started) * 1000)
        hit_count = len(result.data)
    after = memory_mb()
    print(json.dumps({
        "open_seconds": open_seconds,
        "hits": hit_count,
        "p50_ms": float(np.percentile(costs_ms, 50)),
        "p95_ms": float(np.percentile(costs_ms, 95)),
        "private_mb": after["private"] - baseline["private"],
        "working_set_mb": after["working_set"] - baseline["working_set"],
        "peak_private_mb": after["peak_private"],
    }))
    collection.close()


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode == "build":
        build(int(sys.argv[2]), int(sys.argv[3]), sys.argv[4], sys.argv[5])
    elif mode == "query":
        query(int(sys.argv[2]), sys.argv[3])
    else:
        sys.exit(__doc__)
