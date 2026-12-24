"""第二阶段 G：个性化基础（头像 / 主题 / 伙伴 / 星星）。

设计稿：PHASE2_G_DESIGN.md（v2，GPT 授权，固定 SHA f099cb79d769475d5bcfd7c052ba75bdd0524763）。

边界：
- 只新增本模块与 reading_profile.json；不改 kb.py、reading.py、reading_engine.py、
  reading_records.py、reading_llm.py、reading_explain.py 等冻结模块，只读调用它们；
- 全程零 LLM、零外部资源、零图片文件；
- profile 只存内置枚举 id 与时间戳，不存姓名、照片、家长口述等任何个人信息；
- 星星只读派生（按请求 child_id 统计 attempts.score），不入库、不新增持久化字段；
- 并发：模块级 RLock，GET 读取快照与 POST 的「读取—字段合并—校验—原子替换」在同一把锁内完成；
- profile 文件损坏时明确拒绝读写，绝不覆盖原文件。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import reading_records

PROFILE_SCHEMA_VERSION = 1
DEFAULT_CHILD_ID = reading_records.DEFAULT_CHILD_ID
CHILD_ID_RE = reading_records.CHILD_ID_RE

AVATAR_IDS: tuple[str, ...] = (
    "scholar_1", "scholar_2", "scholar_3", "scholar_4", "scholar_5", "scholar_6",
)
THEME_IDS: tuple[str, ...] = ("paper", "bamboo", "night")
COMPANION_IDS: tuple[str, ...] = ("owl", "fox", "panda")

AVATAR_LABELS = {
    "scholar_1": "小书生",
    "scholar_2": "小武将",
    "scholar_3": "小谋士",
    "scholar_4": "小画师",
    "scholar_5": "小乐师",
    "scholar_6": "小游侠",
}
THEME_LABELS = {"paper": "宣纸", "bamboo": "竹青", "night": "夜读"}
COMPANION_LABELS = {"owl": "猫头鹰", "fox": "小狐狸", "panda": "熊猫"}

DEFAULT_AVATAR_ID = "scholar_1"
DEFAULT_THEME_ID = "paper"
DEFAULT_COMPANION_ID = "owl"

FIELD_WHITELIST: tuple[str, ...] = ("avatar_id", "theme_id", "companion_id")
ALLOWED_VALUES: dict[str, tuple[str, ...]] = {
    "avatar_id": AVATAR_IDS,
    "theme_id": THEME_IDS,
    "companion_id": COMPANION_IDS,
}
BODY_WHITELIST = frozenset(("child_id",) + FIELD_WHITELIST)

STAR_RULE = "每答对 1 题得 1 颗星"

ERROR_MESSAGES = {
    "invalid_request": "这次设置有误，请重新选一次。",
    "profile_corrupt": "个性化设置文件已损坏，请联系家长处理。",
    "profile_write_failed": "个性化设置暂时无法保存，请稍后再试。",
    "records_corrupt": "学习记录暂时无法读取，请联系家长。",
}

_LOCK = threading.RLock()


class ProfileError(Exception):
    """个性化错误；status/code 供服务层直接映射为安全 HTTP 错误。"""

    def __init__(self, status: int, code: str, message_zh: str | None = None):
        super().__init__(code)
        self.status = int(status)
        self.code = code
        self.message_zh = message_zh or ERROR_MESSAGES.get(code, "这次设置有误，请重新选一次。")


def _now_iso() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def default_config() -> dict[str, str]:
    return {
        "avatar_id": DEFAULT_AVATAR_ID,
        "theme_id": DEFAULT_THEME_ID,
        "companion_id": DEFAULT_COMPANION_ID,
    }


def options() -> dict[str, list[dict[str, str]]]:
    """服务端权威白名单；前端只按 id 渲染内置模板，不接收任何 SVG/HTML 字符串。"""
    return {
        "avatars": [{"id": i, "label_zh": AVATAR_LABELS[i]} for i in AVATAR_IDS],
        "themes": [{"id": i, "label_zh": THEME_LABELS[i]} for i in THEME_IDS],
        "companions": [{"id": i, "label_zh": COMPANION_LABELS[i]} for i in COMPANION_IDS],
    }


def validate_child_id(child_id: Any) -> str:
    if not isinstance(child_id, str) or not CHILD_ID_RE.fullmatch(child_id):
        raise ProfileError(400, "invalid_request")
    return child_id


def validate_fields(body: dict) -> dict[str, str]:
    """只接受白名单字段；值必须是内置枚举字符串；至少给一个字段。"""
    if not isinstance(body, dict):
        raise ProfileError(400, "invalid_request")
    extra = set(body.keys()) - BODY_WHITELIST
    if extra:
        raise ProfileError(400, "invalid_request")
    out: dict[str, str] = {}
    for key in FIELD_WHITELIST:
        if key not in body:
            continue
        value = body[key]
        if not isinstance(value, str) or value not in ALLOWED_VALUES[key]:
            raise ProfileError(400, "invalid_request")
        out[key] = value
    if not out:
        raise ProfileError(400, "invalid_request")
    return out


class ProfileStore:
    """单文件 profile 存储；读写均经模块级 RLock，写入为临时文件 + os.replace。"""

    def __init__(self, path: str | os.PathLike[str]):
        self.path = Path(path)

    # -- 读（不创建、不修改任何文件） --------------------------------------
    def _read(self) -> dict:
        if not self.path.exists():
            return {"schema_version": PROFILE_SCHEMA_VERSION, "children": {}}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            raise ProfileError(500, "profile_corrupt") from None
        if not isinstance(data, dict):
            raise ProfileError(500, "profile_corrupt")
        if isinstance(data.get("schema_version"), bool) or data.get("schema_version") != PROFILE_SCHEMA_VERSION:
            raise ProfileError(500, "profile_corrupt")
        children = data.get("children")
        if not isinstance(children, dict):
            raise ProfileError(500, "profile_corrupt")
        for child_id, record in children.items():
            if not isinstance(child_id, str) or not CHILD_ID_RE.fullmatch(child_id):
                raise ProfileError(500, "profile_corrupt")
            if not isinstance(record, dict):
                raise ProfileError(500, "profile_corrupt")
            if set(record.keys()) - (set(FIELD_WHITELIST) | {"updated_at"}):
                raise ProfileError(500, "profile_corrupt")
            for key in FIELD_WHITELIST:
                value = record.get(key)
                if not isinstance(value, str) or value not in ALLOWED_VALUES[key]:
                    raise ProfileError(500, "profile_corrupt")
            if not isinstance(record.get("updated_at"), str):
                raise ProfileError(500, "profile_corrupt")
        return data

    def get_config(self, child_id: str) -> tuple[dict[str, str], str | None]:
        """返回 (配置, updated_at)；无记录时返回默认配置且不写文件。"""
        with _LOCK:
            data = self._read()
            record = data["children"].get(child_id)
            if record is None:
                return default_config(), None
            return {key: record[key] for key in FIELD_WHITELIST}, record["updated_at"]

    # -- 写（读—合并—校验—原子替换同锁） ----------------------------------
    def update(self, child_id: str, fields: dict[str, str]) -> tuple[dict[str, str], str]:
        with _LOCK:
            data = self._read()
            children = data["children"]
            record = children.get(child_id)
            base = default_config() if record is None else {key: record[key] for key in FIELD_WHITELIST}
            merged = {**base, **fields}
            updated_at = _now_iso()
            children[child_id] = {**merged, "updated_at": updated_at}
            self._atomic_write(data)
            return merged, updated_at

    def _atomic_write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = None
        tmp_name = None
        try:
            fd, tmp_name = tempfile.mkstemp(prefix=f".{self.path.name}.", suffix=".tmp",
                                            dir=str(self.path.parent))
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fp:
                fd = None
                json.dump(data, fp, ensure_ascii=False, indent=2)
                fp.write("\n")
                fp.flush()
                os.fsync(fp.fileno())
            os.replace(tmp_name, self.path)
            tmp_name = None
        except ProfileError:
            raise
        except Exception as exc:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if tmp_name is not None:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
            raise ProfileError(500, "profile_write_failed") from exc


def count_stars(record_store: reading_records.ReadingRecordStore, child_id: str) -> int:
    """只读派生：仅统计请求 child_id 的 attempts.score 之和。

    score 必须是非负整数且排除 bool；缺失或非法一律抛 records_corrupt，
    绝不静默忽略或按 0 计分。
    """
    try:
        records = record_store.list_attempts(child_id=child_id)
    except reading_records.ReadingRecordsError as err:
        raise ProfileError(500, "records_corrupt") from err
    total = 0
    for record in records:
        score = record.get("score")
        if isinstance(score, bool) or not isinstance(score, int) or score < 0:
            raise ProfileError(500, "records_corrupt")
        total += score
    return total


def build_view(store: ProfileStore, record_store: reading_records.ReadingRecordStore,
               child_id: str) -> dict:
    """GET 视图：配置回退与星星统计完全分离；stars 只来自请求 child_id。"""
    child_id = validate_child_id(child_id)
    config, updated_at = store.get_config(child_id)
    stars = count_stars(record_store, child_id)
    return {
        "child_id": child_id,
        **config,
        "updated_at": updated_at,
        "stars": stars,
        "star_rule": STAR_RULE,
        "options": options(),
    }


def update_view(store: ProfileStore, record_store: reading_records.ReadingRecordStore,
                body: dict) -> dict:
    """POST 视图：只创建/更新目标 child_id，不改变其他 child 的 profile。"""
    if not isinstance(body, dict):
        raise ProfileError(400, "invalid_request")
    child_id = validate_child_id(body.get("child_id", DEFAULT_CHILD_ID))
    fields = validate_fields(body)
    # 先做只读的星星统计：记录损坏时直接失败，不产生任何写入副作用
    stars = count_stars(record_store, child_id)
    config, updated_at = store.update(child_id, fields)
    return {
        "child_id": child_id,
        **config,
        "updated_at": updated_at,
        "stars": stars,
        "star_rule": STAR_RULE,
        "options": options(),
    }
