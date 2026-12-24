"""阶段2·阶段2 D2-3 S1：pending 词汇基础加载与原子保存。

S1 范围（按冻结设计 4b56fbc）：
- PendingWordStore.load(): 文件不存在返回空骨架；文件损坏/结构不合法明确抛 ReadingDataError；
- PendingWordStore.save(): 先完整校验再写同目录临时文件 + flush/fsync + os.replace；失败清理临时文件且原文件不变；
- 不同步实现来源收集、状态机、导出、failed_attempts 追加（留给 S2/S3）。

不修改 kb.py / training.py / 阶段1数据。
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
from pathlib import Path

import reading

DEFAULT_PENDING_PATH = Path(__file__).with_name("reading_pending_words.json")


class PendingStoreError(reading.ReadingDataError):
    """pending 词汇存储错误。"""


def empty_pending_data() -> dict:
    return {"schema_version": reading.READING_SCHEMA_VERSION, "words": {}}


def validate_pending_data(data: dict) -> None:
    """校验 reading_pending_words.json 顶层结构与每条完整记录。"""
    if not isinstance(data, dict):
        raise PendingStoreError("reading_pending_words.json 顶层必须是对象")
    version = data.get("schema_version")
    if isinstance(version, bool) or not isinstance(version, int) or version != reading.READING_SCHEMA_VERSION:
        raise PendingStoreError("reading_pending_words.json schema_version 必须是整数 1（排除 bool）")
    words = data.get("words")
    if not isinstance(words, dict):
        raise PendingStoreError("reading_pending_words.json.words 必须是对象")
    for key, rec in words.items():
        if not isinstance(key, str) or not key:
            raise PendingStoreError("pending 记录的键必须是非空字符串")
        if not isinstance(rec, dict):
            raise PendingStoreError(f"pending 记录 {key!r} 必须是对象")
        reading.validate_pending_record(rec)
        if key != rec.get("pending_id"):
            raise PendingStoreError(f"pending 记录键 {key!r} 与 pending_id {rec.get('pending_id')!r} 不一致")


class PendingWordStore:
    """pending 词汇文件的单写入者存储（进程内 RLock；跨进程按设计为单写入者约定）。"""

    def __init__(self, base_dir: str | Path | None = None, path: str | Path | None = None):
        if path is not None:
            self.path = Path(path)
        else:
            base = Path(base_dir) if base_dir is not None else Path(__file__).resolve().parent
            self.path = base / "reading_pending_words.json"
        self._lock = threading.RLock()

    def load(self) -> dict:
        with self._lock:
            if not self.path.exists():
                return empty_pending_data()
            try:
                raw = self.path.read_text(encoding="utf-8")
            except OSError as exc:
                raise PendingStoreError(f"无法读取 pending 文件：{exc}") from exc
            try:
                data = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise PendingStoreError(f"pending 文件损坏（非法 JSON）：{exc}") from exc
            validate_pending_data(data)
            return copy.deepcopy(data)

    def save(self, data: dict) -> None:
        with self._lock:
            validate_pending_data(data)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = None
            try:
                fd, tmp_name = tempfile.mkstemp(
                    dir=str(self.path.parent), prefix=self.path.name + ".", suffix=".tmp"
                )
                tmp_path = Path(tmp_name)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_path, self.path)
                tmp_path = None
                # 目录 fsync（POSIX 可用；Windows 下 O_DIRECTORY 不存在，尽量安全地忽略）
                try:
                    dir_fd = os.open(str(self.path.parent), os.O_RDONLY)
                    try:
                        os.fsync(dir_fd)
                    finally:
                        os.close(dir_fd)
                except OSError:
                    pass
            finally:
                if tmp_path is not None and tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass

    def save_records(self, words: dict) -> None:
        self.save({"schema_version": reading.READING_SCHEMA_VERSION, "words": words})