"""计算便携运行时的内容指纹，安装包靠它判断升级时能否跳过运行时。

指纹只看内容：同样的内容重新打包，指纹保持不变。

用法（工程根目录）：
    build\\runtime\\python\\python.exe -s -B scripts\\runtime_fingerprint.py --runtime build\\runtime --output build\\dist\\runtime-id.txt
"""
from __future__ import annotations

import argparse
import hashlib
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# Python 字节码缓存目录，缺了会自动生成
CACHE_DIR = "__pycache__"
# 插件来源记录：带打包日期，程序运行时不读取
BUILD_RECORD = "plugins-source.json"
# 离线插件包：每次重建插件时，包内时间戳都会变
MARKETPLACE_ZIP = "marketplace.zip"
# 同时读取的文件数（杀毒软件扫描时，并行读取明显更快）
READ_WORKERS = 8


def file_digest(path: Path) -> str:
    """单个文件的内容摘要；离线插件包只看内部文件名和内容校验值。"""
    if path.name == MARKETPLACE_ZIP:
        with zipfile.ZipFile(path) as bundle:
            entries = sorted(f"{entry.filename}:{entry.file_size}:{entry.CRC}" for entry in bundle.infolist())
        return hashlib.sha256("\n".join(entries).encode("utf-8")).hexdigest()
    return hashlib.sha256(path.read_bytes()).hexdigest()


def runtime_fingerprint(runtime: Path) -> str:
    """整个运行时目录的指纹：任一文件增删、改名或改内容都会变化。"""
    files = {}
    for path in runtime.rglob("*"):
        name = path.relative_to(runtime).as_posix()
        is_cache = CACHE_DIR in name.split("/")
        if path.is_file() and not is_cache and name != BUILD_RECORD:
            files[name] = path
    names = sorted(files)
    with ThreadPoolExecutor(max_workers=READ_WORKERS) as pool:
        digests = pool.map(file_digest, (files[name] for name in names))
        total = hashlib.sha256()
        for name, digest in zip(names, digests):
            total.update(f"{name}\0{digest}\n".encode("utf-8"))
    return total.hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--runtime", required=True, help="便携运行时目录")
    parser.add_argument("--output", required=True, help="指纹写入的文件")
    args = parser.parse_args()

    fingerprint = runtime_fingerprint(Path(args.runtime).resolve())
    Path(args.output).write_text(fingerprint, encoding="ascii")
    print(f"运行时指纹：{fingerprint[:16]}…")


if __name__ == "__main__":
    main()
