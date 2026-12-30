"""用真实的 3072 维向量，对比降维与 int8 量化后的近邻排序；不调模型接口，不输出记忆内容。

须用安装版自带的 Python 运行。打开索引时引擎可能写文件，所以只能传副本。

用法：python compare_quality.py <3072 维索引副本里的 context 目录>
"""
import sys

import numpy as np
from openviking.storage.vectordb.collection.local_collection import get_or_create_local_collection

FULL_DIMENSION = 3072  # 原始维度，作为对照基准
SHORT_DIMENSION = 1024  # 降维后的维度
TOP_K = 10  # 比较前几名
MAX_RECORDS = 100000  # 最多读取的向量条数


def load_vectors(path):
    """读出索引里全部记录的向量。"""
    collection = get_or_create_local_collection(path=path)
    found = collection.search_by_random("default", limit=MAX_RECORDS)
    items = collection.fetch_data([item.id for item in found.data]).items
    vectors = np.array([item.fields["vector"] for item in items], dtype=np.float64)
    collection.close()
    return vectors


def normalize(vectors):
    """归一化为单位向量。"""
    return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)


def to_int8(vectors):
    """模拟引擎的 int8 量化：分量乘 127 后取整（近似实现，非引擎原代码）。"""
    return np.clip(np.round(vectors * 127), -127, 127)


def neighbors(vectors):
    """每条向量当作一次查询，返回除自身外最相近的 TOP_K 条。"""
    scores = vectors @ vectors.T
    np.fill_diagonal(scores, -np.inf)
    return np.argsort(-scores, axis=1, kind="stable")[:, :TOP_K]


def main(path):
    vectors = load_vectors(path)
    if vectors.shape[1] != FULL_DIMENSION:
        sys.exit(f"需要 {FULL_DIMENSION} 维的索引，当前是 {vectors.shape[1]} 维")
    full = normalize(vectors)
    short = normalize(full[:, :SHORT_DIMENSION])  # 与线上一致：截断前 N 维后重新归一化
    truth = neighbors(full)
    print("样本数", len(full))
    candidates = [("3072+int8", to_int8(full)), ("1024 浮点", short), ("1024+int8", to_int8(short))]
    for name, candidate in candidates:
        found = neighbors(candidate)
        for k in (1, 5, TOP_K):
            overlap = np.mean([len(set(a[:k]) & set(b[:k])) / k for a, b in zip(truth, found)])
            print(f"{name} top{k} 重合率 {overlap:.1%}")
        first_in_top5 = np.mean([a[0] in b[:5] for a, b in zip(truth, found)])
        print(f"{name} 原第1名仍在前5 {first_in_top5:.1%}")


if __name__ == "__main__":
    main(sys.argv[1])
