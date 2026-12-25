"""H2 认证模块（虚拟数据验证阶段实现）。

设计基线：PHASE2_H2_1_DESIGN.md v3（镜像固定 SHA f2f17ee91d05f314ec3cbdf0e306c38a2eccc174）。
范围：Mock 微信身份交换（code2session）、一次性配对码、OpenID→家庭绑定、短期会话令牌与撤销。
硬约束：
- 只用于虚拟数据环境；不访问真实微信接口、不使用真实 AppSecret、不使用真实登录凭证；
- 不修改任何冻结文件；不写儿童数据目录（本模块只写独立 auth 目录）；
- 配对码与令牌只存哈希，不存明文；日志只记事件名，不记任何敏感值。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

DEFAULT_FAMILY_ID = "family_default"
DEFAULT_CHILD_ID = "default"

PAIRING_TTL_SECONDS = 600
SESSION_TTL_SECONDS = 2 * 3600
PAIRING_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
PAIRING_CODE_GROUPS = 4
PAIRING_CODE_GROUP_LEN = 5
RATE_LIMIT_MAX_FAILS = 5
RATE_LIMIT_WINDOW_SECONDS = 600

OPENID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")

VIRTUAL_MARKER = "H_VIRTUAL_DATA_DIR"
REAL_DATA_FILES = ("progress.json", "practice_log.jsonl", "training_progress.json")


class AuthError(Exception):
    def __init__(self, status: int, code: str, message_zh: str):
        super().__init__(code)
        self.status = status
        self.code = code
        self.message_zh = message_zh


class VirtualDataError(Exception):
    pass


def guard_virtual_dir(path: str | Path) -> Path:
    """启动即检查：必须是带标记的虚拟数据目录，且不含第一阶段真实训练数据文件。"""
    p = Path(path)
    if not (p / VIRTUAL_MARKER).is_file():
        raise VirtualDataError(f"拒绝启动：{p} 缺少虚拟数据标记 {VIRTUAL_MARKER}")
    for name in REAL_DATA_FILES:
        if (p / name).exists():
            raise VirtualDataError(f"拒绝启动：{p} 含真实训练数据文件 {name}")
    return p


class MockWeChat:
    """本地 Mock 的 code2session：code 一次性消费，绝不访问真实微信接口。"""

    def __init__(self):
        self._codes: dict[str, str] = {}
        self._lock = threading.Lock()
        self.call_count = 0

    def register(self, code: str, openid: str) -> None:
        if not OPENID_RE.fullmatch(openid):
            raise ValueError("openid 形态不合法")
        with self._lock:
            self._codes[code] = openid

    def code2session(self, code: str) -> str:
        with self._lock:
            self.call_count += 1
            if not isinstance(code, str) or code not in self._codes:
                raise AuthError(401, "auth_invalid_code", "登录凭证无效，请重新登录。")
            return self._codes.pop(code)  # 单次消费，重用必然失败


class AuthService:
    def __init__(self, auth_dir: str | Path, *, wechat: MockWeChat | None = None,
                 now_fn=time.time, family_id: str = DEFAULT_FAMILY_ID,
                 child_id: str = DEFAULT_CHILD_ID):
        self.auth_dir = Path(auth_dir)
        self.auth_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.auth_dir / "h_auth_state.json"
        self._lock = threading.RLock()
        self.wechat = wechat or MockWeChat()
        self._now = now_fn
        self.family_id = family_id
        self.child_id = child_id
        self.log: list[str] = []  # 只记事件名，绝不记 code/openid/配对码/令牌
        self._state = self._load_or_init()

    # -- 存储 ----------------------------------------------------------
    def _load_or_init(self) -> dict:
        if self.path.is_file():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("schema") == 1:
                return data
        state = {
            "schema": 1,
            "pepper": secrets.token_hex(32),
            "pairing_codes": [],
            "bindings": [],
            "sessions": [],
            "rate": {},
        }
        self._save(state)
        return state

    def _save(self, state: dict | None = None) -> None:
        state = self._state if state is None else state
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        os.replace(tmp, self.path)

    def _hash(self, value: str) -> str:
        return hashlib.sha256((self._state["pepper"] + str(value)).encode("utf-8")).hexdigest()

    # -- 限速 ----------------------------------------------------------
    def _check_rate(self, source: str) -> None:
        now = self._now()
        rec = self._state["rate"].get(source)
        if rec and now - rec["window_start"] < RATE_LIMIT_WINDOW_SECONDS and rec["fails"] >= RATE_LIMIT_MAX_FAILS:
            raise AuthError(429, "auth_rate_limited", "操作过于频繁，请稍后再试。")

    def _record_fail(self, source: str) -> None:
        now = self._now()
        rec = self._state["rate"].get(source)
        if not rec or now - rec["window_start"] >= RATE_LIMIT_WINDOW_SECONDS:
            rec = {"fails": 0, "window_start": now}
            self._state["rate"][source] = rec
        rec["fails"] += 1

    def _reset_rate(self, source: str) -> None:
        self._state["rate"].pop(source, None)

    # -- 配对码 --------------------------------------------------------
    def issue_pairing_code(self) -> str:
        """生成一次性配对码；明文只在返回值出现一次，服务端只存哈希。"""
        with self._lock:
            code = "-".join(
                "".join(secrets.choice(PAIRING_CODE_ALPHABET) for _ in range(PAIRING_CODE_GROUP_LEN))
                for _ in range(PAIRING_CODE_GROUPS)
            )
            now = self._now()
            self._state["pairing_codes"].append({
                "code_hash": self._hash(code),
                "created_at": now,
                "expires_at": now + PAIRING_TTL_SECONDS,
                "used": False,
                "used_at": None,
                "bound_openid_hash": None,
                "family_id": None,
            })
            self._save()
            self.log.append("pairing_code_issued")
            return code

    def _find_code(self, pair_code: str) -> dict | None:
        h = self._hash(pair_code)
        for rec in self._state["pairing_codes"]:
            if rec["code_hash"] == h:
                return rec
        return None

    def _active_binding_for_family(self) -> dict | None:
        for b in self._state["bindings"]:
            if b["family_id"] == self.family_id and not b["revoked"]:
                return b
        return None

    def _active_binding(self, openid: str) -> dict | None:
        target = self._hash(openid)
        for b in self._state["bindings"]:
            if b["openid_hash"] == target and not b["revoked"]:
                return b
        return None

    # -- 会话 ----------------------------------------------------------
    def _issue_session(self, openid: str) -> dict:
        token = secrets.token_urlsafe(32)
        now = self._now()
        sess = {
            "token_hash": self._hash(token),
            "jti": secrets.token_hex(8),
            "openid_hash": self._hash(openid),
            "family_id": self.family_id,
            "issued_at": now,
            "expires_at": now + SESSION_TTL_SECONDS,
            "revoked_at": None,
        }
        self._state["sessions"].append(sess)
        return {"token": token, "expires_at": sess["expires_at"], "child_id": self.child_id}

    # -- 对外接口 ------------------------------------------------------
    def login(self, code: str, *, source: str = "anonymous") -> dict:
        with self._lock:
            openid = self.wechat.code2session(code)
            if self._active_binding(openid) is None:
                self.log.append("login_not_bound")
                raise AuthError(403, "auth_not_bound", "尚未绑定，请先完成配对。")
            result = self._issue_session(openid)
            self._save()
            self.log.append("login_ok")
            return result

    def pair(self, code: str, pair_code: str, *, source: str = "anonymous") -> dict:
        with self._lock:
            self._check_rate(source)
            openid = self.wechat.code2session(code)  # 必须是新的、未消费的 code
            now = self._now()
            rec = self._find_code(pair_code)
            if rec is None or rec["used"] or rec["expires_at"] <= now:
                self._record_fail(source)
                self._save()
                self.log.append("pair_failed")
                # 码不存在/已用/过期 一律同一错误码，不区分细节
                raise AuthError(403, "auth_pairing_failed", "配对失败，请重新获取配对码。")
            if self._active_binding_for_family() is not None:
                self._record_fail(source)
                self._save()
                self.log.append("pair_conflict")
                # 单家庭单 OpenID：不得静默顶替，必须家长先解除绑定
                raise AuthError(403, "auth_family_already_bound", "该家庭已绑定，请先由家长解除绑定。")
            rec["used"] = True
            rec["used_at"] = now
            rec["bound_openid_hash"] = self._hash(openid)
            rec["family_id"] = self.family_id
            self._state["bindings"].append({
                "openid_hash": self._hash(openid),
                "family_id": self.family_id,
                "bound_at": now,
                "revoked": False,
                "revoked_at": None,
            })
            result = self._issue_session(openid)
            self._reset_rate(source)
            self._save()
            self.log.append("pair_ok")
            return result

    def verify(self, token: str) -> dict:
        with self._lock:
            if not isinstance(token, str) or not token:
                raise AuthError(401, "auth_required", "请先登录。")
            h = self._hash(token)
            sess = next((s for s in self._state["sessions"] if s["token_hash"] == h), None)
            if sess is None:
                raise AuthError(401, "auth_invalid_token", "登录状态无效，请重新登录。")
            if sess["revoked_at"] is not None:
                raise AuthError(401, "auth_token_revoked", "登录状态已失效，请重新登录。")
            if sess["expires_at"] <= self._now():
                raise AuthError(401, "auth_token_expired", "登录状态已过期，请重新登录。")
            return {"jti": sess["jti"], "family_id": sess["family_id"], "child_id": self.child_id}

    def revoke_openid(self, openid: str) -> dict:
        with self._lock:
            now = self._now()
            target = self._hash(openid)
            bindings = 0
            sessions = 0
            for b in self._state["bindings"]:
                if b["openid_hash"] == target and not b["revoked"]:
                    b["revoked"] = True
                    b["revoked_at"] = now
                    bindings += 1
            for s in self._state["sessions"]:
                if s["openid_hash"] == target and s["revoked_at"] is None:
                    s["revoked_at"] = now
                    sessions += 1
            self._save()
            self.log.append("revoke_openid")
            return {"bindings_revoked": bindings, "sessions_revoked": sessions}

    def clear_all(self) -> dict:
        """虚拟数据阶段的一键清空（仅 auth 状态）；数据文件由调用方清理。"""
        with self._lock:
            now = self._now()
            sessions = 0
            for s in self._state["sessions"]:
                if s["revoked_at"] is None:
                    s["revoked_at"] = now
                    sessions += 1
            for b in self._state["bindings"]:
                if not b["revoked"]:
                    b["revoked"] = True
                    b["revoked_at"] = now
            self._state["pairing_codes"] = []
            self._state["rate"] = {}
            self._save()
            self.log.append("clear_all")
            return {"sessions_revoked": sessions}

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "pairing_codes": len(self._state["pairing_codes"]),
                "bindings": [dict(b) for b in self._state["bindings"]],
                "sessions": [dict(s) for s in self._state["sessions"]],
            }
