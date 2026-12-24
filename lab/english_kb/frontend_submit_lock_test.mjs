import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const code = fs.readFileSync(new URL("./frontend/app.js", import.meta.url), "utf8");

function makeElement() {
  return {
    innerHTML: "",
    textContent: "",
    classList: { remove() {}, add() {} },
    listeners: {},
    addEventListener(type, fn) {
      this.listeners[type] = fn;
    },
  };
}

const app = makeElement();
const modeBadge = makeElement();
const brandHome = makeElement();
const ctx = vm.createContext({
  document: {
    getElementById(id) {
      if (id === "app") return app;
      if (id === "modeBadge") return modeBadge;
      if (id === "brandHome") return brandHome;
      throw new Error("unexpected id " + id);
    },
  },
  window: {
    crypto: { randomUUID: () => "att-fixed-uuid-12345678" },
    addEventListener() {},
  },
  AbortSignal: { timeout: () => ({}) },
  fetch: () => Promise.reject(new Error("fetch not expected in this test")),
  console,
  setTimeout,
  clearTimeout,
});
vm.runInContext(code, ctx);

const baseStory = {
  story_id: "story_test",
  version: 1,
  title: "桃园结义",
  word_count: 3,
  text: "A B C.",
  new_words: [],
  questions: [
    { question_id: "q1", question: "Q1?", options: ["A", "B"] },
    { question_id: "q2", question: "Q2?", options: ["A", "B"] },
    { question_id: "q3", question: "Q3?", options: ["A", "B"] },
  ],
};
const baseAttempt = "att-fixed-uuid-12345678";

function setReadingState() {
  app.innerHTML = "";
  vm.runInContext(
    `state.story = ${JSON.stringify(baseStory)};
     state.answers = { q1: "A", q2: "A", q3: "A" };
     state.attemptId = ${JSON.stringify(baseAttempt)};
     state.result = null;
     state.submitting = false;
     state.submitError = "";
     renderRead();`,
    ctx
  );
}

// 1. 提交期间选项 disabled、返回按钮 disabled、答案与 attempt_id 不被改动、首页入口不跳走
setReadingState();
let resolvers = [];
let fetchCalls = 0;
ctx.fetch = (url, options) => {
  if (String(url).includes("/history")) {
    return Promise.resolve({ ok: true, status: 200, json: async () => ({ ok: true, attempts: [] }) });
  }
  fetchCalls += 1;
  return new Promise((resolve) => resolvers.push({ resolve, url, options }));
};
const firstRender = app.innerHTML;
assert.match(firstRender, /<input type="radio"/);
assert.equal((firstRender.match(/<input type="radio"[^>]*\bdisabled\b/g) || []).length, 0);
assert.doesNotMatch(firstRender, /data-action="home"[^>]*\bdisabled\b/);

const pending = vm.runInContext("submitAnswers()", ctx);
assert.equal(vm.runInContext("state.submitting", ctx), true);
const lockedHtml = app.innerHTML;
assert.equal((lockedHtml.match(/<input type="radio"/g) || []).length, 6);
assert.equal((lockedHtml.match(/<input type="radio"[^>]*\bdisabled\b/g) || []).length, 6);
assert.match(lockedHtml, /data-action="home"[^>]*\bdisabled\b/);
assert.match(lockedHtml, /正在提交…/);

const before = vm.runInContext("({answers: {...state.answers}, attemptId: state.attemptId, storyId: state.story && state.story.story_id})", ctx);
vm.runInContext("onAnswerSelected('q1', 'B')", ctx);
const after = vm.runInContext("({answers: {...state.answers}, attemptId: state.attemptId, storyId: state.story && state.story.story_id})", ctx);
assert.deepEqual(after, before);

// 提交期间点品牌首页入口，不应离开阅读页
brandHome.listeners.click();
assert.ok(vm.runInContext("state.story !== null", ctx));
assert.equal(vm.runInContext("state.story.story_id", ctx), "story_test");

const pendingCall = resolvers.shift();
assert.ok(pendingCall);
assert.match(pendingCall.url, /\/api\/reading\/answers$/);
const requestBody = JSON.parse(pendingCall.options.body);
assert.equal(requestBody.attempt_id, baseAttempt);
assert.deepEqual(requestBody.answers.map((item) => item.selected_option), ["A", "A", "A"]);
pendingCall.resolve({
  ok: true,
  status: 200,
  json: async () => ({
    ok: true,
    attempt: {
      score: 3,
      total: 3,
      results: [],
      story_title: "桃园结义",
      submitted_at: "2026-12-24T13:24:00+08:00",
    },
  }),
});
await pending;
assert.equal(vm.runInContext("state.submitting", ctx), false);
assert.equal(vm.runInContext("state.result.score", ctx), 3);
assert.match(app.innerHTML, /3 \/ 3/);

// 2. 提交失败后恢复答题能力，显示错误信息
setReadingState();
let rejectPending;
ctx.fetch = () => new Promise((_resolve, reject) => { rejectPending = reject; });
const failing = vm.runInContext("submitAnswers()", ctx);
assert.equal(vm.runInContext("state.submitting", ctx), true);
assert.match(app.innerHTML, /正在提交…/);
rejectPending(new TypeError("simulated network failure"));
await failing;
assert.equal(vm.runInContext("state.submitting", ctx), false);
assert.ok(vm.runInContext("state.submitError", ctx));
assert.equal((app.innerHTML.match(/<input type="radio"[^>]*\bdisabled\b/g) || []).length, 0);
assert.doesNotMatch(app.innerHTML, /data-action="home"[^>]*\bdisabled\b/);
assert.match(app.innerHTML, /error-banner submit-error/);
assert.match(app.innerHTML, /提交答案/);

// 3. 提交中触发 onAnswerSelected 即使收到异常值也不改状态（防御性检查）
setReadingState();
ctx.fetch = () => new Promise(() => {});
vm.runInContext("submitAnswers()", ctx);
const snapshot = vm.runInContext("({answers: {...state.answers}, attemptId: state.attemptId})", ctx);
vm.runInContext("onAnswerSelected('q2', 'B')", ctx);
assert.deepEqual(vm.runInContext("({answers: {...state.answers}, attemptId: state.attemptId})", ctx), snapshot);

console.log("FRONTEND SUBMIT LOCK: 3/3 PASSED");