"use strict";

const API = "/api/reading";
const app = document.getElementById("app");
const modeBadge = document.getElementById("modeBadge");
const brandHome = document.getElementById("brandHome");

const state = {
  mode: null,
  view: "home",
  scenes: [],
  stories: [],
  loading: false,
  error: "",
  story: null,
  history: [],
  answers: {},
  attemptId: null,
  result: null,
  resultStory: null,
  submitting: false,
  submitError: "",
  explain: {
    storyKey: "",
    kind: null,
    tokenIdx: null,
    sentIdx: null,
    word: "",
    sentence: "",
    needContext: false,
    loading: false,
    error: "",
    data: null,
    showTranslation: false,
  },
  profile: {
    loaded: false,
    avatarId: "scholar_1",
    themeId: "paper",
    companionId: "owl",
    stars: 0,
    starRule: "",
    options: { avatars: [], themes: [], companions: [] },
    panelOpen: false,
    saving: false,
    error: "",
    countedAttemptId: null,
  },
  report: {
    loaded: false,
    loading: false,
    days: null,
    data: null,
    error: "",
  },
};

function freshExplain(storyKey) {
  return {
    storyKey: storyKey || "",
    kind: null,
    tokenIdx: null,
    sentIdx: null,
    word: "",
    sentence: "",
    needContext: false,
    loading: false,
    error: "",
    data: null,
    showTranslation: false,
  };
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function newAttemptId() {
  if (window.crypto && typeof window.crypto.randomUUID === "function") {
    return window.crypto.randomUUID();
  }
  return "att_" + Date.now() + "_" + Math.random().toString(16).slice(2, 12);
}

// --- 第二阶段 B1：阅读查词与句子讲解（token_idx / sent_idx 必须与服务端同口径） ---
function normalizeApostrophes(text) {
  return String(text ?? "").replaceAll("\u2019", "'").replaceAll("\u2018", "'");
}

function tokenizeForExplain(text) {
  const norm = normalizeApostrophes(text);
  const tokens = [];
  const re = /[A-Za-z]+(?:'[A-Za-z]+)?/g;
  let match;
  let index = 0;
  while ((match = re.exec(norm)) !== null) {
    tokens.push({ index, surface: match[0], start: match.index, end: match.index + match[0].length });
    index += 1;
  }
  return { norm, tokens };
}

function isExplainSpace(ch) {
  return ch === " " || ch === "\t" || ch === "\r" || ch === "\n" || /\s/.test(ch);
}

function pushSentenceSpan(out, norm, start, end) {
  let s = start;
  let e = end;
  while (s < e && isExplainSpace(norm[s])) s += 1;
  while (e > s && isExplainSpace(norm[e - 1])) e -= 1;
  if (e > s) out.push({ index: out.length, text: norm.slice(s, e), start: s, end: e });
}

function sentenceSpansForExplain(norm) {
  const out = [];
  let bufStart = 0;
  for (let i = 0; i < norm.length; i += 1) {
    const ch = norm[i];
    if (ch === "." || ch === "!" || ch === "?") {
      const next = i + 1 < norm.length ? norm[i + 1] : "";
      if (next === "" || next === " " || next === "\t" || next === "\r" || next === "\n") {
        pushSentenceSpan(out, norm, bufStart, i + 1);
        bufStart = i + 1;
      }
    }
  }
  pushSentenceSpan(out, norm, bufStart, norm.length);
  return out;
}

function escapeWithBreaks(value) {
  return escapeHtml(value).replaceAll("\n", "<br>");
}

function renderStoryText(text) {
  const { norm, tokens } = tokenizeForExplain(text);
  const sentences = sentenceSpansForExplain(norm);
  let html = "";
  let cursor = 0;
  for (const sentence of sentences) {
    if (sentence.start > cursor) html += escapeWithBreaks(norm.slice(cursor, sentence.start));
    let inner = "";
    let pos = sentence.start;
    for (const token of tokens) {
      if (token.start < sentence.start || token.end > sentence.end) continue;
      if (token.start > pos) inner += escapeWithBreaks(norm.slice(pos, token.start));
      inner += `<span class="explain-token" data-action="explain-word" data-token-idx="${token.index}" data-word="${escapeHtml(token.surface)}">${escapeHtml(token.surface)}</span>`;
      pos = token.end;
    }
    if (pos < sentence.end) inner += escapeWithBreaks(norm.slice(pos, sentence.end));
    const attrSentence = sentence.text.replaceAll("\n", " ");
    html += `<span class="explain-sentence" data-action="explain-sentence" data-sent-idx="${sentence.index}" data-sentence="${escapeHtml(attrSentence)}">${inner}</span>`;
    cursor = sentence.end;
  }
  if (cursor < norm.length) html += escapeWithBreaks(norm.slice(cursor));
  return html;
}

function explainSourceLabel(source) {
  if (source === "glossary") return "本地词库 · 人物地名";
  if (source === "local") return "本地词库";
  return "AI 讲解";
}

function renderExplainPanel() {
  const ex = state.explain;
  if (!ex || !ex.kind) {
    return `
      <section class="explain-panel card explain-empty">
        <p class="explain-hint">点一个单词看释义；想听整句讲解，可以点句号，或点单词后再点「讲这句话」。</p>
      </section>`;
  }
  if (ex.loading) {
    return `
      <section class="explain-panel card" aria-live="polite">
        <p class="explain-hint">正在讲解…</p>
      </section>`;
  }
  if (ex.error) {
    return `
      <section class="explain-panel card" aria-live="polite">
        <div class="error-banner explain-error" role="alert">${escapeHtml(ex.error)}</div>
        <div class="explain-actions">
          <button class="secondary-btn" type="button" data-action="explain-retry">再试一次</button>
          <button class="secondary-btn" type="button" data-action="explain-close">关闭</button>
        </div>
      </section>`;
  }
  const data = ex.data || {};
  if (ex.kind === "word") {
    const posLine = data.pos ? `<span class="explain-pos">${escapeHtml(data.pos)}</span>` : "";
    const contextLine = data.context_meaning_zh
      ? `<p class="explain-line"><span class="label">这句话里的意思：</span>${escapeHtml(data.context_meaning_zh)}</p>`
      : "";
    const degradedLine = data.degraded
      ? `<p class="explain-degraded">AI 讲解暂时不可用，先给你词库里的解释。</p>`
      : "";
    const contextButton = data.context_meaning_zh || data.degraded
      ? ""
      : `<button class="secondary-btn" type="button" data-action="explain-context">这句话里的意思</button>`;
    return `
      <section class="explain-panel card" aria-live="polite">
        <div class="explain-head">
          <strong class="explain-word">${escapeHtml(data.lemma || ex.word)}</strong>
          ${posLine}
          <span class="explain-source">${escapeHtml(explainSourceLabel(data.source))}</span>
        </div>
        <p class="explain-line"><span class="label">释义：</span>${escapeHtml(data.meaning_zh || "")}</p>
        ${contextLine}
        ${degradedLine}
        <div class="explain-actions">
          ${contextButton}
          <button class="secondary-btn" type="button" data-action="explain-sentence-of-word">讲这句话</button>
          <button class="secondary-btn" type="button" data-action="explain-close">关闭</button>
        </div>
      </section>`;
  }
  const translation = ex.showTranslation
    ? `<p class="explain-line"><span class="label">翻译：</span>${escapeHtml(data.translation_zh || "")}</p>`
    : "";
  return `
    <section class="explain-panel card" aria-live="polite">
      <p class="explain-line"><span class="label">这句话在讲：</span>${escapeHtml(data.explanation_zh || "")}</p>
      ${translation}
      <div class="explain-actions">
        <button class="secondary-btn" type="button" data-action="explain-toggle-translation">${ex.showTranslation ? "收起翻译" : "看翻译"}</button>
        <button class="secondary-btn" type="button" data-action="explain-close">关闭</button>
      </div>
    </section>`;
}

function explainErrorMessage(err) {
  if (err && err.code === "network_error") return "网络暂时不可用，讲解没有成功，可以再试一次。";
  return (err && err.message) || "讲解暂时失败，可以再试一次。";
}

async function explainWord(tokenIdx, word, needContext) {
  if (state.submitting || !state.story) return;
  const story = state.story;
  state.explain = {
    ...freshExplain(state.explain.storyKey),
    kind: "word",
    tokenIdx,
    word,
    needContext: !!needContext,
    loading: true,
  };
  renderRead();
  try {
    const data = await apiFetch("/explain/word", {
      method: "POST",
      body: JSON.stringify({
        story_id: story.story_id,
        story_version: story.version,
        token_idx: tokenIdx,
        word,
        need_context: !!needContext,
      }),
    });
    state.explain.loading = false;
    state.explain.error = "";
    state.explain.data = data;
    renderRead();
  } catch (err) {
    state.explain.loading = false;
    state.explain.data = null;
    state.explain.error = explainErrorMessage(err);
    renderRead();
  }
}

async function explainSentence(sentIdx, sentence) {
  if (state.submitting || !state.story) return;
  const story = state.story;
  state.explain = {
    ...freshExplain(state.explain.storyKey),
    kind: "sentence",
    sentIdx,
    sentence,
    loading: true,
  };
  renderRead();
  try {
    const data = await apiFetch("/explain/sentence", {
      method: "POST",
      body: JSON.stringify({
        story_id: story.story_id,
        story_version: story.version,
        sent_idx: sentIdx,
        sentence,
      }),
    });
    state.explain.loading = false;
    state.explain.error = "";
    state.explain.data = data;
    state.explain.showTranslation = false;
    renderRead();
  } catch (err) {
    state.explain.loading = false;
    state.explain.data = null;
    state.explain.error = explainErrorMessage(err);
    renderRead();
  }
}

async function apiFetch(path, options = {}) {
  let response;
  try {
    response = await fetch(API + path, {
      ...options,
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      signal: AbortSignal.timeout(150000),
    });
  } catch (err) {
    const e = new Error("网络暂时不可用，本次没有生成故事，请稍后再试。");
    e.code = "network_error";
    throw e;
  }
  let data = null;
  try {
    data = await response.json();
  } catch (err) {
    data = null;
  }
  if (!response.ok || !data || data.ok === false) {
    const error = new Error((data && data.error && data.error.message_zh) || "服务暂时不可用，请稍后再试。");
    error.code = (data && data.error && data.error.code) || "unknown_error";
    error.status = response.status;
    throw error;
  }
  return data;
}

async function refreshStories() {
  const data = await apiFetch("/stories");
  state.stories = data.stories || [];
}

async function refreshHistory() {
  const data = await apiFetch("/history");
  state.history = data.attempts || [];
}

async function init() {
  try {
    const [sceneData] = await Promise.all([apiFetch("/scenes"), refreshStories(), refreshHistory()]);
    state.mode = sceneData.mode || "fake";
    state.scenes = sceneData.scenes || [];
    renderMode();
    renderHome();
  } catch (err) {
    app.innerHTML = `<div class="error-banner">${escapeHtml(err.message)}</div>`;
    return;
  }
  try {
    await refreshProfile();
  } catch (err) {
    // 个性化读取失败不阻塞首页
  }
  if (!state.story && !state.result) renderHome();
}

// --- 第二阶段 G：个性化基础（头像 / 主题 / 伙伴 / 星星） ---
// 头像与伙伴只用前端内置静态模板按白名单 ID 渲染，绝不插入服务端返回的任意 SVG/HTML。
const PROFILE_THEME_IDS = ["paper", "bamboo", "night"];

const AVATAR_TEMPLATES = {
  scholar_1: { glyph: "书", color: "#147d78" },
  scholar_2: { glyph: "武", color: "#c94b4b" },
  scholar_3: { glyph: "谋", color: "#237a57" },
  scholar_4: { glyph: "画", color: "#e7a53a" },
  scholar_5: { glyph: "乐", color: "#7a5cc4" },
  scholar_6: { glyph: "游", color: "#2b6cb0" },
};

const COMPANION_TEMPLATES = {
  owl: { glyph: "鸮", color: "#8a5a0a", line: "慢慢读，读懂比读快更重要。" },
  fox: { glyph: "狐", color: "#c05621", line: "遇到不认识的词，点一下就好。" },
  panda: { glyph: "熊", color: "#2f7a4a", line: "读完答三道题，星星会变多哦。" },
};

function profileBadgeSvg(kind, id) {
  const table = kind === "avatar" ? AVATAR_TEMPLATES : COMPANION_TEMPLATES;
  const tpl = Object.prototype.hasOwnProperty.call(table, id) ? table[id] : null;
  const glyph = tpl ? tpl.glyph : "？";
  const color = tpl ? tpl.color : "#667085";
  return `<svg class="profile-badge-svg" viewBox="0 0 48 48" aria-hidden="true">` +
    `<circle cx="24" cy="24" r="22" fill="${color}"></circle>` +
    `<text x="24" y="31" text-anchor="middle" font-size="20" fill="#ffffff">${glyph}</text></svg>`;
}

function companionLine(id) {
  const tpl = Object.prototype.hasOwnProperty.call(COMPANION_TEMPLATES, id) ? COMPANION_TEMPLATES[id] : null;
  return tpl ? tpl.line : "";
}

function applyTheme(themeId) {
  const id = PROFILE_THEME_IDS.includes(themeId) ? themeId : "paper";
  const root = document.documentElement;
  if (root && typeof root.setAttribute === "function") {
    root.setAttribute("data-theme", id);
    if (root.dataset) root.dataset.theme = id;
  }
  return id;
}

function applyProfile(data) {
  const p = state.profile;
  if (!data || typeof data !== "object") return;
  p.loaded = true;
  if (typeof data.avatar_id === "string") p.avatarId = data.avatar_id;
  if (typeof data.theme_id === "string") p.themeId = data.theme_id;
  if (typeof data.companion_id === "string") p.companionId = data.companion_id;
  if (typeof data.stars === "number") p.stars = data.stars;
  if (typeof data.star_rule === "string") p.starRule = data.star_rule;
  if (data.options && typeof data.options === "object") {
    p.options = {
      avatars: Array.isArray(data.options.avatars) ? data.options.avatars : [],
      themes: Array.isArray(data.options.themes) ? data.options.themes : [],
      companions: Array.isArray(data.options.companions) ? data.options.companions : [],
    };
  }
  p.error = "";
  applyTheme(p.themeId);
}

async function refreshProfile() {
  try {
    const data = await apiFetch("/profile");
    applyProfile(data);
  } catch (err) {
    state.profile.error = err.message || "个性化设置暂时读取失败。";
  }
}

async function saveProfile(fields) {
  if (state.profile.saving) return;
  state.profile.saving = true;
  state.profile.error = "";
  if (!state.story && !state.result) renderHome();
  try {
    const data = await apiFetch("/profile", { method: "POST", body: JSON.stringify(fields) });
    state.profile.saving = false;
    applyProfile(data);
  } catch (err) {
    state.profile.saving = false;
    state.profile.error = err.message || "保存失败，请再试一次。";
  }
  if (!state.story && !state.result) renderHome();
}

function renderProfilePanel() {
  const p = state.profile;
  const groups = [
    { key: "avatars", field: "avatar_id", title: "头像", current: p.avatarId, kind: "avatar" },
    { key: "themes", field: "theme_id", title: "主题", current: p.themeId, kind: "theme" },
    { key: "companions", field: "companion_id", title: "伙伴", current: p.companionId, kind: "companion" },
  ];
  const blocks = groups.map((g) => {
    const list = (p.options && p.options[g.key]) || [];
    if (!list.length) {
      return `<div class="profile-group"><span class="profile-group-title">${g.title}</span>` +
        `<span class="submit-hint">正在读取可选项…</span></div>`;
    }
    const choices = list.map((item) => {
      const id = String(item && item.id ? item.id : "");
      const label = escapeHtml(item && item.label_zh ? item.label_zh : id);
      const selected = id === g.current;
      const badge = g.kind === "theme" ? "" : profileBadgeSvg(g.kind, id);
      return `<button type="button" class="profile-choice${selected ? " selected" : ""}"` +
        ` data-action="profile-pick" data-field="${g.field}" data-value="${escapeHtml(id)}"` +
        `${p.saving ? " disabled" : ""}>${badge}<span>${label}</span></button>`;
    }).join("");
    return `<div class="profile-group"><span class="profile-group-title">${g.title}</span>` +
      `<div class="profile-choices">${choices}</div></div>`;
  }).join("");
  return `<div class="profile-panel" data-profile-panel>${blocks}` +
    `${p.saving ? `<div class="submit-hint">正在保存…</div>` : ""}</div>`;
}

function renderProfileCard() {
  const p = state.profile;
  return `
    <section class="profile-card card" data-profile-card>
      <div class="profile-main">
        <span class="profile-badge">${profileBadgeSvg("avatar", p.avatarId)}</span>
        <span class="profile-badge">${profileBadgeSvg("companion", p.companionId)}</span>
        <div class="profile-meta">
          <div class="profile-stars">⭐ ${escapeHtml(p.stars)} 颗星</div>
          <div class="profile-rule">${escapeHtml(p.starRule || "每答对 1 题得 1 颗星")}</div>
        </div>
        <button class="secondary-btn" type="button" data-action="profile-toggle">
          ${p.panelOpen ? "收起" : "换一换"}
        </button>
      </div>
      ${p.error ? `<div class="error-banner profile-error" role="alert">${escapeHtml(p.error)}</div>` : ""}
      ${p.panelOpen ? renderProfilePanel() : ""}
    </section>`;
}

function renderMode() {
  if (!state.mode) return;
  modeBadge.classList.remove("hidden");
  if (state.mode === "fake") {
    modeBadge.textContent = "演示模式 · FakeLLM";
    modeBadge.classList.remove("live");
  } else {
    modeBadge.textContent = "真实模型模式";
    modeBadge.classList.add("live");
  }
}

function renderHome() {
  const sceneCards = state.scenes.map((scene) => {
    const people = (scene.characters || []).map((c) => c.zh || c.canonical).join("、");
    const places = (scene.places || []).map((p) => p.zh || p.canonical).join("、");
    return `
      <article class="scene-card card">
        <span class="scene-tag">三国情节</span>
        <h4>${escapeHtml(scene.title_zh)}</h4>
        <div class="scene-people">人物：${escapeHtml(people || "—")}<br>地点：${escapeHtml(places || "—")}</div>
        <button type="button" data-action="generate-scene" data-scene="${escapeHtml(scene.scene_id)}"
          ${state.loading ? "disabled" : ""}>
          ${state.loading ? "正在生成故事…" : "选这个情节 · 生成故事"}
        </button>
      </article>`;
  }).join("");

  const storyRows = state.stories.length
    ? state.stories.map((story) => `
        <div class="story-row card">
          <div>
            <h4>${escapeHtml(story.title)} <span class="story-meta">· 第 ${escapeHtml(story.version)} 版</span></h4>
            <div class="story-meta">${escapeHtml(story.word_count)} 词 · 生成于 ${escapeHtml((story.created_at || "").replace("T", " ").slice(0, 16))}</div>
          </div>
          <button class="secondary-btn" type="button" data-action="open-story"
            data-story-id="${escapeHtml(story.story_id)}" data-version="${escapeHtml(story.version)}">开始阅读</button>
        </div>`).join("")
    : `<div class="empty-state">还没有故事。选一个喜欢的三国情节，生成第一篇英文故事吧。</div>`;

  const historyRows = state.history.length
    ? state.history.map((item) => `
        <div class="story-row history-row card">
          <div>
            <h4>${escapeHtml(item.story_title)} <span class="story-meta">· 第 ${escapeHtml(item.story_version)} 版</span></h4>
            <div class="story-meta">${escapeHtml((item.submitted_at || "").replace("T", " ").slice(0, 16))} · 得分 ${escapeHtml(item.score)} / ${escapeHtml(item.total)}</div>
          </div>
          <button class="secondary-btn" type="button" data-action="open-attempt"
            data-attempt-id="${escapeHtml(item.attempt_id)}">查看结果</button>
        </div>`).join("")
    : `<div class="empty-state">还没有阅读记录。读完一篇故事并提交答案后，这里会保存你的成绩。</div>`;

  app.innerHTML = `
    ${state.error ? `<div class="error-banner" role="alert">${escapeHtml(state.error)}</div>` : ""}
    ${renderProfileCard()}
    <div class="report-entry">
      <button class="secondary-btn" type="button" data-action="open-report">家长报告</button>
    </div>
    <section class="hero card">
      <div>
        <p class="eyebrow">今日阅读 · 英语故事</p>
        <h2>选一个三国故事，读一读，再答三道题</h2>
        <p>每次生成都会检查词汇和语法边界，只把合格的故事放进小书房；读完后用三道理解题看看自己读懂了多少。</p>
      </div>
      <div class="hero-note">${state.mode === "fake" ? "演示模式<br>无需密钥" : "真实模型<br>安全生成"}</div>
    </section>
    <div class="section-title"><h3>选一个情节</h3><span>共 ${state.scenes.length} 个</span></div>
    <section class="scene-grid">${sceneCards}</section>
    <div class="section-title"><h3>已生成的故事</h3><span>${state.stories.length} 篇</span></div>
    <section class="story-list">${storyRows}</section>
    <div class="section-title"><h3>我的阅读记录</h3><span>${state.history.length} 条</span></div>
    <section class="story-list history-list">${historyRows}</section>
  `;
}

async function generateScene(sceneId) {
  if (state.loading) return;
  state.loading = true;
  state.error = "";
  renderHome();
  try {
    const data = await apiFetch("/generate", {
      method: "POST",
      body: JSON.stringify({ scene_id: sceneId }),
    });
    state.loading = false;
    state.story = data.story;
    state.answers = {};
    state.attemptId = newAttemptId();
    state.result = null;
    state.resultStory = null;
    state.submitError = "";
    await refreshStories();
    renderRead();
  } catch (err) {
    state.loading = false;
    state.error = err.message;
    renderHome();
  }
}

async function openStory(storyId, version) {
  if (state.loading) return;
  state.loading = true;
  state.error = "";
  renderHome();
  try {
    const query = version ? `?version=${encodeURIComponent(version)}` : "";
    const data = await apiFetch(`/stories/${encodeURIComponent(storyId)}${query}`);
    state.loading = false;
    state.story = data.story;
    state.answers = {};
    state.attemptId = newAttemptId();
    state.result = null;
    state.resultStory = null;
    state.submitError = "";
    renderRead();
  } catch (err) {
    state.loading = false;
    state.error = err.message;
    renderHome();
  }
}

async function openAttempt(attemptId) {
  if (state.loading) return;
  state.loading = true;
  state.error = "";
  state.result = null;
  state.resultStory = null;
  renderHome();
  try {
    const data = await apiFetch(`/attempts/${encodeURIComponent(attemptId)}`);
    state.loading = false;
    state.result = data.attempt;
    state.resultStory = data.story;
    state.story = data.story;
    state.answers = {};
    state.submitError = "";
    renderResult();
  } catch (err) {
    state.loading = false;
    state.error = err.message;
    state.result = null;
    state.resultStory = null;
    renderHome();
  }
}

function renderRead() {
  const story = state.story;
  if (!story) {
    renderHome();
    return;
  }
  const storyKey = `${story.story_id}#v${story.version}`;
  if (!state.explain || state.explain.storyKey !== storyKey) {
    state.explain = freshExplain(storyKey);
  }
  const words = (story.new_words || []).length
    ? story.new_words.map((w) => `<span class="word-chip"><strong>${escapeHtml(w.word)}</strong> · ${escapeHtml(w.meaning)}</span>`).join("")
    : `<span class="submit-hint">这篇故事没有额外的新词卡片。</span>`;

  const answeredCount = story.questions.filter((q) => state.answers[q.question_id]).length;
  const total = story.questions.length;
  const questionCards = story.questions.map((q, idx) => {
    const selected = state.answers[q.question_id];
    const options = q.options.map((opt) => `
      <label class="option-item ${selected === opt ? "selected" : ""}">
        <input type="radio" name="${escapeHtml(q.question_id)}" value="${escapeHtml(opt)}"
          data-action="select-answer" data-question-id="${escapeHtml(q.question_id)}"
          ${selected === opt ? "checked" : ""} ${state.submitting ? "disabled" : ""}>
        <span>${escapeHtml(opt)}</span>
      </label>`).join("");
    return `
      <article class="question-card card">
        <p class="question-title"><span class="question-no">${idx + 1}</span>${escapeHtml(q.question)}</p>
        <div class="option-list">${options}</div>
      </article>`;
  }).join("");

  app.innerHTML = `
    <section class="read-header card">
      <button class="back-link" type="button" data-action="home" ${state.submitting ? "disabled" : ""}>← 返回小书房</button>
      <h2>${escapeHtml(story.title)} <span class="read-meta">第 ${escapeHtml(story.version)} 版</span></h2>
      <div class="read-meta"><span>${escapeHtml(story.word_count)} 词</span><span>3 道理解题</span></div>
      ${companionLine(state.profile.companionId) ? `<p class="companion-line">${escapeHtml(companionLine(state.profile.companionId))}</p>` : ""}
    </section>
    <div class="read-layout">
      <section>
        <article class="story-card card">
          <p class="story-text">${renderStoryText(story.text)}</p>
        </article>
        ${renderExplainPanel()}
        <section class="words-card card">
          <h4>故事里的新词</h4>
          <div class="word-chips">${words}</div>
        </section>
      </section>
      <section>
        <div class="section-title"><h3>理解题</h3><span>已选 ${answeredCount}/${total}</span></div>
        <div class="question-list">${questionCards}</div>
        ${state.submitError ? `<div class="error-banner submit-error" role="alert">${escapeHtml(state.submitError)}</div>` : ""}
        <div class="submit-row">
          <span class="submit-hint">${answeredCount === total ? "都选好了，可以提交啦" : `还差 ${total - answeredCount} 题`}</span>
          <button class="primary-btn" type="button" data-action="submit-answers"
            ${state.submitting || answeredCount !== total ? "disabled" : ""}>
            ${state.submitting ? "正在提交…" : "提交答案"}
          </button>
        </div>
      </section>
    </div>
  `;
}

function onAnswerSelected(questionId, value) {
  if (state.submitting || !state.story) return;
  state.answers[questionId] = value;
  state.attemptId = newAttemptId();
  state.submitError = "";
  renderRead();
}

async function submitAnswers() {
  if (state.submitting || !state.story) return;
  const story = state.story;
  const answers = story.questions.map((q) => ({
    question_id: q.question_id,
    selected_option: state.answers[q.question_id],
  }));
  if (answers.some((a) => !a.selected_option)) return;
  state.submitting = true;
  state.submitError = "";
  renderRead();
  try {
    const data = await apiFetch("/answers", {
      method: "POST",
      body: JSON.stringify({
        attempt_id: state.attemptId,
        story_id: story.story_id,
        story_version: story.version,
        answers,
      }),
    });
    state.submitting = false;
    state.result = data.attempt;
    state.resultStory = story;
    state.story = story;
    // 星星只读派生：本次新增得分在本地按 attempt_id 去重累加，下一次打开面板会以服务端为准重算
    const countedId = data.attempt && data.attempt.attempt_id;
    const gained = data.attempt && typeof data.attempt.score === "number" ? data.attempt.score : 0;
    if (countedId && state.profile.countedAttemptId !== countedId) {
      state.profile.stars = (state.profile.stars || 0) + gained;
      state.profile.countedAttemptId = countedId;
    }
    try {
      await refreshHistory();
    } catch (err) {
      // 结果已保存并展示；历史列表刷新失败不覆盖本次结果
    }
    renderResult();
  } catch (err) {
    state.submitting = false;
    state.submitError = err.message;
    if (err.code === "attempt_conflict") {
      state.attemptId = newAttemptId();
    }
    renderRead();
  }
}

function renderResult() {
  const result = state.result;
  if (!result) {
    renderHome();
    return;
  }
  const allRight = result.score === result.total;
  const cards = result.results.map((item, idx) => `
    <article class="result-card card ${item.is_correct ? "" : "wrong"}">
      <div class="result-top">
        <p class="question-title"><span class="question-no">${idx + 1}</span>${escapeHtml(item.question)}</p>
        <span class="result-badge ${item.is_correct ? "" : "wrong"}">${item.is_correct ? "答对了" : "答错了"}</span>
      </div>
      <p class="answer-line"><span class="label">我的选择：</span>${escapeHtml(item.selected_option)}</p>
      <p class="answer-line"><span class="label">正确答案：</span><span class="correct">${escapeHtml(item.correct_option)}</span></p>
      <div class="evidence-box"><strong>原文依据：</strong>${escapeHtml(item.evidence)}</div>
    </article>`).join("");

  app.innerHTML = `
    <section class="result-header card">
      <p class="eyebrow">本次阅读结果</p>
      <div class="score-big">${escapeHtml(result.score)} / ${escapeHtml(result.total)}</div>
      <div class="score-sub">${allRight ? "全部答对，真棒！" : "看看下面的原文依据，再读一遍会更清楚。"}</div>
      <div class="stars-line">⭐ 累计 ${escapeHtml(state.profile.stars)} 颗星</div>
    </section>
    <div class="section-title"><h3>${escapeHtml(result.story_title || "理解题结果")}</h3><span>提交于 ${escapeHtml((result.submitted_at || "").replace("T", " ").slice(0, 16))}</span></div>
    <section class="result-list">${cards}</section>
    <div class="result-actions">
      <button class="primary-btn" type="button" data-action="home">返回小书房</button>
      <button class="secondary-btn" type="button" data-action="reread">重新阅读</button>
    </div>
  `;
}

// --- 第二阶段 F：学习报告（纯读派生；不新增外部资源、不新增 radio） ---
const REPORT_WINDOWS = [
  { days: null, label: "全部" },
  { days: 7, label: "近 7 天" },
  { days: 30, label: "近 30 天" },
];

function reportWindowLabel(days) {
  if (days === null || days === undefined) return "全部时间";
  return `近 ${days} 天`;
}

function reportPercent(value) {
  if (value === null || value === undefined) return "—";
  return `${Math.round(value * 100)}%`;
}

function reportTime(value) {
  if (!value) return "—";
  return String(value).replace("T", " ").slice(0, 16);
}

function reportText(value) {
  if (value === null || value === undefined || value === "") return "—";
  return String(value);
}

function renderReportExplain(explain) {
  if (!explain || explain.available === false) {
    const reason = explain && explain.reason ? `（${explain.reason}）` : "";
    return `<div class="report-explain-unavailable">讲解缓存已损坏，查词统计暂不可用${escapeHtml(reason)}</div>`;
  }
  const words = (explain.top_words || []).map((item) =>
    `<span class="report-word">${escapeHtml(item.word)} × ${escapeHtml(item.count)}</span>`).join("");
  return `
    <div class="report-explain">
      <div>查词 ${escapeHtml(explain.word_lookups)} 次 · 句子讲解 ${escapeHtml(explain.sentence_explains)} 次</div>
      <div class="report-words">${words || "还没有查词记录"}</div>
      <div class="report-note">${escapeHtml(explain.note || "")}</div>
    </div>`;
}

function renderReport() {
  const rep = state.report;
  const data = rep.data;
  const windowButtons = REPORT_WINDOWS.map((w) => {
    const active = rep.days === w.days;
    const daysAttr = w.days === null ? "" : String(w.days);
    return `<button type="button" class="secondary-btn report-window-btn${active ? " active" : ""}"
      data-action="report-window" data-days="${escapeHtml(daysAttr)}"${rep.loading ? " disabled" : ""}>${escapeHtml(w.label)}</button>`;
  }).join("");

  let body = "";
  if (rep.error) {
    body = `
      <div class="report-error error-banner" role="alert">${escapeHtml(rep.error)}</div>
      <div class="report-actions">
        <button class="secondary-btn" type="button" data-action="report-retry">重新读取</button>
      </div>`;
  } else if (!data) {
    body = `<div class="loading-card">正在整理学习报告…</div>`;
  } else {
    const ov = data.overview || {};
    const notes = data.notes || {};
    const profile = data.profile || {};
    const daily = data.daily || [];
    const maxAttempts = Math.max(1, ...daily.map((d) => Number(d.attempts) || 0));
    const bars = daily.map((d) => {
      const height = Math.max(6, Math.round(((Number(d.attempts) || 0) / maxAttempts) * 100));
      return `
        <div class="report-bar-wrap" title="${escapeHtml(d.date)}：${escapeHtml(d.attempts)} 次">
          <div class="report-bar" style="height:${height}%"></div>
          <div class="report-bar-label">${escapeHtml(String(d.date).slice(5))}</div>
        </div>`;
    }).join("");
    const storyRows = (data.stories || []).map((s) => `
      <tr>
        <td>${escapeHtml(reportText(s.story_title || s.story_key))}</td>
        <td>${escapeHtml(s.attempts)}</td>
        <td>${escapeHtml(s.best_score)} / ${escapeHtml(s.total)}</td>
        <td>${escapeHtml(s.last_score)} / ${escapeHtml(s.total)}</td>
        <td>${escapeHtml(reportText(s.word_count))}</td>
        <td>${escapeHtml(reportTime(s.last_submitted_at))}</td>
      </tr>`).join("");
    const wrongItems = (data.wrong_questions || []).map((w) => `
      <li class="report-wrong-item">
        <div class="report-wrong-q">${escapeHtml(w.question_text || "（题目已不在书库里）")}</div>
        <div class="report-wrong-meta">${escapeHtml(w.story_key)} · 答错 ${escapeHtml(w.wrong_count)} 次 / 共答 ${escapeHtml(w.answered_count)} 次
          · 最近选择 ${escapeHtml(reportText(w.last_selected_option))} · 正确答案 ${escapeHtml(reportText(w.correct_option))}</div>
      </li>`).join("");
    body = `
      <section class="report-cards">
        <div class="report-card card"><div class="report-card-label">阅读次数</div><div class="report-card-value">${escapeHtml(ov.attempts)}</div></div>
        <div class="report-card card"><div class="report-card-label">正确率</div><div class="report-card-value">${escapeHtml(reportPercent(ov.accuracy))}</div></div>
        <div class="report-card card"><div class="report-card-label">读过的故事</div><div class="report-card-value">${escapeHtml(ov.stories_read)}</div></div>
        <div class="report-card card"><div class="report-card-label">阅读词数</div><div class="report-card-value">${escapeHtml(reportText(ov.words_read))}</div></div>
        <div class="report-card card"><div class="report-card-label">⭐ 星星</div><div class="report-card-value">${escapeHtml(profile.stars)}</div></div>
        <div class="report-card card"><div class="report-card-label">最近阅读</div><div class="report-card-value">${escapeHtml(reportTime(ov.last_submitted_at))}</div></div>
      </section>
      <section class="report-notes card">
        <div>${escapeHtml(notes.undated || "")}</div>
        <div>${escapeHtml(notes.explain || "")}</div>
        <div>${escapeHtml(notes.stars || "")}</div>
        <div>时间无效的记录：${escapeHtml(ov.undated_attempts)} 条（不计入上面的统计）</div>
      </section>
      <div class="section-title"><h3>每日阅读</h3><span>${escapeHtml(daily.length)} 天</span></div>
      <section class="report-bars card">${bars || `<div class="empty-state">这个时间段还没有阅读记录。</div>`}</section>
      <div class="section-title"><h3>故事明细</h3><span>${escapeHtml((data.stories || []).length)} 篇</span></div>
      <section class="card report-table-wrap">
        ${storyRows
          ? `<table class="report-table">
              <thead><tr><th>故事</th><th>次数</th><th>最好成绩</th><th>最近成绩</th><th>词数</th><th>最近阅读</th></tr></thead>
              <tbody>${storyRows}</tbody>
            </table>`
          : `<div class="empty-state">这个时间段还没有阅读记录。</div>`}
      </section>
      <div class="section-title"><h3>错题清单</h3><span>${escapeHtml((data.wrong_questions || []).length)} 题</span></div>
      <section class="card">
        <ul class="report-wrong-list">${wrongItems || `<li class="empty-state">这个时间段没有错题。</li>`}</ul>
      </section>
      <div class="section-title"><h3>查词与讲解</h3><span>累计</span></div>
      <section class="card">${renderReportExplain(data.explain)}</section>`;
  }

  app.innerHTML = `
    <section class="report-view" data-report-view>
      <div class="section-title"><h3>家长报告</h3><span>${escapeHtml(reportWindowLabel(rep.days))}</span></div>
      <div class="report-window-bar">${windowButtons}</div>
      ${body}
      <div class="report-actions">
        <button class="primary-btn" type="button" data-action="home">返回小书房</button>
      </div>
    </section>`;
}

async function openReport(days) {
  state.view = "report";
  state.report.days = days === undefined ? null : days;
  state.report.loading = true;
  state.report.error = "";
  renderReport();
  try {
    const query = state.report.days === null ? "" : `?days=${state.report.days}`;
    const data = await apiFetch("/report" + query);
    state.report.data = data;
    state.report.loaded = true;
    state.report.error = "";
  } catch (err) {
    state.report.data = null;
    state.report.loaded = false;
    state.report.error = (err && err.message) || "报告暂时无法读取，请稍后再试。";
  } finally {
    state.report.loading = false;
    if (state.view === "report") renderReport();
  }
}

app.addEventListener("click", (event) => {
  if (state.submitting) return;
  const target = event.target.closest("[data-action]");
  if (!target) return;
  const action = target.dataset.action;
  if (action === "generate-scene") generateScene(target.dataset.scene);
  else if (action === "open-story") openStory(target.dataset.storyId, target.dataset.version);
  else if (action === "open-attempt") openAttempt(target.dataset.attemptId);
  else if (action === "home") {
    state.error = "";
    state.view = "home";
    state.story = null;
    state.result = null;
    state.resultStory = null;
    renderHome();
  } else if (action === "reread") {
    state.story = state.resultStory || state.story;
    state.answers = {};
    state.attemptId = newAttemptId();
    state.result = null;
    state.submitError = "";
    renderRead();
  } else if (action === "submit-answers") submitAnswers();
  else if (action === "explain-word") explainWord(Number(target.dataset.tokenIdx), target.dataset.word || "", false);
  else if (action === "explain-sentence") explainSentence(Number(target.dataset.sentIdx), target.dataset.sentence || "");
  else if (action === "explain-sentence-of-word") {
    const ex = state.explain;
    if (ex && ex.kind === "word" && typeof app.querySelector === "function") {
      const tokenEl = app.querySelector(`.explain-token[data-token-idx="${ex.tokenIdx}"]`);
      const sentEl = tokenEl && tokenEl.closest(".explain-sentence");
      if (sentEl) explainSentence(Number(sentEl.dataset.sentIdx), sentEl.dataset.sentence || "");
    }
  }
  else if (action === "explain-context") {
    const ex = state.explain;
    if (ex && ex.kind === "word" && ex.tokenIdx !== null) explainWord(ex.tokenIdx, ex.word, true);
  } else if (action === "explain-retry") {
    const ex = state.explain;
    if (ex && ex.kind === "word") explainWord(ex.tokenIdx, ex.word, ex.needContext);
    else if (ex && ex.kind === "sentence") explainSentence(ex.sentIdx, ex.sentence);
  } else if (action === "explain-toggle-translation") {
    state.explain.showTranslation = !state.explain.showTranslation;
    renderRead();
  } else if (action === "explain-close") {
    state.explain = freshExplain(state.explain.storyKey);
    renderRead();
  } else if (action === "profile-toggle") {
    state.profile.panelOpen = !state.profile.panelOpen;
    state.profile.error = "";
    renderHome();
    if (state.profile.panelOpen) {
      refreshProfile().then(() => {
        if (!state.story && !state.result) renderHome();
      });
    }
  } else if (action === "profile-pick") {
    const field = target.dataset.field;
    const value = target.dataset.value;
    if (field && value) saveProfile({ [field]: value });
  } else if (action === "open-report") {
    openReport(null);
  } else if (action === "report-window") {
    const raw = target.dataset.days;
    openReport(raw === "" || raw === undefined ? null : Number(raw));
  } else if (action === "report-retry") {
    openReport(state.report.days);
  }
});

app.addEventListener("change", (event) => {
  const input = event.target.closest('[data-action="select-answer"]');
  if (!input) return;
  onAnswerSelected(input.dataset.questionId, input.value);
});

brandHome.addEventListener("click", () => {
  if (state.submitting) return;
  state.error = "";
  state.view = "home";
  state.story = null;
  state.result = null;
  state.resultStory = null;
  renderHome();
});
brandHome.addEventListener("keydown", (event) => {
  if (event.key === "Enter" || event.key === " ") {
    event.preventDefault();
    brandHome.click();
  }
});

window.addEventListener("DOMContentLoaded", init);