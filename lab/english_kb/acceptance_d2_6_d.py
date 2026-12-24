#!/usr/bin/env python3
"""第二阶段 D1 家长工作台验收（D01–D16）。

范围：只验收前端界面层（导入资料 / 我的导入 / 逐条审核 / 候选导出）。
后端与 A1 冻结文件不改动；本脚本只写 docs/phase2-d/frozen_hashes.json。

用法：
    python acceptance_d2_6_d.py                 # 全量（D01–D16，含冻结哈希与回归）
    python acceptance_d2_6_d.py --frontend-only  # 只跑前端与静态项（D01–D15）
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
B1_HASHES = HERE / "docs" / "phase2-b1" / "frozen_hashes.json"
G_HASHES = HERE / "docs" / "phase2-g" / "frozen_hashes.json"
F_HASHES = HERE / "docs" / "phase2-f" / "frozen_hashes.json"
A_HASHES = HERE / "docs" / "phase2-a" / "frozen_hashes.json"
D_HASHES = HERE / "docs" / "phase2-d" / "frozen_hashes.json"

MODIFIED_FILES = ["frontend/app.js", "frontend/styles.css"]
NEW_FILES = ["acceptance_d2_6_d.py"]
BASELINE_SHA = "d2c5d7c7312bffd7a81832aa2a04697549a75ef5"

results: list[str] = []


def check(name, fn):
    fn()
    results.append(name)
    print("PASS " + name)


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def _hash_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _run_suite(cmd: list[str], markers: list[str], label: str) -> None:
    proc = subprocess.run(cmd, cwd=str(HERE), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=3600)
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    assert proc.returncode == 0, f"{label} exit={proc.returncode}\n{out[-2500:]}"
    for marker in markers:
        assert marker in out, f"{label} missing marker {marker!r}\n{out[-2000:]}"


def _run_suite_protected(cmd: list[str], markers: list[str], label: str) -> None:
    """每个回归套件跑完立即把 B1 / G / F / A 四份冻结记录逐字节恢复。

    套件自身会重写自己的冻结记录（B1、G、F 都会），若不逐个恢复，
    后跑的套件会把「含 D 改动的当前哈希」当成自己的基线。
    """
    snaps = [(p, p.read_bytes()) for p in (B1_HASHES, G_HASHES, F_HASHES, A_HASHES)]
    try:
        _run_suite(cmd, markers, label)
    finally:
        for path, blob in snaps:
            if not path.exists() or path.read_bytes() != blob:
                path.write_bytes(blob)


# ---------------------------------------------------------------------------
# 前端 Node vm 验收（D01–D12、D14、D15）
# ---------------------------------------------------------------------------

FRONTEND_PARENT_SCRIPT = r"""
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const code = fs.readFileSync(process.env.APP_JS, "utf8");

let renderCount = 0;
let htmlValue = "";
const stubs = {
  "[data-parent-count]": { textContent: "" },
  "[data-parent-warn]": { textContent: "" },
  '[data-action="parent-submit-import"]': { disabled: false },
  "[data-parent-file]": { clicked: 0, click() { this.clicked += 1; } },
};

function makeApp() {
  const listeners = {};
  const el = {
    textContent: "",
    classList: { remove() {}, add() {} },
    listeners,
    stubs,
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    querySelector(sel) { return Object.prototype.hasOwnProperty.call(stubs, sel) ? stubs[sel] : null; },
  };
  Object.defineProperty(el, "innerHTML", {
    get() { return htmlValue; },
    set(v) { htmlValue = String(v); renderCount += 1; },
  });
  return el;
}

function makePlain() {
  return {
    innerHTML: "",
    textContent: "",
    classList: { remove() {}, add() {} },
    listeners: {},
    addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); },
  };
}

const app = makeApp();
const modeBadge = makePlain();
const brandHome = makePlain();
const root = {
  attrs: {},
  dataset: {},
  setAttribute(name, value) { this.attrs[name] = String(value); },
  getAttribute(name) { return this.attrs[name]; },
};

const ctx = vm.createContext({
  document: {
    documentElement: root,
    getElementById(id) {
      if (id === "app") return app;
      if (id === "modeBadge") return modeBadge;
      if (id === "brandHome") return brandHome;
      throw new Error("unexpected id " + id);
    },
  },
  window: { crypto: { randomUUID: () => "att-fixed-uuid-12345678" }, addEventListener() {} },
  AbortSignal: { timeout: () => ({}) },
  fetch: () => Promise.reject(new Error("fetch not expected at load")),
  console, setTimeout, clearTimeout,
});
vm.runInContext(code, ctx);

const ev = (src) => vm.runInContext(src, ctx);
const calls = [];

function ok(payload, status = 200) {
  // 每次响应都深拷贝，避免前端就地更新条目状态时污染共享夹具（真实服务端每次都返回新对象）
  const body = JSON.parse(JSON.stringify(payload));
  return Promise.resolve({ ok: status >= 200 && status < 300, status, json: async () => body });
}
function errResp(code, status, message) {
  return Promise.resolve({
    ok: false, status,
    json: async () => ({ ok: false, error: { code, message_zh: message } }),
  });
}

const IMPORT_ID = "imp_0123456789abcdef";
const ITEM_WORD = `${IMPORT_ID}:0001`;
const ITEM_SPLIT = `${IMPORT_ID}:0002`;
const ITEM_SENTENCE = `${IMPORT_ID}:0003`;
const ITEM_PAGE = `${IMPORT_ID}:0004`;
const ITEM_REJECTED = `${IMPORT_ID}:0005`;

const stats = { lines: 5, word_items: 2, needs_review_items: 1, sentence_items: 1, skipped_items: 1 };

const listPayload = {
  ok: true, mode: "fake", child_id: "default",
  imports: [{
    import_id: IMPORT_ID, filename: "unit3.txt", format: "text",
    created_at: "2026-12-24T20:00:00+08:00", stats, item_count: 5,
  }],
};

const detailPayload = {
  ok: true, mode: "fake", child_id: "default",
  import: {
    import_id: IMPORT_ID, child_id: "default", filename: "unit3.txt", format: "text",
    created_at: "2026-12-24T20:00:00+08:00", content_sha256: "a".repeat(64), stats,
    items: [
      { item_id: ITEM_WORD, kind: "word", word: "castle", word_raw: null, meaning: "城堡",
        alt_meanings: ["堡垒"], conflict: true, text: null, reason: "",
        sources: [{ line_no: 1, raw_line: "castle 城堡" }],
        status: "pending", reviewed_at: null, review_note: "" },
      { item_id: ITEM_SPLIT, kind: "needs_review", word: null, word_raw: "har bor", meaning: "港口",
        alt_meanings: [], conflict: false, text: null, reason: "suspected_split_word",
        sources: [{ line_no: 2, raw_line: "har bor 港口" }],
        status: "pending", reviewed_at: null, review_note: "" },
      { item_id: ITEM_SENTENCE, kind: "sentence", word: null, word_raw: null, meaning: "",
        alt_meanings: [], conflict: false, text: "Liu Bei has a friend.", reason: "",
        sources: [{ line_no: 3, raw_line: "Liu Bei has a friend." }],
        status: "pending", reviewed_at: null, review_note: "" },
      { item_id: ITEM_PAGE, kind: "skipped", word: null, word_raw: "12", meaning: "",
        alt_meanings: [], conflict: false, text: null, reason: "page_number",
        sources: [{ line_no: 4, raw_line: "12" }],
        status: "approved", reviewed_at: "2026-12-24T20:05:00+08:00", review_note: "" },
      { item_id: ITEM_REJECTED, kind: "word", word: "apple", word_raw: null, meaning: "苹果",
        alt_meanings: [], conflict: false, text: null, reason: "",
        sources: [{ line_no: 5, raw_line: "apple 苹果" }],
        status: "rejected", reviewed_at: "2026-12-24T20:06:00+08:00", review_note: "太简单" },
    ],
  },
};

const createPayload = {
  ok: true, mode: "fake", child_id: "default", import_id: "imp_new0000000000000",
  created: true, stats: { lines: 2, word_items: 1, needs_review_items: 0, sentence_items: 0, skipped_items: 1 },
  item_count: 2,
};

const reviewPayload = {
  ok: true, mode: "fake", child_id: "default", import_id: IMPORT_ID, item_id: ITEM_WORD,
  status: "approved", reviewed_at: "2026-12-24T21:00:00+08:00",
};

const exportPayload = {
  ok: true, mode: "fake", child_id: "default", import_id: IMPORT_ID,
  export_path: "D:\\lab\\english_kb\\reading_import_candidates_default.json",
  entry_count: 2, export_hash: "abc123def4567890",
};

const handlers = {
  list: () => ok(listPayload),
  detail: () => ok(detailPayload),
  create: () => ok(createPayload),
  review: () => ok(reviewPayload),
  export: () => ok(exportPayload),
};
function setHandlers(next) { Object.assign(handlers, next); }

function route(url, options) {
  const method = (options && options.method) || "GET";
  const path = String(url);
  if (method === "GET" && path === "/api/reading/imports") return handlers.list(path, options);
  if (method === "GET" && path === `/api/reading/imports/${IMPORT_ID}`) return handlers.detail(path, options);
  if (method === "POST" && path === "/api/reading/imports") return handlers.create(path, options);
  if (method === "POST" && path.endsWith("/review")) return handlers.review(path, options);
  if (method === "POST" && path.endsWith("/export")) return handlers.export(path, options);
  return Promise.reject(new Error("unexpected request " + method + " " + path));
}

ctx.fetch = (url, options) => {
  const method = (options && options.method) || "GET";
  calls.push({
    url: String(url),
    method,
    body: options && options.body ? String(options.body) : null,
  });
  return route(url, options || {});
};

function fakeTarget(dataset, selectors, extra) {
  const t = Object.assign({
    dataset,
    value: "",
    files: null,
    closest(sel) { return selectors.includes(sel) ? t : null; },
  }, extra || {});
  return t;
}

async function flush() {
  for (let i = 0; i < 8; i += 1) await new Promise((r) => setTimeout(r, 0));
}

async function click(dataset) {
  const target = fakeTarget(Object.assign({ action: "" }, dataset), ["[data-action]"]);
  app.listeners.click.forEach((fn) => fn({ target }));
  await flush();
}

async function input(dataset, value, selectors) {
  const target = fakeTarget(dataset, selectors || ["[data-parent-field]"], { value });
  app.listeners.input.forEach((fn) => fn({ target }));
  await flush();
}

function countCards() {
  // 只数条目卡片本身（按钮上也带 data-item-id，不能用来计数）
  return (htmlValue.match(/<article class="parent-item card"/g) || []).length;
}

function itemCard(itemId) {
  const start = htmlValue.indexOf(`data-item-id="${itemId}"`);
  assert.ok(start >= 0, "未找到条目卡片：" + itemId);
  const end = htmlValue.indexOf("</article>", start);
  return htmlValue.slice(start, end);
}

const sectionResults = [];
async function section(id, fn) {
  try {
    await fn();
    sectionResults.push([id, true, ""]);
    console.log(`SECTION ${id}: PASS`);
  } catch (err) {
    const msg = String(err && err.message ? err.message : err).replace(/\s+/g, " ").slice(0, 400);
    sectionResults.push([id, false, msg]);
    console.log(`SECTION ${id}: FAIL: ${msg}`);
  }
}

await section("D01", async () => {
  ev(`state.scenes = []; state.stories = []; state.history = []; state.view = "home"; renderHome();`);
  assert.match(htmlValue, /data-action="open-parent"/);
  assert.match(htmlValue, /家长工作台/);
  calls.length = 0;
  await click({ action: "open-parent" });
  assert.equal(ev("state.view"), "parent");
  assert.match(htmlValue, /data-parent-view/);
  assert.equal(calls.filter((c) => c.method === "POST").length, 0);
  await click({ action: "home" });
  assert.equal(ev("state.view"), "home");
  assert.doesNotMatch(htmlValue, /data-parent-view/);
  await click({ action: "open-parent" });
  assert.equal(ev("state.view"), "parent");
  brandHome.listeners.click.forEach((fn) => fn({}));
  assert.equal(ev("state.view"), "home");
});

await section("D02", async () => {
  await click({ action: "open-parent" });
  assert.equal(ev("state.parent.tab"), "import");
  const content = "castle 城堡\napple 苹果";
  const expectChars = Array.from(content).length;
  const rendersBefore = renderCount;
  await input({ parentField: "content" }, content);
  assert.equal(renderCount, rendersBefore, "输入内容时不应整块重绘");
  const counterText = stubs["[data-parent-count]"].textContent;
  assert.ok(counterText.includes(`字符 ${expectChars} / 32000`), counterText);
  assert.ok(counterText.includes("行 2 / 2000"), counterText);
  assert.equal(stubs['[data-action="parent-submit-import"]'].disabled, false);

  await input({ parentField: "content" }, "x\n".repeat(2001));
  assert.equal(stubs['[data-action="parent-submit-import"]'].disabled, true);
  assert.match(stubs["[data-parent-warn]"].textContent, /超过上限/);
  ev("renderParent()");
  assert.match(htmlValue, /data-parent-warn[^>]*>内容超过上限/);
  assert.match(htmlValue, /data-action="parent-submit-import"[^>]*disabled/);

  await input({ parentField: "content" }, "a".repeat(32001));
  assert.equal(stubs['[data-action="parent-submit-import"]'].disabled, true);

  ev("renderParent()");
  assert.match(htmlValue, /data-parent-file/);
  assert.match(htmlValue, /data-action="parent-read-file"/);

  await input({ parentField: "content" }, "castle 城堡");
  await input({ parentField: "filename" }, "unit3.txt");
  calls.length = 0;
  await click({ action: "parent-submit-import" });
  const post = calls.find((c) => c.method === "POST");
  assert.ok(post, "应发出导入 POST");
  assert.equal(post.url, "/api/reading/imports");
  const body = JSON.parse(post.body);
  assert.equal(body.filename, "unit3.txt");
  assert.equal(body.content, "castle 城堡");
  assert.equal("child_id" in body, false, "不得传 child_id");
  assert.equal("format" in body, false, "未选格式时不得传 format");
});

await section("D03", async () => {
  await click({ action: "open-parent" });
  await input({ parentField: "content" }, "castle 城堡");
  setHandlers({ create: () => ok(createPayload) });
  await click({ action: "parent-submit-import" });
  assert.match(htmlValue, /已导入草稿/);
  assert.match(htmlValue, /共 2 条草稿/);
  assert.match(htmlValue, /词 1/);
  assert.match(htmlValue, /跳过 1/);
  assert.match(htmlValue, /data-action="parent-open-import"/);
  setHandlers({ create: () => ok(Object.assign({}, createPayload, { created: false })) });
  await click({ action: "parent-submit-import" });
  assert.match(htmlValue, /这份资料已经导入过，没有重复创建/);
  assert.doesNotMatch(htmlValue, /已导入草稿/);
  setHandlers({ create: () => ok(createPayload) });
});

await section("D04", async () => {
  await click({ action: "open-parent" });
  const content = "castle 城堡\nsecret-marker-12345";
  await input({ parentField: "content" }, content);
  setHandlers({ create: () => errResp("import_too_large", 413, "内容太大") });
  await click({ action: "parent-submit-import" });
  assert.match(htmlValue, /内容太大，请分批导入/);
  assert.equal(ev("state.parent.form.content"), content, "失败后不得清空已输入内容");
  assert.ok(htmlValue.includes("castle 城堡"), "文本框应保留原内容");
  setHandlers({ create: () => errResp("payload_too_large", 413, "请求体太大") });
  await click({ action: "parent-submit-import" });
  assert.match(htmlValue, /请求体超过 64KB/);
  assert.equal(ev("state.parent.form.content"), content);
  setHandlers({ create: () => ok(createPayload) });
  await click({ action: "parent-submit-import" });
  assert.match(htmlValue, /已导入草稿/);
});

await section("D05", async () => {
  await click({ action: "open-parent" });
  calls.length = 0;
  setHandlers({ list: () => ok(listPayload) });
  await click({ action: "parent-tab", tab: "list" });
  assert.match(htmlValue, /unit3\.txt/);
  assert.match(htmlValue, /文本/);
  assert.match(htmlValue, /2026-12-24 20:00/);
  assert.match(htmlValue, /共 5 条/);
  assert.match(htmlValue, /词 2/);
  assert.match(htmlValue, /待确认 1/);
  assert.match(htmlValue, /句子 1/);
  assert.match(htmlValue, /跳过 1/);
  assert.match(htmlValue, /data-action="parent-open-import"/);
  assert.equal(calls.filter((c) => c.method === "POST").length, 0, "进入列表只应发 GET");
  setHandlers({ list: () => ok({ ok: true, mode: "fake", child_id: "default", imports: [] }) });
  await click({ action: "parent-tab", tab: "list" });
  assert.match(htmlValue, /还没有导入记录/);
  setHandlers({ list: () => errResp("internal_error", 500, "服务暂时不可用，请稍后再试。") });
  await click({ action: "parent-tab", tab: "list" });
  assert.match(htmlValue, /服务暂时不可用/);
  assert.match(htmlValue, /data-action="parent-retry-list"/);
  setHandlers({ list: () => ok(listPayload) });
  await click({ action: "parent-retry-list" });
  assert.match(htmlValue, /unit3\.txt/);
});

await section("D06", async () => {
  await click({ action: "open-parent" });
  setHandlers({ detail: () => ok(detailPayload) });
  await click({ action: "parent-open-import", importId: IMPORT_ID });
  assert.equal(ev("state.parent.tab"), "review");
  assert.match(htmlValue, /data-kind="word"/);
  assert.match(htmlValue, /data-kind="needs_review"/);
  assert.match(htmlValue, /data-kind="sentence"/);
  assert.match(htmlValue, /data-kind="skipped"/);
  assert.match(htmlValue, /castle/);
  assert.match(htmlValue, /城堡/);
  assert.match(htmlValue, /堡垒/);
  assert.match(htmlValue, /释义不一致/);
  assert.match(htmlValue, /har bor/);
  assert.match(htmlValue, /疑似被拆开的词/);
  assert.match(htmlValue, /Liu Bei has a friend\./);
  assert.match(htmlValue, /页码/);
  assert.match(htmlValue, /第 1 行/);
  assert.match(htmlValue, /castle 城堡/);
  assert.match(htmlValue, /第 5 行/);
});

await section("D07", async () => {
  await click({ action: "open-parent" });
  setHandlers({ detail: () => ok(detailPayload), review: () => ok(reviewPayload) });
  await click({ action: "parent-open-import", importId: IMPORT_ID });
  assert.match(htmlValue, new RegExp(`data-action="parent-review" data-item-id="${ITEM_WORD}" data-decision="approved"`));
  assert.match(htmlValue, new RegExp(`data-action="parent-review" data-item-id="${ITEM_WORD}" data-decision="rejected"`));

  calls.length = 0;
  await click({ action: "parent-review", itemId: ITEM_WORD, decision: "approved" });
  assert.match(htmlValue, /data-parent-confirm/);
  assert.match(htmlValue, /即将把这条标记为「通过」/);
  assert.match(htmlValue, /审核终态不可撤销/);
  assert.equal(calls.filter((c) => c.method === "POST").length, 0, "二次确认前不得发请求");

  await click({ action: "parent-cancel-review" });
  assert.doesNotMatch(htmlValue, /data-parent-confirm/);
  assert.equal(calls.filter((c) => c.method === "POST").length, 0, "取消不得发请求");

  // 备注在二次确认期间仍可编辑：提交必须用最新草稿，而不是打开确认时的旧值
  await input({ parentNote: ITEM_WORD }, "旧备注", ["[data-parent-note]"]);
  await click({ action: "parent-review", itemId: ITEM_WORD, decision: "approved" });
  assert.match(htmlValue, /data-parent-confirm/);
  await input({ parentNote: ITEM_WORD }, "家长确认过", ["[data-parent-note]"]);
  await click({ action: "parent-confirm-review" });
  const post = calls.find((c) => c.method === "POST");
  assert.ok(post, "确认后应发 review POST");
  assert.equal(post.url, `/api/reading/imports/${IMPORT_ID}/items/${encodeURIComponent(ITEM_WORD)}/review`);
  const body = JSON.parse(post.body);
  assert.equal(body.decision, "approved");
  assert.equal(body.note, "家长确认过", "必须提交二次确认期间修改后的最新备注，而不是打开确认时的旧值");
  assert.match(itemCard(ITEM_WORD), /data-status="approved"/);
  assert.match(itemCard(ITEM_WORD), /已通过/);

  // 家长主动清空备注：不得回退到打开确认时的旧值
  calls.length = 0;
  await input({ parentNote: ITEM_SPLIT }, "临时备注", ["[data-parent-note]"]);
  await click({ action: "parent-review", itemId: ITEM_SPLIT, decision: "approved" });
  assert.match(htmlValue, /data-parent-confirm/);
  await input({ parentNote: ITEM_SPLIT }, "", ["[data-parent-note]"]);
  await click({ action: "parent-confirm-review" });
  const post2 = calls.find((c) => c.method === "POST");
  assert.ok(post2, "清空备注后确认应发 review POST");
  assert.equal(post2.url, `/api/reading/imports/${IMPORT_ID}/items/${encodeURIComponent(ITEM_SPLIT)}/review`);
  const body2 = JSON.parse(post2.body);
  assert.equal(body2.decision, "approved");
  assert.equal(Object.prototype.hasOwnProperty.call(body2, "note"), false, "清空备注后不得提交旧备注");

  const approvedCard = itemCard(ITEM_PAGE);
  assert.match(approvedCard, /disabled/);
  assert.match(approvedCard, /已通过/);
  assert.match(approvedCard, /2026-12-24 20:05/);
  const rejectedCard = itemCard(ITEM_REJECTED);
  assert.match(rejectedCard, /disabled/);
  assert.match(rejectedCard, /已拒绝/);
  assert.match(rejectedCard, /2026-12-24 20:06/);
  assert.match(rejectedCard, /太简单/);
  assert.equal((approvedCard.match(/data-action="parent-review"/g) || []).length, 0);
  assert.equal((rejectedCard.match(/data-action="parent-review"/g) || []).length, 0);
});

await section("D08", async () => {
  await click({ action: "open-parent" });
  let detailCount = 0;
  setHandlers({
    detail: () => { detailCount += 1; return ok(detailPayload); },
    review: () => errResp("import_state_conflict", 409, "这条已经审核过"),
  });
  await click({ action: "parent-open-import", importId: IMPORT_ID });
  const before = detailCount;
  await click({ action: "parent-review", itemId: ITEM_WORD, decision: "approved" });
  await click({ action: "parent-confirm-review" });
  assert.match(htmlValue, /这条已经审核过，不能再改判/);
  assert.ok(detailCount > before, "409 后应重新拉取详情");
  setHandlers({
    review: () => errResp("item_not_found", 404, "找不到条目"),
    list: () => ok(listPayload),
  });
  await click({ action: "parent-review", itemId: ITEM_WORD, decision: "rejected" });
  await click({ action: "parent-confirm-review" });
  assert.equal(ev("state.parent.tab"), "list");
  assert.match(htmlValue, /找不到这条记录/);
  setHandlers({ review: () => ok(reviewPayload), detail: () => ok(detailPayload) });
});

await section("D09", async () => {
  await click({ action: "open-parent" });
  setHandlers({ detail: () => ok(detailPayload) });
  await click({ action: "parent-open-import", importId: IMPORT_ID });
  assert.equal((htmlValue.match(/<input type="radio"/g) || []).length, 0);
  assert.equal(countCards(), 5);
  const expected = [
    ["pending", 3], ["approved", 1], ["rejected", 1],
    ["word", 2], ["needs_review", 1], ["sentence", 1], ["skipped", 1], ["all", 5],
  ];
  for (const [filter, want] of expected) {
    await click({ action: "parent-filter", filter });
    assert.equal(countCards(), want, `筛选 ${filter} 条数不符`);
  }
  assert.equal((htmlValue.match(/<input type="radio"/g) || []).length, 0);
});

await section("D10", async () => {
  await click({ action: "open-parent" });
  setHandlers({ detail: () => ok(detailPayload), export: () => ok(exportPayload) });
  await click({ action: "parent-open-import", importId: IMPORT_ID });
  calls.length = 0;
  await click({ action: "parent-export" });
  const post = calls.find((c) => c.method === "POST");
  assert.ok(post, "应发出导出 POST");
  assert.equal(post.url, `/api/reading/imports/${IMPORT_ID}/export`);
  assert.equal(post.body, "{}");
  assert.match(htmlValue, /导出范围是当前孩子全部导入记录中已通过审核的词条，不是只导出当前这份资料/);
  assert.match(htmlValue, /导出该孩子全部已通过词条/);
  assert.match(htmlValue, /已通过词条：2 条/);
  assert.match(htmlValue, /abc123def4567890/);
  assert.match(htmlValue, /reading_import_candidates_default\.json/);
  assert.match(htmlValue, /只生成候选文件，没有写入词库，也没有进入待审核队列/);
  assert.doesNotMatch(htmlValue, /<a [^>]*href=/);
  assert.doesNotMatch(htmlValue, /download/);
  setHandlers({ export: () => ok(Object.assign({}, exportPayload, { entry_count: 0 })) });
  await click({ action: "parent-export" });
  assert.match(htmlValue, /还没有通过审核的词条/);
  setHandlers({ export: () => ok(exportPayload) });
});

await section("D11", async () => {
  const evilDetail = JSON.parse(JSON.stringify(detailPayload));
  evilDetail.import.filename = "<img src=x onerror=alert(1)>";
  evilDetail.import.items[0].word = "<script>alert(1)</script>";
  evilDetail.import.items[0].meaning = "<img src=y onerror=alert(2)>";
  evilDetail.import.items[0].alt_meanings = ["<b>坏</b>"];
  evilDetail.import.items[0].sources[0].raw_line = "<iframe src=evil></iframe>";
  evilDetail.import.items[1].word_raw = "<svg onload=alert(3)>";
  evilDetail.import.items[2].text = "<script>alert(4)</script>";
  const evilList = {
    ok: true, mode: "fake", child_id: "default",
    imports: [{
      import_id: IMPORT_ID, filename: "<img src=z onerror=alert(5)>", format: "text",
      created_at: "2026-12-24T20:00:00+08:00",
      stats: { lines: 1, word_items: 1, needs_review_items: 0, sentence_items: 0, skipped_items: 0 },
      item_count: 1,
    }],
  };
  setHandlers({ detail: () => ok(evilDetail), list: () => ok(evilList) });
  await click({ action: "open-parent" });
  await click({ action: "parent-tab", tab: "list" });
  assert.doesNotMatch(htmlValue, /<img src=z/);
  assert.match(htmlValue, /&lt;img src=z/);
  await click({ action: "parent-open-import", importId: IMPORT_ID });
  assert.doesNotMatch(htmlValue, /<img src=x/);
  assert.doesNotMatch(htmlValue, /<img src=y/);
  assert.doesNotMatch(htmlValue, /<script>alert/);
  assert.doesNotMatch(htmlValue, /<svg onload/);
  assert.doesNotMatch(htmlValue, /<iframe/);
  assert.doesNotMatch(htmlValue, /<b>坏<\/b>/);
  assert.match(htmlValue, /&lt;img src=x/);
  assert.match(htmlValue, /&lt;script&gt;alert/);
  setHandlers({ detail: () => ok(detailPayload), list: () => ok(listPayload) });
});

await section("D12", async () => {
  calls.length = 0;
  setHandlers({ list: () => ok(listPayload), detail: () => ok(detailPayload) });
  await click({ action: "open-parent" });
  await click({ action: "parent-tab", tab: "list" });
  await click({ action: "parent-tab", tab: "review" });
  await click({ action: "parent-open-import", importId: IMPORT_ID });
  await click({ action: "parent-filter", filter: "pending" });
  await click({ action: "parent-tab", tab: "import" });
  assert.equal(calls.filter((c) => c.method === "POST").length, 0, "读路径不得发 POST");
  assert.ok(calls.some((c) => c.method === "GET" && c.url === "/api/reading/imports"));
  assert.ok(calls.some((c) => c.method === "GET" && c.url === `/api/reading/imports/${IMPORT_ID}`));
});

await section("D14", async () => {
  await click({ action: "open-parent" });
  const content = "castle 城堡\nsecret-marker-12345";
  await input({ parentField: "content" }, content);
  setHandlers({ create: () => errResp("invalid_request", 400, "请求内容不合法，请检查资料名和内容。") });
  await click({ action: "parent-submit-import" });
  const m = htmlValue.match(/<div class="parent-error error-banner" role="alert">([\s\S]*?)<\/div>/);
  assert.ok(m, "应显示错误横幅");
  assert.equal(m[1].includes("secret-marker-12345"), false, "错误文案不得回显原文");
  assert.equal(m[1].includes("castle"), false, "错误文案不得回显原文");
  setHandlers({ create: () => ok(createPayload) });
});

await section("D15", async () => {
  await click({ action: "open-parent" });
  setHandlers({ detail: () => ok(detailPayload), export: () => ok(exportPayload) });
  await click({ action: "parent-open-import", importId: IMPORT_ID });
  await click({ action: "parent-export" });
  const html = htmlValue;
  for (const bad of ["已加入词库", "已进入待审核", "已写入词库", "已入库", "已加入待审核", "已写入待审核"]) {
    assert.equal(html.includes(bad), false, "不得出现写库措辞：" + bad);
  }
  assert.ok(html.includes("候选文件"));
  assert.ok(html.includes("没有写入词库"));
});

const failed = sectionResults.filter(([, okFlag]) => !okFlag);
console.log(`FRONTEND PARENT: ${sectionResults.length - failed.length}/${sectionResults.length} PASSED`);
"""

_FRONTEND_CACHE: dict | None = None


def _frontend_results() -> dict:
    global _FRONTEND_CACHE
    if _FRONTEND_CACHE is not None:
        return _FRONTEND_CACHE
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "frontend_parent_test.mjs"
        script.write_text(FRONTEND_PARENT_SCRIPT, encoding="utf-8")
        proc = subprocess.run(["node", str(script)], cwd=str(HERE), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=600,
                              env={**os.environ, "APP_JS": str(HERE / "frontend" / "app.js")})
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    assert proc.returncode == 0, f"frontend parent test exit={proc.returncode}\n{out[-3000:]}"
    parsed: dict = {}
    for line in out.splitlines():
        m = re.match(r"^SECTION (D\d\d): (PASS|FAIL)(?:: (.*))?$", line.strip())
        if m:
            parsed[m.group(1)] = (m.group(2) == "PASS", m.group(3) or "")
    assert parsed, f"未解析到任何 SECTION 结果\n{out[-2000:]}"
    _FRONTEND_CACHE = parsed
    return parsed


def _require(item: str) -> None:
    res = _frontend_results()
    assert item in res, f"{item} 未执行（前端脚本未产出该编号）"
    ok_flag, msg = res[item]
    assert ok_flag, f"{item} 失败：{msg}"


def t01_entry_and_reset():
    _require("D01")


def t02_form_counting_and_submit_body():
    _require("D02")


def t03_import_result_wording():
    _require("D03")


def t04_import_errors_keep_content():
    _require("D04")


def t05_import_list():
    _require("D05")


def t06_review_rendering():
    _require("D06")


def t07_review_confirm_and_terminal():
    _require("D07")


def t08_review_conflict_and_not_found():
    _require("D08")


def t09_filters_and_no_radio():
    _require("D09")


def t10_export_scope_and_plain_path():
    _require("D10")


def t11_xss_escaping():
    _require("D11")


def t12_read_paths_no_post():
    _require("D12")


def t13_static_resources_and_css_scope():
    js = (HERE / "frontend" / "app.js").read_text(encoding="utf-8")
    css = (HERE / "frontend" / "styles.css").read_text(encoding="utf-8")
    assert "openParent" in js and "data-parent-view" in js, "前端缺少家长工作台入口"
    assert "parent-confirm-review" in js, "前端缺少审核二次确认"
    assert "导出该孩子全部已通过词条" in js, "前端缺少导出范围标注"
    for bad in ("https://cdn", "unpkg.com", "jsdelivr", "googleapis"):
        assert bad not in js and bad not in css, f"不得引入外部资源：{bad}"
    marker = "/* --- 第二阶段 D：家长工作台"
    assert marker in css, "缺少 D 阶段样式标记"
    block = css[css.index(marker):]
    block = re.sub(r"/\*[\s\S]*?\*/", "", block)
    selectors: list[str] = []
    for chunk in block.split("}"):
        if "{" not in chunk:
            continue
        sel = chunk.split("{", 1)[0].strip()
        for one in sel.split(","):
            one = one.strip()
            if one:
                selectors.append(one)
    assert selectors, "未解析到新增样式选择器"
    for sel in selectors:
        assert sel.startswith(".parent-"), f"新增样式必须以 .parent- 开头：{sel}"


def t14_error_text_no_original():
    _require("D14")


def t15_no_write_kb_wording():
    _require("D15")


# ---------------------------------------------------------------------------
# D16 冻结哈希 + 全部回归
# ---------------------------------------------------------------------------

def _build_baseline() -> dict:
    a = _read_json(A_HASHES)
    base = {}
    for section_name in ("unchanged_files", "modified_files", "new_files"):
        for rel, info in a.get(section_name, {}).items():
            base[rel] = info["current"]
    return base


def t16_frozen_hashes_and_regression():
    baseline = _build_baseline()
    assert len(baseline) == 46, f"A 基线应为 46 项，实际 {len(baseline)}"
    unchanged: dict = {}
    modified: dict = {}
    for rel, old in baseline.items():
        path = HERE / rel
        assert path.exists(), f"基线文件缺失：{rel}"
        cur = _hash_file(path)
        if rel in MODIFIED_FILES:
            assert cur != old, f"{rel} 应已按 D1 授权变更"
            modified[rel] = {"baseline": old, "current": cur}
        else:
            assert cur == old, f"冻结文件被改动：{rel}\n基线 {old}\n当前 {cur}"
            unchanged[rel] = {"baseline": old, "current": cur}
    assert set(modified) == set(MODIFIED_FILES), modified
    assert len(unchanged) == 44, len(unchanged)

    new_files = {}
    for rel in NEW_FILES:
        path = HERE / rel
        assert path.exists(), f"新增文件缺失：{rel}"
        new_files[rel] = {"current": _hash_file(path)}

    payload = {
        "baseline_source": ["docs/phase2-a/frozen_hashes.json"],
        "baseline_sha": BASELINE_SHA,
        "unchanged_count": len(unchanged),
        "modified_files": modified,
        "new_files": new_files,
        "unchanged_files": unchanged,
        "notes": ("D1 基线 = A1 冻结状态（46 项）；docs/phase2-a、phase2-f、phase2-g、phase2-b1 "
                  "四份冻结记录保持原样不覆盖，回归用 try/finally 逐字节恢复并断言。"
                  "D1 只允许修改 frontend/app.js 与 frontend/styles.css，并新增 acceptance_d2_6_d.py；"
                  "其余 44 项必须与 A1 记录一致。"),
    }
    _write_json(D_HASHES, payload)

    try:
        # 顺序必须是先 G 后 B1：B1 验收会按当前工作区重写 docs/phase2-b1/frozen_hashes.json，
        # 而 G 的基线正是从该文件读取；先跑 B1 会让 G 把含 D 改动的哈希当成 B1 基线。
        _run_suite_protected([sys.executable, "acceptance_d2_6_g.py"],
                             ["D2-6-G RESULT: 15/15 PASSED"], "G")
        _run_suite_protected([sys.executable, "acceptance_d2_6_b1.py"],
                             ["D2-6-B1 RESULT: 13/13 PASSED"], "B1")
        _run_suite_protected([sys.executable, "acceptance_d2_6_f.py"],
                             ["D2-6-F RESULT: 19/19 PASSED"], "F")
        # A 的 A20 会把 frontend/app.js 与 frontend/styles.css 当作「相对 F 基线未改动」来断言，
        # 而 D1 已被授权修改这两个文件，因此 A 只能跑 --backend-only（19/19）；A20 的冻结哈希职责由 D16 承接。
        _run_suite_protected([sys.executable, "acceptance_d2_6_a.py", "--backend-only"],
                             ["D2-6-A BACKEND: 19/19 PASSED"], "A backend-only")
        _run_suite_protected([sys.executable, "acceptance_d2_5_2.py"],
                             ["D2-5-2 RESULT: 18/18 PASSED"], "D2-5-2")
        _run_suite_protected([sys.executable, "acceptance_d2_5_3.py"],
                             ["D2-5-3 RESULT: 15/15 PASSED"], "D2-5-3")
        _run_suite_protected(["node", "frontend_submit_lock_test.mjs"],
                             ["FRONTEND SUBMIT LOCK: 3/3 PASSED"], "frontend submit lock")
        _run_suite_protected([sys.executable, "acceptance_d2_4.py"],
                             ["OFFLINE_STATIC: PASS", "OFFLINE_REGRESSION: PASS", "OFFLINE: PASS",
                              "LIVE: SKIPPED", "D2-4-S4: OFFLINE PASS / LIVE PENDING"], "D2-4 offline")
        _run_suite_protected([sys.executable, "acceptance_d2_5_4.py"],
                             ["D2-5-4 RESULT: 8/8 PASSED"], "D2-5-4")
    finally:
        for key, path in (("b1", B1_HASHES), ("g", G_HASHES), ("f", F_HASHES), ("a", A_HASHES)):
            blob = _snapshots[key]
            if not path.exists() or path.read_bytes() != blob:
                path.write_bytes(blob)
    assert B1_HASHES.read_bytes() == _snapshots["b1"], "B1 冻结记录被改动"
    assert G_HASHES.read_bytes() == _snapshots["g"], "G 冻结记录被改动"
    assert F_HASHES.read_bytes() == _snapshots["f"], "F 冻结记录被改动"
    assert A_HASHES.read_bytes() == _snapshots["a"], "A 冻结记录被改动"

    for rel in MODIFIED_FILES:
        assert _hash_file(HERE / rel) == payload["modified_files"][rel]["current"], f"{rel} 在回归中被改动"
    assert _hash_file(HERE / NEW_FILES[0]) == payload["new_files"][NEW_FILES[0]]["current"]


_snapshots: dict = {}


def _snapshot_records() -> None:
    _snapshots["b1"] = B1_HASHES.read_bytes()
    _snapshots["g"] = G_HASHES.read_bytes()
    _snapshots["f"] = F_HASHES.read_bytes()
    _snapshots["a"] = A_HASHES.read_bytes()


def main():
    frontend_only = "--frontend-only" in sys.argv
    check("D01_entry_and_reset", t01_entry_and_reset)
    check("D02_form_counting_and_submit_body", t02_form_counting_and_submit_body)
    check("D03_import_result_wording", t03_import_result_wording)
    check("D04_import_errors_keep_content", t04_import_errors_keep_content)
    check("D05_import_list", t05_import_list)
    check("D06_review_rendering", t06_review_rendering)
    check("D07_review_confirm_and_terminal", t07_review_confirm_and_terminal)
    check("D08_review_conflict_and_not_found", t08_review_conflict_and_not_found)
    check("D09_filters_and_no_radio", t09_filters_and_no_radio)
    check("D10_export_scope_and_plain_path", t10_export_scope_and_plain_path)
    check("D11_xss_escaping", t11_xss_escaping)
    check("D12_read_paths_no_post", t12_read_paths_no_post)
    check("D13_static_resources_and_css_scope", t13_static_resources_and_css_scope)
    check("D14_error_text_no_original", t14_error_text_no_original)
    check("D15_no_write_kb_wording", t15_no_write_kb_wording)
    if frontend_only:
        print(f"D2-6-D FRONTEND: {len(results)}/15 PASSED")
        return
    _snapshot_records()
    check("D16_frozen_hashes_and_regression", t16_frozen_hashes_and_regression)
    print(f"D2-6-D RESULT: {len(results)}/16 PASSED")


if __name__ == "__main__":
    main()
