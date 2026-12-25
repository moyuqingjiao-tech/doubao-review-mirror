"""D2-5-2：阅读最小前端本地 HTTP 服务（薄适配层）。

- 只监听 127.0.0.1，不开放局域网；
- 生成只调用现有 ReadingEngine.generate_story()，不复制/改写知识边界、重写、发布规则；
- 前端不能直接读取磁盘 JSON，不能接触 API Key 或直接调用 LLM；
- GET 故事公开视图隐藏 correct_option / evidence / check_report / attempt_records；
- D2-5-3 起答题结果持久化到 reading_progress.json 的 children.<child_id>.attempts（由 reading_records.py 管理），
  新增历史列表与单条记录查询 API；幂等记录跨服务重启有效，重启后仍可恢复原始结果。
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

import kb
import reading
import reading_diagnosis
import reading_engine as eng
import reading_explain
import reading_import
import reading_listening
import reading_llm
import reading_pending
import reading_profile
import reading_records
import reading_report

HERE = Path(__file__).resolve().parent
FRONTEND_DIR = HERE / "frontend"
DEFAULT_FIXTURE = HERE / "reading_fake_fixture.json"
DEFAULT_LLM_CONFIG = HERE / "reading_llm_config.json"

MAX_BODY_BYTES = 64 * 1024
HOST = "127.0.0.1"
MODE_FAKE = "fake"
MODE_LIVE = "live"

SCENE_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")
STORY_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
ATTEMPT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
CHILD_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
VERSION_RE = re.compile(r"^[1-9][0-9]*$")

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
}
ERROR_MESSAGES = {
    "invalid_scene": "没有这个故事情节，请换一个情节。",
    "invalid_request": "请求有误，请重新选择情节。",
    "invalid_answers": "请把三道题都选好再提交。",
    "invalid_attempt_id": "提交编号无效，请刷新页面后重试。",
    "attempt_conflict": "这次提交和之前的提交不一致，请重新作答。",
    "attempt_not_found": "没有找到这次答题记录，请回到小书房重新查看。",
    "records_corrupt": "学习记录暂时无法读取，请联系家长。",
    "records_write_failed": "学习记录暂时无法保存，请稍后再试。",
    "story_not_found": "没有找到这篇故事，请回到首页重新选择。",
    "llm_not_configured": "AI 生成功能还没有配置好，请联系家长。",
    "generation_unavailable": "生成服务暂时不可用，本次没有生成故事，请稍后再试。",
    "generation_rejected": "这次生成没有通过知识边界检查，没有发布故事，请重试或换一个情节。",
    "payload_too_large": "请求内容过大。",
    "invalid_json": "请求格式不是合法 JSON。",
    "explain_failed": "讲解暂时失败，可以再试一次。",
    "explain_unavailable": "讲解服务暂时不可用，可以稍后再试。",
    "explain_cache_corrupt": "讲解缓存文件已损坏，请联系家长处理。",
    "profile_corrupt": "个性化设置文件已损坏，请联系家长处理。",
    "profile_write_failed": "个性化设置暂时无法保存，请稍后再试。",
    "import_not_found": "没有找到这份导入资料，请重新导入。",
    "item_not_found": "没有找到这一条草稿，请刷新后重试。",
    "import_corrupt": "导入资料文件已损坏，请联系家长处理。",
    "import_write_failed": "导入资料暂时无法保存，请稍后再试。",
    "import_too_large": "导入内容过大，请分批导入。",
    "unsupported_format": "只支持纯文本或 CSV 资料。",
    "import_state_conflict": "这条草稿已经审核过，不能再改判。",
    "listening_question_not_found": "这道题已经不能用了，请换一道新题。",
    "listening_already_answered": "这道题已经作答过了，请换一道新题。",
    "listening_invalid_request": "请求有误，请重新取一道听力题。",
    "listening_data_corrupt": "训练数据暂时无法读取，请联系家长处理。",
    "listening_write_failed": "训练记录暂时无法保存，请稍后再试。",
    "listening_unavailable": "听力训练暂时不可用，请稍后再试。",
    "diagnosis_invalid_request": "请求有误，请重新打开诊断页。",
    "diagnosis_data_corrupt": "训练数据暂时无法读取，请联系家长处理。",
    "diagnosis_unavailable": "诊断暂时不可用，请稍后再试。",
    "remedy_invalid_request": "请求有误，请重新选一个词。",
    "remedy_not_weak_word": "这个词现在不需要重练，请换一个词。",
    "remedy_word_not_trainable": "这个词现在还不能训练，请换一个词。",
    "remedy_question_not_found": "这道题已经不能用了，请重新取题。",
    "remedy_question_unavailable": "这个词暂时出不了题，请换一个词。",
    "remedy_already_answered": "这道题已经作答过了，请重新取题。",
    "remedy_attempt_conflict": "这次提交和之前的提交不一致，请重新取题。",
    "remedy_limit_reached": "今天的补弱已经练完了，明天再来吧。",
    "remedy_data_corrupt": "训练数据暂时无法读取，请联系家长处理。",
    "remedy_write_failed": "训练记录暂时无法保存，请稍后再试。",
    "not_found": "没有找到这个接口。",
    "internal_error": "服务暂时出错，本次没有生成故事。",
}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message_zh: str | None = None):
        super().__init__(code)
        self.status = int(status)
        self.code = code
        self.message_zh = message_zh or ERROR_MESSAGES.get(code, "请求失败")


class _LazyExplainProvider:
    """仅在讲解确实需要 LLM 时才初始化真实 Provider。

    本地完整命中、缓存命中、非法请求校验都不需要模型配置与密钥；
    只有真正要调模型时才读取配置、解析密钥并构造 Provider。
    """

    def __init__(self, handler):
        self._handler = handler
        self._provider = None
        self._lock = threading.Lock()

    def generate(self, prompt: str, attempt: int = 0) -> str:
        if self._provider is None:
            with self._lock:
                if self._provider is None:
                    self._provider = self._handler._build_explain_provider()
        return self._provider.generate(prompt, attempt)


def _now_iso() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def _read_stories(path: Path) -> dict:
    if not path.exists():
        return {"schema_version": reading.READING_SCHEMA_VERSION, "stories": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ApiError(500, "internal_error") from exc
    if not isinstance(data, dict) or not isinstance(data.get("stories"), dict):
        raise ApiError(500, "internal_error")
    return data


def _story_key(story: dict) -> str:
    return f"{story.get('story_id')}#v{story.get('version')}"


def public_scene_list(glossary: dict) -> list[dict]:
    out = []
    for scene_id, scene in glossary.get("scenes", {}).items():
        characters = [
            {"canonical": c.get("canonical"), "zh": c.get("zh")}
            for c in scene.get("characters", [])
            if isinstance(c, dict)
        ]
        places = [
            {"canonical": p.get("canonical"), "zh": p.get("zh")}
            for p in scene.get("places", [])
            if isinstance(p, dict)
        ]
        out.append({
            "scene_id": scene_id,
            "title_zh": scene.get("title_zh", scene_id),
            "characters": characters,
            "places": places,
        })
    return out


def public_story(story: dict) -> dict:
    """故事公开视图：隐藏 correct_option / evidence / check_report / attempt_count。"""
    questions = []
    for q in story.get("questions", []):
        if not isinstance(q, dict):
            continue
        questions.append({
            "question_id": q.get("question_id"),
            "question": q.get("question"),
            "options": list(q.get("options") or []),
        })
    new_words = []
    for nw in story.get("new_words", []):
        if isinstance(nw, dict):
            new_words.append({
                "word": nw.get("word"),
                "meaning": nw.get("meaning"),
                "count": nw.get("count"),
            })
    return {
        "story_id": story.get("story_id"),
        "version": story.get("version"),
        "story_key": _story_key(story),
        "scene_id": story.get("scene_id"),
        "title": story.get("title"),
        "text": story.get("text"),
        "word_count": story.get("word_count"),
        "new_words": new_words,
        "questions": questions,
    }


def story_summary(story: dict) -> dict:
    return {
        "story_id": story.get("story_id"),
        "version": story.get("version"),
        "story_key": _story_key(story),
        "scene_id": story.get("scene_id"),
        "title": story.get("title"),
        "word_count": story.get("word_count"),
        "created_at": story.get("created_at"),
    }


def _question_map(story: dict) -> dict[str, dict]:
    out = {}
    for q in story.get("questions", []):
        if isinstance(q, dict) and isinstance(q.get("question_id"), str):
            out[q["question_id"]] = q
    return out


def attempt_view(record: dict, story: dict) -> dict:
    """把持久化记录与对应故事版本组合为结果视图；不重新判分、不重生成故事。"""
    if not isinstance(record, dict):
        raise ApiError(500, "records_corrupt")
    qmap = _question_map(story)
    raw_answers = record.get("answers")
    if not isinstance(raw_answers, list):
        raise ApiError(500, "records_corrupt")
    answers = []
    for item in raw_answers:
        if not isinstance(item, dict) or not isinstance(item.get("question_id"), str) or not isinstance(item.get("selected_option"), str):
            raise ApiError(500, "records_corrupt")
        answers.append({"question_id": item["question_id"], "selected_option": item["selected_option"]})
    raw_results = record.get("results")
    if not isinstance(raw_results, list):
        raise ApiError(500, "records_corrupt")
    results = []
    for item in raw_results:
        if not isinstance(item, dict):
            raise ApiError(500, "records_corrupt")
        qid = item.get("question_id")
        q = qmap.get(qid)
        if q is None:
            raise ApiError(500, "records_corrupt")
        results.append({
            "question_id": qid,
            "question": q.get("question"),
            "selected_option": item.get("selected_option"),
            "correct_option": item.get("correct_option"),
            "is_correct": item.get("is_correct"),
            "evidence": item.get("evidence"),
        })
    return {
        "attempt_id": record.get("attempt_id"),
        "child_id": record.get("child_id", reading_records.DEFAULT_CHILD_ID),
        "story_key": record.get("story_key") or _story_key(story),
        "story_id": record.get("story_id"),
        "story_version": record.get("story_version"),
        "scene_id": record.get("scene_id") or story.get("scene_id"),
        "story_title": record.get("story_title") or story.get("title"),
        "submitted_at": record.get("submitted_at"),
        "score": record.get("score"),
        "total": record.get("total"),
        "answers": answers,
        "results": results,
    }


def history_summary(record: dict) -> dict:
    if not isinstance(record, dict):
        raise ApiError(500, "records_corrupt")
    return {
        "attempt_id": record.get("attempt_id"),
        "story_id": record.get("story_id"),
        "story_version": record.get("story_version"),
        "story_key": record.get("story_key"),
        "scene_id": record.get("scene_id"),
        "story_title": record.get("story_title"),
        "score": record.get("score"),
        "total": record.get("total"),
        "submitted_at": record.get("submitted_at"),
    }


def _parse_child_id(query: str) -> str:
    child_id = reading_records.DEFAULT_CHILD_ID
    for part in query.split("&") if query else []:
        if not part:
            continue
        key, _, value = part.partition("=")
        if key == "child_id":
            child_id = unquote(value)
    if not CHILD_ID_RE.fullmatch(child_id):
        raise ApiError(400, "invalid_request")
    return child_id


def _map_records_error(err: reading_records.ReadingRecordsError) -> ApiError:
    if err.code == "attempt_conflict":
        return ApiError(409, "attempt_conflict")
    if err.code == "invalid_child_id":
        return ApiError(400, "invalid_request")
    if err.code == "records_write_failed":
        return ApiError(500, "records_write_failed")
    return ApiError(500, "records_corrupt")


def latest_stories(data: dict) -> list[dict]:
    """同一 story_id 按数值 version 取最大版本；再按 created_at 倒序展示。"""
    latest: dict[str, dict] = {}
    for story in data.get("stories", {}).values():
        if not isinstance(story, dict):
            continue
        sid = story.get("story_id")
        ver = story.get("version")
        if not isinstance(sid, str) or isinstance(ver, bool) or not isinstance(ver, int):
            continue
        cur = latest.get(sid)
        if cur is None or ver > cur["version"]:
            latest[sid] = story
    items = sorted(latest.values(), key=lambda s: (str(s.get("created_at") or ""), str(s.get("story_id") or "")), reverse=True)
    return [story_summary(s) for s in items]


def find_story(data: dict, story_id: str, version: str | None) -> dict:
    matches = []
    for story in data.get("stories", {}).values():
        if isinstance(story, dict) and story.get("story_id") == story_id:
            ver = story.get("version")
            if not isinstance(ver, bool) and isinstance(ver, int):
                matches.append(story)
    if not matches:
        raise ApiError(404, "story_not_found")
    if version is None or version == "latest":
        return max(matches, key=lambda s: s["version"])
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        raise ApiError(400, "invalid_request")
    target = int(version)
    for story in matches:
        if story.get("version") == target:
            return story
    raise ApiError(404, "story_not_found")


def _load_fake_fixture(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ApiError(500, "internal_error") from exc
    if not isinstance(data, dict) or not isinstance(data.get("scenes"), dict):
        raise ApiError(500, "internal_error")
    return data["scenes"]


def _classify_failure(records: list[dict]) -> ApiError:
    config_codes = {
        "missing_api_key", "llm_disabled", "invalid_config",
        "config_read_error", "config_parse_error",
    }
    for rec in records:
        for err in rec.get("errors", []) if isinstance(rec, dict) else []:
            if isinstance(err, dict) and str(err.get("error_code") or "") in config_codes:
                return ApiError(503, "llm_not_configured")
    for rec in records:
        for err in rec.get("errors", []) if isinstance(rec, dict) else []:
            if isinstance(err, dict) and err.get("kind") in {"llm_transport", "llm_request"}:
                return ApiError(502, "generation_unavailable")
    return ApiError(422, "generation_rejected")


class ReadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address, handler, *, data_dir: Path, mode: str,
                 fixture_path: Path | None = None, llm_config_path: Path | None = None,
                 frontend_dir: Path | None = None):
        self.data_dir = Path(data_dir)
        self.mode = mode
        self.fixture_path = Path(fixture_path) if fixture_path is not None else DEFAULT_FIXTURE
        self.llm_config_path = Path(llm_config_path) if llm_config_path is not None else self.data_dir / "reading_llm_config.json"
        self.frontend_dir = Path(frontend_dir) if frontend_dir is not None else FRONTEND_DIR
        self.generate_lock = threading.Lock()
        self.answer_lock = threading.RLock()
        # 第二阶段 C：听力训练专用锁（覆盖共享 progress 文件的完整读改写，不按 child 分锁）
        self.listening_lock = threading.RLock()
        # 听力服务惰性创建：启动时不触碰第一阶段训练数据
        self.listening_service = None
        # 第二阶段 E：诊断与补弱复用同一把 listening_lock（不新建、不改名），服务同样惰性创建
        self.diagnosis_service = None
        self.record_store = reading_records.ReadingRecordStore(self.data_dir / "reading_progress.json")
        self.profile_store = reading_profile.ProfileStore(self.data_dir / "reading_profile.json")
        self.import_store = reading_import.ImportStore(self.data_dir / "reading_imports.json")
        super().__init__(address, handler)


class ReadingHandler(BaseHTTPRequestHandler):
    server: ReadingHTTPServer

    def log_message(self, fmt, *args):  # 简洁日志，不记录请求体/头/密钥
        path = self.path.split("?", 1)[0]
        sys.stderr.write(f"[reading_server] {self.command} {path} {args[1] if len(args) > 1 else ''}\n")

    # -- helpers ---------------------------------------------------------
    def _send_bytes(self, status: int, data: bytes, content_type: str, *, cache: str = "no-store"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_json(self, status: int, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def _send_api_error(self, err: ApiError):
        self._send_json(err.status, {
            "ok": False,
            "error": {"code": err.code, "message_zh": err.message_zh},
        })

    def _read_json_body(self) -> dict:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            raise ApiError(400, "invalid_request")
        try:
            length = int(raw_len)
        except (TypeError, ValueError):
            raise ApiError(400, "invalid_request")
        if length < 0 or length > MAX_BODY_BYTES:
            raise ApiError(413, "payload_too_large")
        if length == 0:
            raise ApiError(400, "invalid_json")
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ApiError(400, "invalid_request")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ApiError(400, "invalid_json")
        if not isinstance(data, dict):
            raise ApiError(400, "invalid_request")
        return data

    # -- routes ----------------------------------------------------------
    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _dispatch(self, method: str):
        parsed = urlsplit(self.path)
        path = parsed.path
        try:
            if path.startswith("/api/reading"):
                self._response_status = 200
                if method == "GET":
                    payload = self._handle_api_get(path, parsed.query)
                elif method == "POST":
                    payload = self._handle_api_post(path, parsed.query)
                else:
                    raise ApiError(405, "invalid_request")
                self._send_json(getattr(self, "_response_status", 200), payload)
            else:
                if method != "GET":
                    raise ApiError(405, "invalid_request")
                self._serve_static(path)
        except ApiError as err:
            if path.startswith("/api/reading"):
                self._send_api_error(err)
            else:
                self._send_bytes(err.status, b"Not Found\n", "text/plain; charset=utf-8")
        except reading_records.ReadingRecordsError as err:
            if path.startswith("/api/reading"):
                self._send_api_error(_map_records_error(err))
            else:
                self._send_bytes(500, b"Internal Server Error\n", "text/plain; charset=utf-8")
        except Exception:
            # 不向前端/日志泄漏堆栈、密钥或原始模型响应
            if path.startswith("/api/reading"):
                self._send_api_error(ApiError(500, "internal_error"))
            else:
                self._send_bytes(500, b"Internal Server Error\n", "text/plain; charset=utf-8")

    def _handle_api_get(self, path: str, query: str) -> dict:
        glossary = reading.load_scene_glossary()
        if path == "/api/reading/scenes":
            return {"ok": True, "mode": self.server.mode, "scenes": public_scene_list(glossary)}
        if path == "/api/reading/stories":
            data = _read_stories(self.server.data_dir / "reading_stories.json")
            return {"ok": True, "stories": latest_stories(data)}
        if path == "/api/reading/history":
            child_id = _parse_child_id(query)
            records = self.server.record_store.list_attempts(child_id=child_id)
            attempts = [history_summary(r) for r in records]
            attempts.sort(
                key=lambda a: (str(a.get("submitted_at") or ""), str(a.get("attempt_id") or "")),
                reverse=True,
            )
            return {"ok": True, "mode": self.server.mode, "child_id": child_id, "attempts": attempts}
        if path == "/api/reading/profile":
            return self._handle_profile_get(query)
        if path == "/api/reading/report":
            return self._handle_report_get(query)
        if path == "/api/reading/imports":
            return self._handle_imports_list(query)
        if path.startswith("/api/reading/imports/"):
            raw_iid = path[len("/api/reading/imports/"):]
            if not raw_iid or "/" in raw_iid or "\\" in raw_iid:
                raise ApiError(400, "invalid_request")
            return self._handle_import_get(unquote(raw_iid), query)
        if path.startswith("/api/reading/attempts/"):
            raw_aid = path[len("/api/reading/attempts/"):]
            if not raw_aid or "/" in raw_aid or "\\" in raw_aid:
                raise ApiError(400, "invalid_request")
            attempt_id = unquote(raw_aid)
            if not ATTEMPT_ID_RE.fullmatch(attempt_id):
                raise ApiError(400, "invalid_attempt_id")
            child_id = _parse_child_id(query)
            record = self.server.record_store.get_attempt(attempt_id, child_id=child_id)
            if record is None:
                raise ApiError(404, "attempt_not_found")
            data = _read_stories(self.server.data_dir / "reading_stories.json")
            story_key = record.get("story_key") or f"{record.get('story_id')}#v{record.get('story_version')}"
            story = data.get("stories", {}).get(story_key)
            if not isinstance(story, dict):
                raise ApiError(404, "story_not_found")
            try:
                reading.validate_story_structure(story)
            except Exception:
                raise ApiError(500, "internal_error")
            return {
                "ok": True,
                "mode": self.server.mode,
                "child_id": child_id,
                "attempt": attempt_view(record, story),
                "story": public_story(story),
            }
        if path.startswith("/api/reading/stories/"):
            raw_sid = path[len("/api/reading/stories/"):]
            if not raw_sid or "/" in raw_sid or "\\" in raw_sid:
                raise ApiError(400, "invalid_request")
            story_id = unquote(raw_sid)
            if not STORY_ID_RE.fullmatch(story_id):
                raise ApiError(400, "invalid_request")
            version = None
            if query:
                for part in query.split("&"):
                    if part.startswith("version="):
                        version = unquote(part[len("version="):])
                        break
            data = _read_stories(self.server.data_dir / "reading_stories.json")
            story = find_story(data, story_id, version)
            return {"ok": True, "story": public_story(story)}
        if path == "/api/reading/diagnosis":
            return self._handle_diagnosis_get(query)
        raise ApiError(404, "not_found")

    def _handle_api_post(self, path: str, query: str = "") -> dict:
        if path == "/api/reading/generate":
            return self._handle_generate()
        if path == "/api/reading/answers":
            return self._handle_answers()
        if path == "/api/reading/explain/word":
            return self._handle_explain_word()
        if path == "/api/reading/explain/sentence":
            return self._handle_explain_sentence()
        if path == "/api/reading/profile":
            return self._handle_profile_post()
        if path == "/api/reading/imports":
            return self._handle_import_create()
        if path == "/api/reading/listening/next":
            return self._handle_listening_next(query)
        if path == "/api/reading/listening/answer":
            return self._handle_listening_answer(query)
        if path == "/api/reading/remedy/next":
            return self._handle_remedy_next(query)
        if path == "/api/reading/remedy/answer":
            return self._handle_remedy_answer(query)
        if path.startswith("/api/reading/imports/"):
            rest = path[len("/api/reading/imports/"):]
            if "\\" in rest:
                raise ApiError(400, "invalid_request")
            parts = rest.split("/")
            if len(parts) == 2 and parts[1] == "export" and parts[0]:
                return self._handle_import_export(unquote(parts[0]), query)
            if len(parts) == 4 and parts[1] == "items" and parts[3] == "review" and parts[0] and parts[2]:
                return self._handle_import_review(unquote(parts[0]), unquote(parts[2]), query)
            raise ApiError(404, "not_found")
        raise ApiError(404, "not_found")

    # -- 第二阶段 F：学习报告（纯读派生，只新增一个 GET 分支） --------------

    def _handle_report_get(self, query: str) -> dict:
        child_id = _parse_child_id(query)
        try:
            days = reading_report.parse_days(query)
            report = reading_report.build_report(
                record_store=self.server.record_store,
                profile_store=self.server.profile_store,
                stories_path=self.server.data_dir / "reading_stories.json",
                explain_cache_path=self.server.data_dir / "reading_explain_cache.json",
                child_id=child_id,
                days=days,
            )
        except reading_report.ReportError as err:
            raise ApiError(err.status, err.code, err.message_zh)
        except reading_profile.ProfileError as err:
            raise ApiError(err.status, err.code, err.message_zh)
        return {"ok": True, "mode": self.server.mode, **report}

    # -- 第二阶段 A1：家长资料导入（只新增导入相关路由） --------------------

    def _map_import_error(self, err: reading_import.ReadingImportError) -> ApiError:
        return ApiError(err.status, err.code)

    def _import_child_id(self, query: str, body: dict | None = None) -> str:
        child_id = _parse_child_id(query)
        if isinstance(body, dict) and "child_id" in body and body.get("child_id") != child_id:
            raise ApiError(400, "invalid_request")
        return child_id

    def _handle_imports_list(self, query: str) -> dict:
        child_id = _parse_child_id(query)
        try:
            imports = self.server.import_store.list_imports(child_id)
        except reading_import.ReadingImportError as err:
            raise self._map_import_error(err) from None
        return {"ok": True, "mode": self.server.mode, "child_id": child_id, "imports": imports}

    def _handle_import_get(self, import_id: str, query: str) -> dict:
        child_id = _parse_child_id(query)
        try:
            record = self.server.import_store.get_import(child_id, import_id)
        except reading_import.ReadingImportError as err:
            raise self._map_import_error(err) from None
        if record is None:
            raise ApiError(404, "import_not_found")
        return {"ok": True, "mode": self.server.mode, "child_id": child_id, "import": record}

    def _handle_import_create(self) -> dict:
        body = self._read_json_body()
        child_id = body.get("child_id", reading_records.DEFAULT_CHILD_ID)
        try:
            record, created = self.server.import_store.create_import(
                child_id,
                body.get("filename"),
                body.get("content"),
                body.get("format"),
            )
        except reading_import.ReadingImportError as err:
            raise self._map_import_error(err) from None
        self._response_status = 201 if created else 200
        return {
            "ok": True,
            "mode": self.server.mode,
            "child_id": record["child_id"],
            "import_id": record["import_id"],
            "created": created,
            "stats": record["stats"],
            "item_count": len(record["items"]),
        }

    def _handle_import_review(self, import_id: str, item_id: str, query: str) -> dict:
        body = self._read_json_body()
        child_id = self._import_child_id(query, body)
        try:
            item = self.server.import_store.review_item(
                child_id,
                import_id,
                item_id,
                body.get("decision"),
                body.get("note"),
            )
        except reading_import.ReadingImportError as err:
            raise self._map_import_error(err) from None
        return {
            "ok": True,
            "mode": self.server.mode,
            "child_id": child_id,
            "import_id": import_id,
            "item_id": item_id,
            "status": item["status"],
            "reviewed_at": item["reviewed_at"],
        }

    def _handle_import_export(self, import_id: str, query: str) -> dict:
        body = self._read_json_body()
        child_id = self._import_child_id(query, body)
        try:
            record = self.server.import_store.get_import(child_id, import_id)
        except reading_import.ReadingImportError as err:
            raise self._map_import_error(err) from None
        if record is None:
            raise ApiError(404, "import_not_found")
        try:
            result = self.server.import_store.export_candidates(child_id)
        except reading_import.ReadingImportError as err:
            raise self._map_import_error(err) from None
        return {
            "ok": True,
            "mode": self.server.mode,
            "child_id": child_id,
            "import_id": import_id,
            "export_path": result["export_path"],
            "entry_count": result["entry_count"],
            "export_hash": result["export_hash"],
        }

    # -- 第二阶段 G：个性化基础（头像 / 主题 / 伙伴 / 星星，只新增分支） ----

    def _handle_profile_get(self, query: str) -> dict:
        child_id = _parse_child_id(query)
        try:
            view = reading_profile.build_view(self.server.profile_store, self.server.record_store, child_id)
        except reading_profile.ProfileError as err:
            raise ApiError(err.status, err.code, err.message_zh)
        return {"ok": True, "mode": self.server.mode, **view}

    def _handle_profile_post(self) -> dict:
        body = self._read_json_body()
        allowed = {"child_id", "avatar_id", "theme_id", "companion_id"}
        if set(body.keys()) - allowed:
            raise ApiError(400, "invalid_request")
        try:
            view = reading_profile.update_view(self.server.profile_store, self.server.record_store, body)
        except reading_profile.ProfileError as err:
            raise ApiError(err.status, err.code, err.message_zh)
        return {"ok": True, "mode": self.server.mode, **view}

    # -- 第二阶段 B1：阅读查词与句子讲解（只新增分支，不改既有路由语义） ----

    def _explain_story(self, body: dict) -> tuple[str, dict]:
        child_id = body.get("child_id", reading_records.DEFAULT_CHILD_ID)
        if not isinstance(child_id, str) or not CHILD_ID_RE.fullmatch(child_id):
            raise ApiError(400, "invalid_request")
        story_id = body.get("story_id")
        if not isinstance(story_id, str) or not STORY_ID_RE.fullmatch(story_id):
            raise ApiError(400, "invalid_request")
        story_version = body.get("story_version")
        if isinstance(story_version, bool) or not isinstance(story_version, int) or story_version < 1:
            raise ApiError(400, "invalid_request")
        data = _read_stories(self.server.data_dir / "reading_stories.json")
        key = f"{story_id}#v{story_version}"
        story = data.get("stories", {}).get(key)
        if not isinstance(story, dict) or story.get("status") != "published":
            raise ApiError(404, "story_not_found")
        try:
            reading.validate_story_structure(story)
        except Exception:
            raise ApiError(500, "internal_error")
        return child_id, story

    def _build_explain_provider(self):
        if self.server.mode == MODE_FAKE:
            return reading_explain.FakeExplainProvider()
        if self.server.mode == MODE_LIVE:
            try:
                cfg = reading_llm.load_llm_config(self.server.llm_config_path)
                if not cfg.enabled:
                    raise reading_llm.LLMConfigError("LLM 接入未启用（enabled=false）", error_code="llm_disabled")
                reading_llm.resolve_api_key(cfg)  # 密钥只从环境变量读取，不写入实例/响应
            except reading_llm.LLMConfigError:
                raise ApiError(503, "explain_unavailable")
            return reading_llm.OpenAICompatibleProvider(cfg)
        raise ApiError(500, "internal_error")

    def _build_explainer(self) -> reading_explain.ReadingExplainer:
        return reading_explain.ReadingExplainer(
            cache_path=self.server.data_dir / "reading_explain_cache.json",
            kb_obj=kb.KnowledgeBase.from_seed(),
            glossary=reading.load_scene_glossary(),
            provider=_LazyExplainProvider(self),
        )

    def _handle_explain_word(self) -> dict:
        body = self._read_json_body()
        allowed = {"child_id", "story_id", "story_version", "token_idx", "word", "need_context"}
        if set(body.keys()) - allowed:
            raise ApiError(400, "invalid_request")
        child_id, story = self._explain_story(body)
        need_context = body.get("need_context", False)
        if not isinstance(need_context, bool):
            raise ApiError(400, "invalid_request")
        explainer = self._build_explainer()
        try:
            result = explainer.explain_word(
                child_id=child_id,
                story=story,
                token_idx=body.get("token_idx"),
                word=body.get("word"),
                need_context=need_context,
            )
        except reading_explain.ExplainError as err:
            raise ApiError(err.status, err.code, err.message_zh)
        return {"ok": True, "mode": self.server.mode, "child_id": child_id, **result}

    def _handle_explain_sentence(self) -> dict:
        body = self._read_json_body()
        allowed = {"child_id", "story_id", "story_version", "sent_idx", "sentence"}
        if set(body.keys()) - allowed:
            raise ApiError(400, "invalid_request")
        child_id, story = self._explain_story(body)
        explainer = self._build_explainer()
        try:
            result = explainer.explain_sentence(
                child_id=child_id,
                story=story,
                sent_idx=body.get("sent_idx"),
                sentence=body.get("sentence"),
            )
        except reading_explain.ExplainError as err:
            raise ApiError(err.status, err.code, err.message_zh)
        return {"ok": True, "mode": self.server.mode, "child_id": child_id, **result}

    def _handle_generate(self) -> dict:
        body = self._read_json_body()
        allowed = {"scene_id", "story_id"}
        if set(body.keys()) - allowed:
            raise ApiError(400, "invalid_request")
        scene_id = body.get("scene_id")
        if not isinstance(scene_id, str) or not SCENE_ID_RE.fullmatch(scene_id):
            raise ApiError(400, "invalid_scene")
        glossary = reading.load_scene_glossary()
        try:
            reading.get_scene(glossary, scene_id)
        except reading.SceneGlossaryError:
            raise ApiError(400, "invalid_scene")
        story_id = body.get("story_id")
        if story_id is not None:
            if not isinstance(story_id, str) or not STORY_ID_RE.fullmatch(story_id):
                raise ApiError(400, "invalid_request")

        with self.server.generate_lock:
            llm = self._build_llm(scene_id)
            engine = eng.ReadingEngine(kb.KnowledgeBase.from_seed(), glossary, self.server.data_dir, llm)
            try:
                pending = reading_pending.PendingWordStore(base_dir=self.server.data_dir)
                res = engine.generate_story(scene_id, story_id=story_id, pending_store=pending)
            except reading_llm.LLMConfigError:
                raise ApiError(503, "llm_not_configured")

        if res.get("ok") and res.get("published") and isinstance(res.get("story"), dict):
            return {
                "ok": True,
                "mode": self.server.mode,
                "story_key": res.get("story_key"),
                "attempts": res.get("attempts"),
                "story": public_story(res["story"]),
            }
        records = res.get("attempt_records") if isinstance(res.get("attempt_records"), list) else []
        raise _classify_failure(records)

    def _build_llm(self, scene_id: str):
        if self.server.mode == MODE_FAKE:
            scenes = _load_fake_fixture(self.server.fixture_path)
            sample = scenes.get(scene_id)
            if not isinstance(sample, dict):
                raise ApiError(500, "internal_error")
            content = json.dumps(sample, ensure_ascii=False)
            return eng.FakeLLM([content, content, content])
        if self.server.mode == MODE_LIVE:
            try:
                cfg = reading_llm.load_llm_config(self.server.llm_config_path)
                if not cfg.enabled:
                    raise reading_llm.LLMConfigError("LLM 接入未启用（enabled=false）", error_code="llm_disabled")
                reading_llm.resolve_api_key(cfg)  # 密钥只从环境变量读取，不写入实例/响应
            except reading_llm.LLMConfigError:
                raise ApiError(503, "llm_not_configured")
            return reading_llm.OpenAICompatibleProvider(cfg)
        raise ApiError(500, "internal_error")

    def _handle_answers(self) -> dict:
        body = self._read_json_body()
        allowed = {"attempt_id", "story_id", "story_version", "answers", "child_id"}
        if set(body.keys()) - allowed:
            raise ApiError(400, "invalid_request")
        attempt_id = body.get("attempt_id")
        if not isinstance(attempt_id, str) or not ATTEMPT_ID_RE.fullmatch(attempt_id):
            raise ApiError(400, "invalid_attempt_id")
        child_id = body.get("child_id", reading_records.DEFAULT_CHILD_ID)
        if not isinstance(child_id, str) or not CHILD_ID_RE.fullmatch(child_id):
            raise ApiError(400, "invalid_request")
        story_id = body.get("story_id")
        if not isinstance(story_id, str) or not STORY_ID_RE.fullmatch(story_id):
            raise ApiError(400, "invalid_request")
        story_version = body.get("story_version")
        if isinstance(story_version, bool) or not isinstance(story_version, int) or story_version < 1:
            raise ApiError(400, "invalid_request")
        answers = body.get("answers")
        if not isinstance(answers, list):
            raise ApiError(400, "invalid_answers")

        data = _read_stories(self.server.data_dir / "reading_stories.json")
        key = f"{story_id}#v{story_version}"
        story = data.get("stories", {}).get(key)
        if not isinstance(story, dict) or story.get("status") != "published":
            raise ApiError(404, "story_not_found")
        try:
            reading.validate_story_structure(story)
        except Exception:
            raise ApiError(500, "internal_error")
        questions = story["questions"]
        qmap = {q["question_id"]: q for q in questions}
        if len(answers) != len(questions):
            raise ApiError(400, "invalid_answers")
        selected: dict[str, str] = {}
        for item in answers:
            if not isinstance(item, dict) or set(item.keys()) != {"question_id", "selected_option"}:
                raise ApiError(400, "invalid_answers")
            qid = item.get("question_id")
            opt = item.get("selected_option")
            if not isinstance(qid, str) or qid not in qmap or qid in selected:
                raise ApiError(400, "invalid_answers")
            if not isinstance(opt, str) or opt not in qmap[qid]["options"]:
                raise ApiError(400, "invalid_answers")
            selected[qid] = opt
        if set(selected.keys()) != set(qmap.keys()):
            raise ApiError(400, "invalid_answers")

        normalized = [{"question_id": q["question_id"], "selected_option": selected[q["question_id"]]} for q in questions]
        fingerprint = reading_records.make_fingerprint(story_id, story_version, normalized)
        with self.server.answer_lock:
            existing = self.server.record_store.get_attempt(attempt_id, child_id=child_id)
            if existing is not None:
                if reading_records.record_fingerprint(existing) != fingerprint:
                    raise ApiError(409, "attempt_conflict")
                return {"ok": True, "attempt": attempt_view(existing, story)}

            results = []
            score = 0
            for q in questions:
                qid = q["question_id"]
                choice = selected[qid]
                correct = q["correct_option"]
                is_correct = choice == correct
                if is_correct:
                    score += 1
                results.append({
                    "question_id": qid,
                    "selected_option": choice,
                    "correct_option": correct,
                    "is_correct": is_correct,
                    "evidence": q["evidence"],
                })
            record = {
                "attempt_id": attempt_id,
                "child_id": child_id,
                "story_key": key,
                "story_id": story_id,
                "story_version": story_version,
                "scene_id": story.get("scene_id"),
                "story_title": story.get("title"),
                "answers": normalized,
                "results": results,
                "score": score,
                "total": len(questions),
                "submitted_at": _now_iso(),
                "source": "reading_front",
            }
            saved, _created = self.server.record_store.save_attempt(record)
            return {"ok": True, "attempt": attempt_view(saved, story)}

    # -- 第二阶段 C：听力训练（只新增两个 POST 路由，child_id 一律走 query） ----

    def _listening_service(self):
        """惰性创建听力服务；创建与后续全部读写都在同一把 listening_lock 内完成。"""
        service = getattr(self.server, "listening_service", None)
        if service is None:
            with self.server.listening_lock:
                service = getattr(self.server, "listening_service", None)
                if service is None:
                    service = reading_listening.ListeningService(lock=self.server.listening_lock)
                    self.server.listening_service = service
        return service

    def _listening_child_id(self, query: str) -> str:
        """child_id 只认 query（由 _parse_child_id 解析并校验），不读 body。"""
        try:
            return _parse_child_id(query)
        except ApiError:
            raise ApiError(400, "listening_invalid_request") from None

    def _handle_listening_next(self, query: str) -> dict:
        child_id = self._listening_child_id(query)
        try:
            result = self._listening_service().next_question(child_id)
        except reading_listening.ListeningError as err:
            raise ApiError(err.status, err.code) from None
        return {"ok": True, "mode": self.server.mode, "child_id": child_id, **result}

    def _handle_listening_answer(self, query: str) -> dict:
        body = self._read_json_body()
        child_id = self._listening_child_id(query)
        # body 里的 child_id 可以省略；若提供，必须与 query 解析值一致（不允许只校验 body）
        if "child_id" in body and body.get("child_id") != child_id:
            raise ApiError(400, "listening_invalid_request")
        attempt_id = body.get("attempt_id")
        if not isinstance(attempt_id, str) or not ATTEMPT_ID_RE.fullmatch(attempt_id):
            raise ApiError(400, "invalid_attempt_id")
        qid = body.get("qid")
        selected = body.get("selected_option_id")
        if not isinstance(qid, str) or not qid or not isinstance(selected, str) or not selected:
            raise ApiError(400, "listening_invalid_request")
        try:
            result = self._listening_service().answer(
                child_id, qid=qid, selected_option_id=selected, attempt_id=attempt_id)
        except reading_listening.ListeningError as err:
            raise ApiError(err.status, err.code) from None
        return {"ok": True, "mode": self.server.mode, "child_id": child_id, "result": result}

    # -- 第二阶段 E：诊断与补弱（诊断 GET 严格只读；补弱两个 POST，child_id 一律走 query） ----

    def _diagnosis_service(self):
        """惰性创建诊断服务；与 C 共用同一把 listening_lock，不新建、不改名。"""
        service = getattr(self.server, "diagnosis_service", None)
        if service is None:
            with self.server.listening_lock:
                service = getattr(self.server, "diagnosis_service", None)
                if service is None:
                    service = reading_diagnosis.DiagnosisService(lock=self.server.listening_lock)
                    self.server.diagnosis_service = service
        return service

    def _diagnosis_child_id(self, query: str, code: str) -> str:
        """child_id 只认 query（由 _parse_child_id 解析并校验），不读 body。"""
        try:
            return _parse_child_id(query)
        except ApiError:
            raise ApiError(400, code) from None

    def _handle_diagnosis_get(self, query: str) -> dict:
        child_id = self._diagnosis_child_id(query, "diagnosis_invalid_request")
        try:
            days = reading_diagnosis.parse_days(query, code="diagnosis_invalid_request")
            result = self._diagnosis_service().diagnosis(child_id, days=days)
        except reading_diagnosis.DiagnosisError as err:
            raise ApiError(err.status, err.code) from None
        return {"ok": True, "mode": self.server.mode, **result}

    def _handle_remedy_next(self, query: str) -> dict:
        body = self._read_json_body()
        child_id = self._diagnosis_child_id(query, "remedy_invalid_request")
        # body 里的 child_id 可以省略；若提供，必须与 query 解析值一致（不允许只校验 body）
        if "child_id" in body and body.get("child_id") != child_id:
            raise ApiError(400, "remedy_invalid_request")
        word_id = body.get("word_id")
        try:
            days = reading_diagnosis.parse_days(query, code="remedy_invalid_request")
            result = self._diagnosis_service().next_question(child_id, word_id, days=days)
        except reading_diagnosis.DiagnosisError as err:
            raise ApiError(err.status, err.code) from None
        return {"ok": True, "mode": self.server.mode, "child_id": child_id, "question": result}

    def _handle_remedy_answer(self, query: str) -> dict:
        body = self._read_json_body()
        child_id = self._diagnosis_child_id(query, "remedy_invalid_request")
        if "child_id" in body and body.get("child_id") != child_id:
            raise ApiError(400, "remedy_invalid_request")
        attempt_id = body.get("attempt_id")
        if not isinstance(attempt_id, str) or not ATTEMPT_ID_RE.fullmatch(attempt_id):
            raise ApiError(400, "invalid_attempt_id")
        qid = body.get("qid")
        user_answer = body.get("user_answer")
        if not isinstance(qid, str) or not qid or not isinstance(user_answer, str) or not user_answer:
            raise ApiError(400, "remedy_invalid_request")
        try:
            result = self._diagnosis_service().answer(
                child_id, qid=qid, user_answer=user_answer, attempt_id=attempt_id)
        except reading_diagnosis.DiagnosisError as err:
            raise ApiError(err.status, err.code) from None
        return {"ok": True, "mode": self.server.mode, "child_id": child_id, "result": result}

    # -- static ----------------------------------------------------------
    def _serve_static(self, path: str):
        if path == "/":
            rel = "index.html"
        else:
            if not path.startswith("/"):
                raise ApiError(404, "not_found")
            rel_raw = path[1:]
            decoded = unquote(rel_raw)
            if "\\" in decoded or "\x00" in decoded or decoded.startswith("/"):
                raise ApiError(404, "not_found")
            parts = decoded.split("/")
            if any(part in ("", ".", "..") for part in parts):
                raise ApiError(404, "not_found")
            rel = decoded
        root = self.server.frontend_dir.resolve()
        candidate = (root / rel).resolve()
        if candidate != root and root not in candidate.parents:
            raise ApiError(404, "not_found")
        if not candidate.is_file():
            raise ApiError(404, "not_found")
        ctype = CONTENT_TYPES.get(candidate.suffix.lower(), "application/octet-stream")
        cache = "no-cache" if ctype.startswith(("text/", "application/javascript")) else "no-store"
        self._send_bytes(200, candidate.read_bytes(), ctype, cache=cache)


def create_server(data_dir: str | Path, *, mode: str | None = None, fixture_path: str | Path | None = None,
                  llm_config_path: str | Path | None = None, frontend_dir: str | Path | None = None,
                  port: int = 0) -> ReadingHTTPServer:
    mode = (mode or os.environ.get("READING_LLM_MODE") or MODE_FAKE).strip().lower()
    if mode not in (MODE_FAKE, MODE_LIVE):
        raise ValueError("READING_LLM_MODE 只能是 fake 或 live")
    return ReadingHTTPServer(
        (HOST, port), ReadingHandler,
        data_dir=Path(data_dir), mode=mode,
        fixture_path=Path(fixture_path) if fixture_path is not None else DEFAULT_FIXTURE,
        llm_config_path=Path(llm_config_path) if llm_config_path is not None else None,
        frontend_dir=Path(frontend_dir) if frontend_dir is not None else FRONTEND_DIR,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="D2-5-2 阅读最小前端本地服务（只监听 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8123)
    parser.add_argument("--data-dir", default=str(HERE))
    parser.add_argument("--mode", default=None, help="fake（默认）或 live；也可用环境变量 READING_LLM_MODE")
    parser.add_argument("--fixture", default=str(DEFAULT_FIXTURE))
    parser.add_argument("--config", default=None, help="live 模式配置文件；默认 <data-dir>/reading_llm_config.json")
    args = parser.parse_args()
    try:
        server = create_server(
            args.data_dir, mode=args.mode, fixture_path=args.fixture,
            llm_config_path=args.config, port=args.port,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"阅读前端已启动：http://{HOST}:{server.server_address[1]} （模式：{server.mode}，仅本机访问）")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())