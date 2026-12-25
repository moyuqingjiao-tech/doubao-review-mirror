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
  parent: {
    tab: "import",
    imports: [],
    listLoaded: false,
    listLoading: false,
    listError: "",
    importId: "",
    detail: null,
    detailLoading: false,
    detailError: "",
    filter: "all",
    confirm: null,
    submittingItemId: "",
    reviewNotice: "",
    noteDrafts: {},
    exportLoading: false,
    exportError: "",
    exportResult: null,
    form: {
      filename: "notes.txt",
      format: "",
      content: "",
      error: "",
      submitting: false,
      result: null,
    },
  },
  listening: freshListening(),
  diagnosis: freshDiagnosis(),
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
      <button class="secondary-btn parent-entry" type="button" data-action="open-parent">家长工作台</button>
      <button class="secondary-btn listening-entry" type="button" data-action="open-listening">听力训练</button>
      <button class="secondary-btn diagnosis-entry" type="button" data-action="open-diagnosis">诊断与补弱</button>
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

// --- 第二阶段 D：家长工作台（导入资料 / 我的导入 / 逐条审核 / 候选导出） ---
// 只调用 A1 已冻结的 5 个端点；不写词库、不写待审核队列、不调用模型、不新增接口。
const PARENT_MAX_CONTENT_CHARS = 32000;
const PARENT_MAX_LINES = 2000;
const PARENT_KIND_LABELS = { word: "词", needs_review: "待确认", sentence: "句子", skipped: "跳过" };
const PARENT_STATUS_LABELS = { pending: "待审核", approved: "已通过", rejected: "已拒绝" };
const PARENT_REASON_LABELS = {
  suspected_split_word: "疑似被拆开的词",
  page_number: "页码",
  header: "标题",
  invalid_word: "非法词",
  too_long: "单行超长",
};
const PARENT_FILTERS = [
  { id: "all", label: "全部" },
  { id: "pending", label: "待审核" },
  { id: "approved", label: "已通过" },
  { id: "rejected", label: "已拒绝" },
  { id: "word", label: "词" },
  { id: "needs_review", label: "待确认" },
  { id: "sentence", label: "句子" },
  { id: "skipped", label: "跳过" },
];
const PARENT_EXPORT_SCOPE = "导出范围是当前孩子全部导入记录中已通过审核的词条，不是只导出当前这份资料。";
const PARENT_EXPORT_NOTE = "只生成候选文件，没有写入词库，也没有进入待审核队列。";
const PARENT_REVIEW_NOTE = "审核终态不可撤销；如需重新审核，请用不同资料名或不同内容重新导入。";

function parentContentStats(content) {
  const text = String(content ?? "");
  const chars = Array.from(text).length;
  const lines = text === "" ? 0 : text.split(/\r\n|\r|\n/).length;
  return { chars, lines };
}

function parentCountText(stats) {
  return `字符 ${stats.chars} / ${PARENT_MAX_CONTENT_CHARS} · 行 ${stats.lines} / ${PARENT_MAX_LINES}（以服务端为准）`;
}

function parentOverLimitText() {
  return `内容超过上限（${PARENT_MAX_CONTENT_CHARS} 字符 / ${PARENT_MAX_LINES} 行），请分批导入。`;
}

function parentIsOverLimit(stats) {
  return stats.chars > PARENT_MAX_CONTENT_CHARS || stats.lines > PARENT_MAX_LINES;
}

function parentSafeFilename(name) {
  const raw = String(name ?? "").replace(/[\u0000-\u001f\u007f]/g, "");
  return raw.replace(/[\\/:*?"<>|]/g, "_").trim().slice(0, 120);
}

function parentFormatLabel(format) {
  const value = String(format ?? "");
  if (value === "text") return "文本";
  if (value === "csv") return "CSV";
  if (value === "") return "自动识别";
  return value;
}

function parentFilterMatch(item, filter) {
  const id = String(filter || "all");
  if (id === "all") return true;
  if (id === "pending" || id === "approved" || id === "rejected") {
    return String((item && item.status) || "") === id;
  }
  return String((item && item.kind) || "") === id;
}

function parentItemsOf(detail) {
  return detail && Array.isArray(detail.items) ? detail.items : [];
}

function parentFindItem(itemId) {
  const items = parentItemsOf(state.parent.detail);
  const want = String(itemId || "");
  return items.find((it) => String((it && it.item_id) || "") === want) || null;
}

function parentImportErrorMessage(err) {
  const code = (err && err.code) || "";
  if (code === "import_too_large") {
    return `内容太大，请分批导入（上限 ${PARENT_MAX_CONTENT_CHARS} 字符 / ${PARENT_MAX_LINES} 行）。`;
  }
  if (code === "payload_too_large") {
    return "请求体超过 64KB（中文约 3 字节/字符），请减少内容或分批导入。";
  }
  if (code === "unsupported_format") return "不支持的格式，请选择文本或 CSV。";
  if (code === "invalid_request") return "请求内容不合法，请检查资料名和内容。";
  if (code === "invalid_json") return "内容编码不是 UTF-8，请另存为 UTF-8 后再导入。";
  return (err && err.message) || "导入失败，请稍后再试。";
}

function parentDetailErrorMessage(err) {
  const code = (err && err.code) || "";
  if (code === "import_not_found") return "找不到这份导入记录，可能属于其他孩子或已被移除。";
  if (code === "import_corrupt") return "导入记录已损坏，无法读取，请重新导入。";
  return (err && err.message) || "导入记录暂时无法读取，请稍后再试。";
}

function renderParent() {
  const p = state.parent;
  const tabs = [
    { id: "import", label: "导入资料" },
    { id: "list", label: "我的导入" },
    { id: "review", label: "审核" },
  ].map((t) => {
    const active = p.tab === t.id;
    return `<button type="button" class="secondary-btn parent-tab${active ? " active" : ""}"` +
      ` data-action="parent-tab" data-tab="${escapeHtml(t.id)}">${escapeHtml(t.label)}</button>`;
  }).join("");

  let body = "";
  if (p.tab === "list") body = renderParentListTab();
  else if (p.tab === "review") body = renderParentReviewTab();
  else body = renderParentImportTab();

  app.innerHTML = `
    <section class="parent-view" data-parent-view>
      <div class="section-title"><h3>家长工作台</h3><span>资料导入与审核</span></div>
      <div class="parent-tabs">${tabs}</div>
      ${p.reviewNotice ? `<div class="parent-notice error-banner" role="alert">${escapeHtml(p.reviewNotice)}</div>` : ""}
      ${body}
      <div class="parent-actions">
        <button class="secondary-btn" type="button" data-action="open-report">家长报告</button>
        <button class="primary-btn" type="button" data-action="home">返回小书房</button>
      </div>
    </section>`;
}

function renderParentImportTab() {
  const p = state.parent;
  const f = p.form;
  const stats = parentContentStats(f.content);
  const over = parentIsOverLimit(stats);
  const result = f.result
    ? `<div class="parent-result card" data-parent-import-result>
        <div class="parent-result-title">${f.result.created ? "已导入草稿" : "这份资料已经导入过，没有重复创建"}</div>
        <div class="parent-meta">资料名：${escapeHtml(f.result.filename)}</div>
        <div class="parent-meta">词 ${escapeHtml(f.result.stats.word_items ?? 0)} · 待确认 ${escapeHtml(f.result.stats.needs_review_items ?? 0)}
          · 句子 ${escapeHtml(f.result.stats.sentence_items ?? 0)} · 跳过 ${escapeHtml(f.result.stats.skipped_items ?? 0)}</div>
        <div class="parent-meta">共 ${escapeHtml(f.result.item_count)} 条草稿</div>
        <button class="secondary-btn" type="button" data-action="parent-open-import"
          data-import-id="${escapeHtml(f.result.import_id)}">去审核</button>
      </div>`
    : "";
  return `
    <section class="parent-import card">
      <div class="parent-field">
        <label for="parentFilename">资料名</label>
        <input id="parentFilename" class="parent-input" type="text" maxlength="120"
          data-parent-field="filename" value="${escapeHtml(f.filename)}"${f.submitting ? " disabled" : ""}>
      </div>
      <div class="parent-field">
        <label for="parentFormat">格式</label>
        <select id="parentFormat" class="parent-select" data-parent-field="format"${f.submitting ? " disabled" : ""}>
          <option value=""${f.format === "" ? " selected" : ""}>自动识别</option>
          <option value="text"${f.format === "text" ? " selected" : ""}>文本</option>
          <option value="csv"${f.format === "csv" ? " selected" : ""}>CSV</option>
        </select>
      </div>
      <div class="parent-field">
        <label for="parentContent">内容</label>
        <textarea id="parentContent" class="parent-textarea" rows="8" data-parent-field="content"
          placeholder="把单词表或课文粘贴到这里"${f.submitting ? " disabled" : ""}>${escapeHtml(f.content)}</textarea>
      </div>
      <div class="parent-count" data-parent-count>${escapeHtml(parentCountText(stats))}</div>
      <div class="parent-warn error-banner" data-parent-warn role="alert">${over ? escapeHtml(parentOverLimitText()) : ""}</div>
      ${f.error ? `<div class="parent-error error-banner" role="alert">${escapeHtml(f.error)}</div>` : ""}
      ${result}
      <div class="parent-form-actions">
        <button class="secondary-btn" type="button" data-action="parent-read-file"${f.submitting ? " disabled" : ""}>从文件读取</button>
        <input class="parent-file" type="file" accept=".txt,.csv" data-parent-file hidden>
        <button class="primary-btn" type="button" data-action="parent-submit-import"${f.submitting || over ? " disabled" : ""}>${f.submitting ? "正在导入…" : "导入资料"}</button>
      </div>
      <div class="parent-hint">导入后只是草稿，逐条审核通过后才会进入候选文件；候选文件不会自动写入词库。</div>
    </section>`;
}

function renderParentListTab() {
  const p = state.parent;
  if (p.listLoading) return `<div class="loading-card">正在读取导入记录…</div>`;
  if (p.listError) {
    return `<div class="parent-error error-banner" role="alert">${escapeHtml(p.listError)}</div>
      <div class="parent-actions">
        <button class="secondary-btn" type="button" data-action="parent-retry-list">重新读取</button>
      </div>`;
  }
  if (!p.imports.length) {
    return `<div class="empty-state">还没有导入记录。先在「导入资料」里粘贴或读取一份资料。</div>`;
  }
  const rows = p.imports.map((imp) => {
    const st = (imp && imp.stats) || {};
    return `
      <div class="parent-import-row card">
        <div>
          <h4>${escapeHtml(imp.filename)} <span class="parent-meta">· ${escapeHtml(parentFormatLabel(imp.format))}</span></h4>
          <div class="parent-meta">导入于 ${escapeHtml(reportTime(imp.created_at))} · 共 ${escapeHtml(imp.item_count)} 条</div>
          <div class="parent-meta">词 ${escapeHtml(st.word_items ?? 0)} · 待确认 ${escapeHtml(st.needs_review_items ?? 0)}
            · 句子 ${escapeHtml(st.sentence_items ?? 0)} · 跳过 ${escapeHtml(st.skipped_items ?? 0)}</div>
        </div>
        <button class="secondary-btn" type="button" data-action="parent-open-import"
          data-import-id="${escapeHtml(imp.import_id)}">去审核</button>
      </div>`;
  }).join("");
  return `<section class="parent-list">${rows}</section>`;
}

function renderParentReviewTab() {
  const p = state.parent;
  if (p.detailLoading) return `<div class="loading-card">正在读取这份资料…</div>`;
  if (p.detailError) {
    return `<div class="parent-error error-banner" role="alert">${escapeHtml(p.detailError)}</div>
      <div class="parent-actions">
        <button class="secondary-btn" type="button" data-action="parent-retry-detail">重新读取</button>
        <button class="secondary-btn" type="button" data-action="parent-tab" data-tab="list">返回列表</button>
      </div>`;
  }
  if (!p.detail) {
    return `<div class="empty-state">还没有选中导入记录。请到「我的导入」里选一份资料。</div>`;
  }
  const imp = p.detail;
  const items = parentItemsOf(imp);
  const filters = PARENT_FILTERS.map((f) => {
    const active = p.filter === f.id;
    return `<button type="button" class="secondary-btn parent-filter${active ? " active" : ""}"` +
      ` data-action="parent-filter" data-filter="${escapeHtml(f.id)}">${escapeHtml(f.label)}</button>`;
  }).join("");
  const visible = items.filter((it) => parentFilterMatch(it, p.filter));
  const cards = visible.map((it) => renderParentItem(it)).join("");
  return `
    <section class="parent-review">
      <div class="parent-summary card">
        <div><strong>${escapeHtml(imp.filename)}</strong> · ${escapeHtml(parentFormatLabel(imp.format))}</div>
        <div class="parent-meta">导入于 ${escapeHtml(reportTime(imp.created_at))} · 共 ${escapeHtml(items.length)} 条</div>
        <div class="parent-meta">${escapeHtml(PARENT_REVIEW_NOTE)}</div>
      </div>
      <div class="parent-filters">${filters}</div>
      <div class="parent-items">${cards || `<div class="empty-state">这个筛选条件下没有条目。</div>`}</div>
      ${renderParentExport()}
    </section>`;
}

function renderParentItem(item) {
  const p = state.parent;
  const itemId = String((item && item.item_id) || "");
  const kind = String((item && item.kind) || "");
  const status = String((item && item.status) || "pending");
  const isPending = status === "pending";
  const word = item && item.word ? String(item.word) : "";
  const wordRaw = item && item.word_raw ? String(item.word_raw) : "";
  const meaning = item && item.meaning ? String(item.meaning) : "";
  const alts = item && Array.isArray(item.alt_meanings) ? item.alt_meanings : [];
  const sources = item && Array.isArray(item.sources) ? item.sources : [];
  const reason = item && item.reason ? String(item.reason) : "";
  const text = item && item.text ? String(item.text) : "";
  const confirmed = Boolean(p.confirm && p.confirm.itemId === itemId);
  const busy = p.submittingItemId === itemId;

  const head = word
    ? `<span class="parent-word">${escapeHtml(word)}</span>`
    : (wordRaw ? `<span class="parent-word-raw">${escapeHtml(wordRaw)}</span>` : "");
  const conflict = item && item.conflict === true
    ? `<span class="parent-conflict">释义不一致</span>`
    : "";
  const meaningLine = meaning ? `<div class="parent-meaning">释义：${escapeHtml(meaning)}</div>` : "";
  const altLine = alts.length
    ? `<div class="parent-alt">其他释义：${alts.map((a) => `<span class="parent-alt-item">${escapeHtml(a)}</span>`).join("、")}</div>`
    : "";
  const textLine = text ? `<div class="parent-text">${escapeHtml(text)}</div>` : "";
  const reasonLine = reason
    ? `<div class="parent-reason">${escapeHtml(PARENT_REASON_LABELS[reason] || reason)}</div>`
    : "";
  const sourceLines = sources.map((s) =>
    `<div class="parent-source">第 ${escapeHtml(s && s.line_no)} 行：${escapeHtml(s && s.raw_line)}</div>`).join("");

  let noteBlock = "";
  if (isPending) {
    noteBlock = `<input class="parent-note" type="text" maxlength="120" placeholder="备注（可选）"` +
      ` data-parent-note="${escapeHtml(itemId)}" value="${escapeHtml(p.noteDrafts[itemId] || "")}"${busy ? " disabled" : ""}>`;
  } else if (item && item.review_note) {
    noteBlock = `<div class="parent-meta">备注：${escapeHtml(item.review_note)}</div>`;
  }

  let actions = "";
  if (isPending && confirmed) {
    const label = p.confirm.decision === "rejected" ? "拒绝" : "通过";
    actions = `
      <div class="parent-confirm" data-parent-confirm>
        <div class="parent-confirm-text">即将把这条标记为「${escapeHtml(label)}」，审核终态不可撤销。</div>
        <div class="parent-confirm-actions">
          <button class="primary-btn" type="button" data-action="parent-confirm-review"${busy ? " disabled" : ""}>${busy ? "正在提交…" : `确认${label}`}</button>
          <button class="secondary-btn" type="button" data-action="parent-cancel-review"${busy ? " disabled" : ""}>取消</button>
        </div>
      </div>`;
  } else if (isPending) {
    actions = `
      <div class="parent-item-actions">
        <button class="primary-btn" type="button" data-action="parent-review" data-item-id="${escapeHtml(itemId)}" data-decision="approved"${busy ? " disabled" : ""}>通过</button>
        <button class="secondary-btn" type="button" data-action="parent-review" data-item-id="${escapeHtml(itemId)}" data-decision="rejected"${busy ? " disabled" : ""}>拒绝</button>
      </div>`;
  } else {
    const when = item && item.reviewed_at ? ` · ${reportTime(item.reviewed_at)}` : "";
    actions = `
      <div class="parent-item-actions">
        <button class="primary-btn" type="button" disabled>通过</button>
        <button class="secondary-btn" type="button" disabled>拒绝</button>
        <span class="parent-item-status">${escapeHtml(PARENT_STATUS_LABELS[status] || status)}${escapeHtml(when)}</span>
      </div>`;
  }

  return `
    <article class="parent-item card" data-item-id="${escapeHtml(itemId)}" data-kind="${escapeHtml(kind)}" data-status="${escapeHtml(status)}">
      <div class="parent-item-head">
        <span class="parent-kind">${escapeHtml(PARENT_KIND_LABELS[kind] || kind)}</span>
        ${head}${conflict}
        <span class="parent-status parent-status-${escapeHtml(status)}">${escapeHtml(PARENT_STATUS_LABELS[status] || status)}</span>
      </div>
      ${meaningLine}${altLine}${textLine}${reasonLine}
      <div class="parent-sources">${sourceLines}</div>
      ${noteBlock}${actions}
    </article>`;
}

function renderParentExport() {
  const p = state.parent;
  let result = "";
  if (p.exportResult) {
    const r = p.exportResult;
    const zero = Number(r.entry_count) === 0;
    result = `
      <div class="parent-export-result" data-parent-export-result>
        <div>${escapeHtml(PARENT_EXPORT_SCOPE)}</div>
        <div>已通过词条：${escapeHtml(r.entry_count)} 条${zero ? "（还没有通过审核的词条）" : ""}</div>
        <div>导出校验值：<code class="parent-export-hash">${escapeHtml(r.export_hash)}</code></div>
        <div>候选文件位置：<code class="parent-export-path">${escapeHtml(r.export_path)}</code></div>
        <div class="parent-meta">${escapeHtml(PARENT_EXPORT_NOTE)}</div>
      </div>`;
  }
  return `
    <section class="parent-export card">
      <div class="parent-export-head">导出候选</div>
      <div class="parent-meta">${escapeHtml(PARENT_EXPORT_SCOPE)}</div>
      ${p.exportError ? `<div class="parent-error error-banner" role="alert">${escapeHtml(p.exportError)}</div>` : ""}
      ${result}
      <div class="parent-actions">
        <button class="primary-btn" type="button" data-action="parent-export"${p.exportLoading ? " disabled" : ""}>${p.exportLoading ? "正在导出…" : "导出该孩子全部已通过词条"}</button>
      </div>
    </section>`;
}

function parentQuery(selector) {
  return typeof app.querySelector === "function" ? app.querySelector(selector) : null;
}

function parentUpdateCount() {
  const f = state.parent.form;
  const stats = parentContentStats(f.content);
  const over = parentIsOverLimit(stats);
  const counter = parentQuery("[data-parent-count]");
  if (counter) counter.textContent = parentCountText(stats);
  const warn = parentQuery("[data-parent-warn]");
  if (warn) warn.textContent = over ? parentOverLimitText() : "";
  const submit = parentQuery('[data-action="parent-submit-import"]');
  if (submit) submit.disabled = over || f.submitting;
}

async function refreshImports() {
  const p = state.parent;
  p.listLoading = true;
  p.listError = "";
  if (state.view === "parent") renderParent();
  try {
    const data = await apiFetch("/imports");
    p.imports = Array.isArray(data.imports) ? data.imports : [];
    p.listLoaded = true;
    p.listError = "";
  } catch (err) {
    p.imports = [];
    p.listLoaded = false;
    p.listError = (err && err.message) || "导入记录暂时无法读取，请稍后再试。";
  } finally {
    p.listLoading = false;
    if (state.view === "parent") renderParent();
  }
}

async function openParent() {
  state.view = "parent";
  state.parent.tab = "import";
  state.parent.reviewNotice = "";
  renderParent();
  await refreshImports();
}

async function openImportDetail(importId) {
  const p = state.parent;
  state.view = "parent";
  p.tab = "review";
  p.importId = String(importId || "");
  p.detail = null;
  p.detailLoading = true;
  p.detailError = "";
  p.filter = "all";
  p.confirm = null;
  p.reviewNotice = "";
  p.noteDrafts = {};
  p.exportResult = null;
  p.exportError = "";
  renderParent();
  try {
    const data = await apiFetch(`/imports/${encodeURIComponent(p.importId)}`);
    p.detail = data.import || null;
    p.detailError = "";
  } catch (err) {
    p.detail = null;
    p.detailError = parentDetailErrorMessage(err);
  } finally {
    p.detailLoading = false;
    if (state.view === "parent") renderParent();
  }
}

async function reloadDetail() {
  const p = state.parent;
  if (!p.importId) return;
  try {
    const data = await apiFetch(`/imports/${encodeURIComponent(p.importId)}`);
    p.detail = data.import || null;
    p.detailError = "";
  } catch (err) {
    p.detail = null;
    p.detailError = parentDetailErrorMessage(err);
  }
}

async function submitParentImport() {
  const p = state.parent;
  const f = p.form;
  if (f.submitting) return;
  const stats = parentContentStats(f.content);
  if (parentIsOverLimit(stats)) {
    f.error = parentOverLimitText();
    renderParent();
    return;
  }
  if (!String(f.content || "").trim()) {
    f.error = "请先粘贴或读取要导入的内容。";
    renderParent();
    return;
  }
  const filename = parentSafeFilename(f.filename);
  if (!filename) {
    f.error = "请填写资料名。";
    renderParent();
    return;
  }
  f.filename = filename;
  f.submitting = true;
  f.error = "";
  f.result = null;
  renderParent();
  const body = { filename, content: f.content };
  if (f.format === "text" || f.format === "csv") body.format = f.format;
  try {
    const data = await apiFetch("/imports", { method: "POST", body: JSON.stringify(body) });
    f.submitting = false;
    f.error = "";
    f.result = {
      import_id: String(data.import_id || ""),
      filename,
      created: data.created === true,
      item_count: data.item_count ?? 0,
      stats: (data.stats && typeof data.stats === "object") ? data.stats : {},
    };
    await refreshImports();
    if (state.view === "parent") renderParent();
  } catch (err) {
    f.submitting = false;
    f.result = null;
    f.error = parentImportErrorMessage(err);
    if (state.view === "parent") renderParent();
  }
}

function parentPickFile() {
  const input = parentQuery("[data-parent-file]");
  if (input && typeof input.click === "function") {
    input.click();
    return;
  }
  state.parent.form.error = "当前环境不支持读取本地文件，请直接粘贴内容。";
  renderParent();
}

function parentReadFile(input) {
  const file = input && input.files && input.files[0];
  if (!file) return;
  const f = state.parent.form;
  if (typeof FileReader === "undefined") {
    f.error = "当前环境不支持读取本地文件，请直接粘贴内容。";
    renderParent();
    return;
  }
  const reader = new FileReader();
  reader.onload = () => {
    f.content = String(reader.result || "");
    const safe = parentSafeFilename(file.name || "");
    if (safe) f.filename = safe;
    f.error = "";
    f.result = null;
    if (state.view === "parent") renderParent();
  };
  reader.onerror = () => {
    f.error = "读取文件失败，请另存为 UTF-8 后重试。";
    if (state.view === "parent") renderParent();
  };
  reader.readAsText(file, "UTF-8");
}

function parentAskReview(itemId, decision) {
  const p = state.parent;
  const item = parentFindItem(itemId);
  if (!item || String(item.status || "") !== "pending") return;
  p.confirm = {
    itemId: String(itemId || ""),
    decision: decision === "rejected" ? "rejected" : "approved",
    note: String(p.noteDrafts[String(itemId || "")] || ""),
  };
  p.reviewNotice = "";
  renderParent();
}

function parentCancelReview() {
  state.parent.confirm = null;
  renderParent();
}

async function parentConfirmReview() {
  const p = state.parent;
  const c = p.confirm;
  if (!c || p.submittingItemId) return;
  p.submittingItemId = c.itemId;
  p.reviewNotice = "";
  renderParent();
  const body = { decision: c.decision };
  // 二次确认期间备注仍可编辑：提交时以最新草稿为准，家长主动清空则不带 note
  const note = String(p.noteDrafts[c.itemId] ?? c.note ?? "").trim();
  if (note) body.note = note;
  const path = `/imports/${encodeURIComponent(p.importId)}/items/${encodeURIComponent(c.itemId)}/review`;
  try {
    const data = await apiFetch(path, { method: "POST", body: JSON.stringify(body) });
    p.confirm = null;
    p.submittingItemId = "";
    const item = parentFindItem(c.itemId);
    if (item) {
      item.status = String(data.status || c.decision);
      item.reviewed_at = data.reviewed_at || item.reviewed_at;
      if (note) item.review_note = note;
    }
    if (state.view === "parent") renderParent();
  } catch (err) {
    p.submittingItemId = "";
    const code = (err && err.code) || "";
    if (code === "import_state_conflict") {
      p.confirm = null;
      p.reviewNotice = "这条已经审核过，不能再改判。";
      await reloadDetail();
    } else if (code === "item_not_found" || code === "import_not_found") {
      p.confirm = null;
      p.reviewNotice = "找不到这条记录，已返回列表。";
      p.tab = "list";
      p.detail = null;
      await refreshImports();
    } else {
      p.reviewNotice = (err && err.message) || "审核失败，请稍后再试。";
    }
    if (state.view === "parent") renderParent();
  }
}

async function parentExport() {
  const p = state.parent;
  if (!p.importId || p.exportLoading) return;
  p.exportLoading = true;
  p.exportError = "";
  p.exportResult = null;
  renderParent();
  try {
    const data = await apiFetch(`/imports/${encodeURIComponent(p.importId)}/export`, {
      method: "POST",
      body: JSON.stringify({}),
    });
    p.exportResult = {
      entry_count: data.entry_count ?? 0,
      export_hash: String(data.export_hash || ""),
      export_path: String(data.export_path || ""),
    };
    p.exportError = "";
  } catch (err) {
    p.exportResult = null;
    p.exportError = (err && err.message) || "导出失败，请稍后再试。";
  } finally {
    p.exportLoading = false;
    if (state.view === "parent") renderParent();
  }
}

// --- 第二阶段 C：听力训练（听音选词；Web Speech 朗读，服务端复用第一阶段 WordTrainer） ---
// 语音检测必须在创建服务端题目之前完成；只有当前题目的 utterance 触发 onend 才允许提交。
const LISTENING_CHILD_ID = "default";
const LISTENING_VOICE_WAIT_MS = 1500;
const LISTENING_ACTIONS = [
  "open-listening", "listening-play", "listening-replay", "listening-select",
  "listening-submit", "listening-next", "listening-recheck",
];

function freshListening() {
  return {
    voiceReady: null, // null=未检测；true=已找到可用英文语音；false=不可用
    voiceChecking: false,
    voiceError: "",
    voiceName: "",
    voiceLang: "",
    voice: null,
    loading: false,
    loadError: "",
    question: null,
    noQuestionReason: "",
    played: false, // 只有当前题目的 utterance 触发 onend 才置 true
    playing: false,
    playError: "",
    speakSeq: 0, // 每次朗读递增；旧回调据此作废
    selected: "",
    submitting: false,
    submitError: "",
    result: null,
    attemptId: "",
  };
}

function listeningSynth() {
  return typeof window !== "undefined" && window.speechSynthesis ? window.speechSynthesis : null;
}

function listeningVoices() {
  const synth = listeningSynth();
  if (!synth || typeof synth.getVoices !== "function") return [];
  try {
    const list = synth.getVoices();
    return Array.isArray(list) ? list : [];
  } catch (err) {
    return [];
  }
}

function pickEnglishVoice(voices) {
  const en = (voices || []).filter((v) => v && typeof v.lang === "string" && /^en([-_]|$)/i.test(v.lang));
  if (!en.length) return null;
  const prefer = ["en-us", "en_us", "en-gb", "en_gb"];
  for (const want of prefer) {
    const hit = en.find((v) => String(v.lang).toLowerCase() === want);
    if (hit) return hit;
  }
  return en[0];
}

function detectListeningVoice() {
  const L = state.listening;
  L.voiceChecking = true;
  L.voiceError = "";
  const synth = listeningSynth();
  const hasUtterance = typeof window !== "undefined" && typeof window.SpeechSynthesisUtterance === "function";
  if (!synth || !hasUtterance) {
    L.voiceChecking = false;
    L.voiceReady = false;
    L.voiceError = "这个浏览器不支持语音朗读，请换用新版 Chrome 或 Edge 再来听音。";
    if (state.view === "listening") renderListening();
    return Promise.resolve(false);
  }
  return new Promise((resolve) => {
    let settled = false;
    let timer = null;
    const applyVoice = () => {
      const voice = pickEnglishVoice(listeningVoices());
      if (!voice) return false;
      L.voice = voice;
      L.voiceName = String(voice.name || "");
      L.voiceLang = String(voice.lang || "");
      L.voiceError = "";
      return true;
    };
    function onVoices() {
      if (applyVoice()) finish(true);
    }
    function finish(ok) {
      if (settled) return;
      settled = true;
      if (timer !== null) clearTimeout(timer);
      if (typeof synth.removeEventListener === "function") synth.removeEventListener("voiceschanged", onVoices);
      L.voiceChecking = false;
      L.voiceReady = ok;
      if (!ok) L.voiceError = "没有找到可用的英文语音，请检查本机语音设置后重试。";
      if (state.view === "listening") renderListening();
      resolve(ok);
    }
    if (applyVoice()) {
      finish(true);
      return;
    }
    // getVoices() 初始可能为空：监听 voiceschanged，并给一个超时兜底
    if (typeof synth.addEventListener === "function") synth.addEventListener("voiceschanged", onVoices);
    timer = setTimeout(() => finish(applyVoice()), LISTENING_VOICE_WAIT_MS);
  });
}

function stopListeningSpeech() {
  const L = state.listening;
  L.speakSeq += 1; // 作废所有未结束的朗读回调
  L.playing = false;
  const synth = listeningSynth();
  if (synth && typeof synth.cancel === "function") {
    try {
      synth.cancel();
    } catch (err) {
      // 停止失败不影响状态：旧回调已被 speakSeq 作废
    }
  }
}

function speakListeningWord() {
  const L = state.listening;
  const q = L.question;
  if (!q || L.submitting || L.result) return;
  const synth = listeningSynth();
  if (!synth || typeof window.SpeechSynthesisUtterance !== "function" || !L.voice) {
    L.playError = "没有找到可用的英文语音，请检查本机语音设置后重试。";
    if (state.view === "listening") renderListening();
    return;
  }
  stopListeningSpeech(); // 切换题目/重播前先停掉上一段未结束的朗读
  const seq = L.speakSeq;
  const qid = q.qid;
  const utterance = new window.SpeechSynthesisUtterance(String(q.audio_text || ""));
  utterance.voice = L.voice; // 显式指定英文语音
  utterance.lang = L.voiceLang || "en-US";
  utterance.rate = 0.9;
  L.playing = true;
  L.playError = "";
  const isCurrent = () => state.listening === L && !!L.question && L.question.qid === qid && L.speakSeq === seq;
  utterance.onend = () => {
    if (!isCurrent()) return; // 上一题/上一段朗读的回调一律作废
    L.playing = false;
    L.played = true; // 只有当前题目的 onend 才认定「孩子听过了」
    L.playError = "";
    if (state.view === "listening") renderListening();
  };
  utterance.onerror = () => {
    if (!isCurrent()) return;
    L.playing = false;
    L.played = false; // 播放失败：保持未成功，禁止提交
    L.playError = "朗读没有成功，请点「重新播放」；如果一直失败，请检查本机语音设置。";
    if (state.view === "listening") renderListening();
  };
  try {
    synth.speak(utterance); // 仅调用 speak() 不算播放成功
  } catch (err) {
    L.playing = false;
    L.played = false;
    L.playError = "朗读没有成功，请点「重新播放」；如果一直失败，请检查本机语音设置。";
  }
  if (state.view === "listening") renderListening();
}

function listeningErrorMessage(err) {
  const code = (err && err.code) || "";
  if (code === "network_error") return "网络暂时不可用，请稍后再试。";
  if (code === "listening_already_answered") return "这道题已经作答过了，请点「下一题」。";
  if (code === "listening_question_not_found") return "这道题已经不能用了，请点「下一题」。";
  if (code === "invalid_attempt_id") return "提交编号无效，请点「下一题」重新取题。";
  if (code === "listening_data_corrupt") return "训练数据暂时无法读取，请联系家长处理。";
  if (code === "listening_write_failed") return "训练记录暂时无法保存，请稍后再试。";
  return (err && err.message) || "服务暂时不可用，请稍后再试。";
}

async function fetchListeningQuestion() {
  const L = state.listening;
  stopListeningSpeech();
  L.loading = true;
  L.loadError = "";
  L.question = null;
  L.noQuestionReason = "";
  L.played = false;
  L.playError = "";
  L.selected = "";
  L.result = null;
  L.submitError = "";
  L.attemptId = "";
  if (state.view === "listening") renderListening();
  try {
    const data = await apiFetch(`/listening/next?child_id=${encodeURIComponent(LISTENING_CHILD_ID)}`, { method: "POST" });
    L.question = data.question || null;
    L.noQuestionReason = data.question ? "" : String(data.reason || "no_trainable_word");
  } catch (err) {
    L.loadError = listeningErrorMessage(err);
  } finally {
    L.loading = false;
    if (state.view === "listening") renderListening();
  }
}

async function openListening() {
  stopListeningSpeech();
  state.error = "";
  state.view = "listening";
  state.listening = freshListening();
  renderListening();
  const ok = await detectListeningVoice();
  // 语音检测通过后才创建服务端题目（避免生成无法使用的遗留题目快照）
  if (ok && state.view === "listening") await fetchListeningQuestion();
}

async function retryListeningVoice() {
  const ok = await detectListeningVoice();
  if (ok && state.view === "listening" && !state.listening.question) await fetchListeningQuestion();
}

function selectListeningOption(optionId) {
  const L = state.listening;
  if (!L.question || L.result || L.submitting) return;
  L.selected = String(optionId || "");
  L.submitError = "";
  renderListening();
}

async function submitListeningAnswer() {
  const L = state.listening;
  const q = L.question;
  if (!q || L.submitting || L.result) return;
  if (!L.played) {
    L.submitError = "先点「播放单词」听一遍，听到了再提交。";
    renderListening();
    return;
  }
  if (!L.selected) {
    L.submitError = "先选一个你听到的单词。";
    renderListening();
    return;
  }
  if (!L.attemptId) L.attemptId = newAttemptId(); // 稳定 ID：失败重试复用同一个
  L.submitting = true;
  L.submitError = "";
  state.submitting = true; // 沿用 D2-5-2 提交挂起锁定语义
  renderListening();
  try {
    const data = await apiFetch(`/listening/answer?child_id=${encodeURIComponent(LISTENING_CHILD_ID)}`, {
      method: "POST",
      body: JSON.stringify({ attempt_id: L.attemptId, qid: q.qid, selected_option_id: L.selected }),
    });
    L.result = data.result || null;
  } catch (err) {
    L.submitError = listeningErrorMessage(err); // 保留同一个 attempt_id 供重试
  } finally {
    L.submitting = false;
    state.submitting = false;
    if (state.view === "listening") renderListening();
  }
}

function nextListeningQuestion() {
  if (state.listening.submitting) return;
  fetchListeningQuestion();
}

function renderListeningQuestion(L) {
  const q = L.question;
  const locked = L.submitting;
  const optionButtons = (q.options || []).map((opt) => {
    const id = String(opt.id || "");
    const chosen = L.selected === id;
    const disabled = locked || !!L.result || !L.played;
    return `<button class="listening-option${chosen ? " selected" : ""}" type="button"` +
      ` data-action="listening-select" data-option-id="${escapeHtml(id)}"${disabled ? " disabled" : ""}>` +
      `<span class="listening-option-id">${escapeHtml(id)}</span>` +
      `<span class="listening-option-text">${escapeHtml(opt.text)}</span></button>`;
  }).join("");
  let playLabel = "播放单词";
  if (L.playing) playLabel = "正在朗读…";
  else if (L.playError) playLabel = "重新播放";
  else if (L.played) playLabel = "再听一遍";
  const playBtn = `<button class="primary-btn" type="button" data-action="listening-play"` +
    `${locked || L.result || L.playing ? " disabled" : ""}>${escapeHtml(playLabel)}</button>`;
  const hint = !L.played && !L.result
    ? `<p class="listening-hint">先点「播放单词」听一遍，听到后再选答案。</p>` : "";
  const submitBtn = L.result ? "" :
    `<button class="primary-btn" type="button" data-action="listening-submit"` +
    `${locked || !L.played || !L.selected ? " disabled" : ""}>${locked ? "正在提交…" : "提交答案"}</button>`;
  let resultHtml = "";
  if (L.result) {
    const correctId = String(L.result.correct_option_id || "");
    const correctOpt = (q.options || []).find((o) => String(o.id) === correctId);
    const correctText = correctOpt ? String(correctOpt.text || "") : "";
    resultHtml = `<div class="listening-result card" data-listening-result="${L.result.is_correct ? "correct" : "wrong"}">` +
      `<p class="listening-result-title">${L.result.is_correct ? "答对了！" : "这次没听对。"}</p>` +
      `<p>正确的单词是：<strong>${escapeHtml(correctText)}</strong>（选项 ${escapeHtml(correctId)}）</p>` +
      `<p class="listening-meta">这次作答已计入单词训练进度。</p></div>` +
      `<div class="listening-actions"><button class="primary-btn" type="button" data-action="listening-next"` +
      `${locked ? " disabled" : ""}>下一题</button></div>`;
  }
  return `<section class="listening-card card" data-listening-view>` +
    `<p class="listening-prompt">${escapeHtml(q.prompt || "听发音，选出听到的单词")}</p>` +
    `<div class="listening-actions">${playBtn}</div>` +
    `${L.playError ? `<div class="error-banner" role="alert">${escapeHtml(L.playError)}</div>` : ""}` +
    `${hint}` +
    `<div class="listening-options">${optionButtons}</div>` +
    `${L.submitError ? `<div class="error-banner" role="alert">${escapeHtml(L.submitError)}</div>` : ""}` +
    `<div class="listening-actions">${submitBtn}</div>` +
    `${resultHtml}</section>`;
}

function renderListening() {
  const L = state.listening;
  const parts = [];
  parts.push(`<div class="listening-head">` +
    `<button class="back-link" type="button" data-action="home"${L.submitting ? " disabled" : ""}>← 返回小书房</button>` +
    `<h2>听力训练 · 听音选词</h2>` +
    `<p class="listening-note">做听力题会计入单词训练：答对可能推进这个词的复习间隔，答错会进入错题和重练。` +
    `听力不是独立统计的活动。</p></div>`);
  if (L.voiceChecking) {
    parts.push(`<div class="empty-state card">正在检查本机语音…</div>`);
  } else if (L.voiceReady === false) {
    parts.push(`<div class="error-banner" role="alert">${escapeHtml(L.voiceError || "没有找到可用的英文语音。")}</div>` +
      `<div class="listening-actions"><button class="secondary-btn" type="button" data-action="listening-recheck">重新检测语音</button></div>`);
  } else if (L.loading) {
    parts.push(`<div class="empty-state card">正在取题…</div>`);
  } else if (L.loadError) {
    parts.push(`<div class="error-banner" role="alert">${escapeHtml(L.loadError)}</div>` +
      `<div class="listening-actions"><button class="secondary-btn" type="button" data-action="listening-next">重新取题</button></div>`);
  } else if (!L.question) {
    const text = L.noQuestionReason === "no_trainable_word"
      ? "可以练习的单词还不够（至少需要 4 个），先去学几个新词再来听音吧。"
      : "暂时没有题目，请稍后再试。";
    parts.push(`<div class="empty-state card">${escapeHtml(text)}</div>` +
      `<div class="listening-actions"><button class="secondary-btn" type="button" data-action="listening-next">重新取题</button></div>`);
  } else {
    parts.push(renderListeningQuestion(L));
  }
  app.innerHTML = parts.join("");
}

// --- 第二阶段 E：诊断与补弱（诊断 GET 严格只读；补弱复用第一阶段 redo，audio_choice 复用语音门控） ---
const DIAGNOSIS_CHILD_ID = "default";
const DIAGNOSIS_VOICE_WAIT_MS = 1500;
const DIAGNOSIS_DAYS_OPTIONS = [7, 30, 90];
const DIAGNOSIS_ACTIONS = [
  "open-diagnosis", "diagnosis-window", "diagnosis-retry", "remedy-start",
  "remedy-play", "remedy-replay", "remedy-select", "remedy-submit", "remedy-back",
];

function freshRemedy() {
  return {
    wordId: "",
    loading: false,
    loadError: "",
    question: null,
    windowDays: 30,
    remedyInfo: null,
    voiceReady: null,
    voiceChecking: false,
    voiceError: "",
    voiceName: "",
    voiceLang: "",
    voice: null,
    played: false, // 只有当前题目的 utterance 触发 onend 才置 true
    playing: false,
    playError: "",
    speakSeq: 0, // 每次朗读递增；旧回调据此作废
    selected: "",
    answerText: "",
    submitting: false,
    submitError: "",
    result: null,
    attemptId: "",
  };
}

function freshDiagnosis() {
  return { days: 30, loading: false, error: "", data: null, remedy: freshRemedy() };
}

function diagnosisTypeLabel(qtype) {
  if (qtype === "en_to_zh") return "看英文写中文";
  if (qtype === "zh_to_en") return "看中文写英文";
  if (qtype === "audio_choice") return "听音选词";
  if (qtype === "cloze") return "填空";
  return String(qtype || "");
}

function diagnosisErrorMessage(err) {
  const code = (err && err.code) || "";
  if (code === "network_error") return "网络暂时不可用，请稍后再试。";
  if (code === "remedy_limit_reached") return "今天的补弱已经练完了，明天再来吧。";
  if (code === "remedy_not_weak_word") return "这个词现在不需要重练，请换一个词。";
  if (code === "remedy_word_not_trainable") return "这个词现在还不能训练，请换一个词。";
  if (code === "remedy_question_unavailable") return "这个词暂时出不了题，请换一个词。";
  if (code === "remedy_question_not_found") return "这道题已经不能用了，请重新取题。";
  if (code === "remedy_already_answered") return "这道题已经作答过了，请重新取题。";
  if (code === "remedy_attempt_conflict") return "这次提交和之前的提交不一致，请重新取题。";
  if (code === "invalid_attempt_id") return "提交编号无效，请重新取题。";
  if (code === "remedy_data_corrupt" || code === "diagnosis_data_corrupt") return "训练数据暂时无法读取，请联系家长处理。";
  if (code === "remedy_write_failed") return "训练记录暂时无法保存，请稍后再试。";
  if (code === "diagnosis_unavailable") return "诊断暂时不可用，请稍后再试。";
  return (err && err.message) || "服务暂时不可用，请稍后再试。";
}

function detectRemedyVoice() {
  const R = state.diagnosis.remedy;
  R.voiceChecking = true;
  R.voiceError = "";
  const synth = listeningSynth();
  const hasUtterance = typeof window !== "undefined" && typeof window.SpeechSynthesisUtterance === "function";
  if (!synth || !hasUtterance) {
    R.voiceChecking = false;
    R.voiceReady = false;
    R.voiceError = "这个浏览器不支持语音朗读，请换用新版 Chrome 或 Edge 再来听音。";
    if (state.view === "diagnosis") renderDiagnosis();
    return Promise.resolve(false);
  }
  return new Promise((resolve) => {
    let settled = false;
    let timer = null;
    const applyVoice = () => {
      const voice = pickEnglishVoice(listeningVoices()); // 复用 C 的语音挑选，不改其实现
      if (!voice) return false;
      R.voice = voice;
      R.voiceName = String(voice.name || "");
      R.voiceLang = String(voice.lang || "");
      R.voiceError = "";
      return true;
    };
    function onVoices() {
      if (applyVoice()) finish(true);
    }
    function finish(ok) {
      if (settled) return;
      settled = true;
      if (timer !== null) clearTimeout(timer);
      if (typeof synth.removeEventListener === "function") synth.removeEventListener("voiceschanged", onVoices);
      R.voiceChecking = false;
      R.voiceReady = ok;
      if (!ok) R.voiceError = "没有找到可用的英文语音，请检查本机语音设置后重试。";
      if (state.view === "diagnosis") renderDiagnosis();
      resolve(ok);
    }
    if (applyVoice()) {
      finish(true);
      return;
    }
    if (typeof synth.addEventListener === "function") synth.addEventListener("voiceschanged", onVoices);
    timer = setTimeout(() => finish(applyVoice()), DIAGNOSIS_VOICE_WAIT_MS);
  });
}

function stopRemedySpeech() {
  const R = state.diagnosis.remedy;
  R.speakSeq += 1; // 作废所有未结束的朗读回调
  R.playing = false;
  const synth = listeningSynth();
  if (synth && typeof synth.cancel === "function") {
    try {
      synth.cancel();
    } catch (err) {
      // 停止失败不影响状态：旧回调已被 speakSeq 作废
    }
  }
}

function speakRemedyWord() {
  const R = state.diagnosis.remedy;
  const q = R.question;
  if (!q || R.submitting || R.result) return;
  const synth = listeningSynth();
  if (!synth || typeof window.SpeechSynthesisUtterance !== "function" || !R.voice) {
    R.playError = "没有找到可用的英文语音，请检查本机语音设置后重试。";
    if (state.view === "diagnosis") renderDiagnosis();
    return;
  }
  stopRemedySpeech(); // 切换题目/重播前先停掉上一段未结束的朗读
  const seq = R.speakSeq;
  const qid = q.qid;
  const utterance = new window.SpeechSynthesisUtterance(String(q.audio_text || ""));
  utterance.voice = R.voice; // 显式指定英文语音
  utterance.lang = R.voiceLang || "en-US";
  utterance.rate = 0.9;
  R.playing = true;
  R.playError = "";
  const isCurrent = () => state.diagnosis.remedy === R && !!R.question && R.question.qid === qid && R.speakSeq === seq;
  utterance.onend = () => {
    if (!isCurrent()) return; // 上一题/上一段朗读的回调一律作废
    R.playing = false;
    R.played = true; // 只有当前题目的 onend 才认定「孩子听过了」
    R.playError = "";
    if (state.view === "diagnosis") renderDiagnosis();
  };
  utterance.onerror = () => {
    if (!isCurrent()) return;
    R.playing = false;
    R.played = false; // 播放失败：保持未成功，禁止提交
    R.playError = "朗读没有成功，请点「重新播放」；如果一直失败，请检查本机语音设置。";
    if (state.view === "diagnosis") renderDiagnosis();
  };
  try {
    synth.speak(utterance); // 仅调用 speak() 不算播放成功
  } catch (err) {
    R.playing = false;
    R.played = false;
    R.playError = "朗读没有成功，请点「重新播放」；如果一直失败，请检查本机语音设置。";
  }
  if (state.view === "diagnosis") renderDiagnosis();
}

async function loadDiagnosis(days, keepRemedy) {
  const D = state.diagnosis;
  if (typeof days === "number" && days > 0) D.days = days;
  if (!keepRemedy) {
    stopRemedySpeech();
    D.remedy = freshRemedy();
  }
  D.loading = true;
  D.error = "";
  if (!keepRemedy) D.data = null;
  if (state.view === "diagnosis") renderDiagnosis();
  try {
    const data = await apiFetch(
      `/diagnosis?child_id=${encodeURIComponent(DIAGNOSIS_CHILD_ID)}&days=${encodeURIComponent(D.days)}`);
    D.data = data;
  } catch (err) {
    D.error = diagnosisErrorMessage(err);
  } finally {
    D.loading = false;
    if (state.view === "diagnosis") renderDiagnosis();
  }
}

async function openDiagnosis() {
  stopRemedySpeech();
  state.error = "";
  state.view = "diagnosis";
  state.diagnosis = freshDiagnosis();
  renderDiagnosis();
  await loadDiagnosis(30, true);
}

async function startRemedy(wordId) {
  const D = state.diagnosis;
  stopRemedySpeech();
  const R = freshRemedy();
  R.wordId = String(wordId || "");
  R.windowDays = D.days;
  R.loading = true;
  D.remedy = R;
  if (state.view === "diagnosis") renderDiagnosis();
  try {
    // 出题与诊断使用同一个 days 窗口，避免两种统计口径
    const data = await apiFetch(
      `/remedy/next?child_id=${encodeURIComponent(DIAGNOSIS_CHILD_ID)}&days=${encodeURIComponent(D.days)}`,
      { method: "POST", body: JSON.stringify({ word_id: R.wordId }) });
    const q = data.question || null;
    if (state.diagnosis.remedy !== R) return; // 期间已切题/离开：丢弃过期响应
    R.question = q;
    R.windowDays = (q && q.window_days) || D.days;
    R.remedyInfo = (q && q.remedy) || null;
    if (q && q.question_type === "audio_choice") await detectRemedyVoice();
  } catch (err) {
    if (state.diagnosis.remedy !== R) return;
    R.loadError = diagnosisErrorMessage(err);
  } finally {
    R.loading = false;
    if (state.view === "diagnosis") renderDiagnosis();
  }
}

function selectRemedyOption(optionId) {
  const R = state.diagnosis.remedy;
  if (!R.question || R.result || R.submitting) return;
  R.selected = String(optionId || "");
  R.submitError = "";
  if (state.view === "diagnosis") renderDiagnosis();
}

async function submitRemedyAnswer() {
  const R = state.diagnosis.remedy;
  const q = R.question;
  if (!q || R.submitting || R.result) return;
  const isOption = q.question_type === "audio_choice" || (q.options || []).length > 0;
  if (isOption && !R.played) {
    R.submitError = "先点「播放单词」听一遍，听到了再提交。";
    if (state.view === "diagnosis") renderDiagnosis();
    return;
  }
  const answer = isOption ? R.selected : R.answerText;
  if (!String(answer || "").trim()) {
    R.submitError = isOption ? "先选一个答案。" : "先写下你的答案。";
    if (state.view === "diagnosis") renderDiagnosis();
    return;
  }
  if (!R.attemptId) R.attemptId = newAttemptId(); // 稳定 ID：失败重试复用同一个
  R.submitting = true;
  R.submitError = "";
  state.submitting = true; // 沿用 D2-5-2 提交挂起锁定语义
  if (state.view === "diagnosis") renderDiagnosis();
  try {
    const data = await apiFetch(`/remedy/answer?child_id=${encodeURIComponent(DIAGNOSIS_CHILD_ID)}`, {
      method: "POST",
      body: JSON.stringify({ attempt_id: R.attemptId, qid: q.qid, user_answer: String(answer) }),
    });
    R.result = data.result || null;
  } catch (err) {
    R.submitError = diagnosisErrorMessage(err); // 保留同一个 attempt_id 供重试
  } finally {
    R.submitting = false;
    state.submitting = false;
    if (state.view === "diagnosis") renderDiagnosis();
  }
}

function backToDiagnosis() {
  const D = state.diagnosis;
  if (D.remedy.submitting) return;
  stopRemedySpeech();
  D.remedy = freshRemedy();
  loadDiagnosis(D.days, true); // 作答后刷新诊断数据，弱词与额度可能已变化
}

function renderDiagnosisBody(D) {
  const data = D.data;
  const ov = data.overview || {};
  const accText = ov.accuracy === null || ov.accuracy === undefined ? "—" : `${Math.round(ov.accuracy * 100)}%`;
  const types = (data.question_types || []).map((t) => {
    let text;
    if (!t.attempts) text = "暂无记录";
    else if (!t.sample_sufficient) text = `样本不足（n=${t.attempts}）`;
    else text = `${Math.round((t.accuracy || 0) * 100)}%（n=${t.attempts}）`;
    return `<li class="diagnosis-type${t.weak ? " weak" : ""}" data-question-type="${escapeHtml(t.question_type)}">` +
      `<span class="diagnosis-type-name">${escapeHtml(diagnosisTypeLabel(t.question_type))}</span>` +
      `<span class="diagnosis-type-stat">${escapeHtml(text)}</span>` +
      `${t.weak ? `<span class="diagnosis-flag">弱项</span>` : ""}</li>`;
  }).join("");
  const weakIds = new Set((data.weak_words || []).map((w) => String(w.word_id)));
  const weakRows = (data.weak_words || []).length
    ? data.weak_words.map((w) => {
        const acc = w.accuracy === null || w.accuracy === undefined ? "—" : `${Math.round(w.accuracy * 100)}%`;
        const action = w.trainable
          ? `<button class="primary-btn" type="button" data-action="remedy-start" data-word-id="${escapeHtml(w.word_id)}">练这个词</button>`
          : `<span class="diagnosis-meta">现在还不能训练</span>`;
        return `<div class="diagnosis-word card" data-weak-word="${escapeHtml(w.word_id)}">` +
          `<div><h4>${escapeHtml(w.word_id)}</h4>` +
          `<div class="diagnosis-meta">${w.reason === "needs_redo" ? "待重练" : "正确率偏低"} · 累计正确率 ${escapeHtml(acc)} · 错 ${escapeHtml(w.wrong_count)} 次</div></div>` +
          `${action}</div>`;
      }).join("")
    : `<div class="empty-state">现在没有需要补弱的词。</div>`;
  const wrongRows = (data.wrong_book || []).length
    ? data.wrong_book.map((w) => {
        const weak = weakIds.has(String(w.word_id));
        return `<div class="diagnosis-word card" data-wrong-word="${escapeHtml(w.word_id)}">` +
          `<div><h4>${escapeHtml(w.word_id)}</h4>` +
          `<div class="diagnosis-meta">错 ${escapeHtml(w.wrong_count)} 次 · ${weak ? "需要补弱" : "暂不需要重练"}</div></div></div>`;
      }).join("")
    : `<div class="empty-state">还没有错题。</div>`;
  const daily = (data.daily || []).map((d) =>
    `<li class="diagnosis-day">${escapeHtml(d.date)}：${escapeHtml(d.attempts)} 题，对 ${escapeHtml(d.correct)} 题</li>`).join("");
  const quota = `今日补弱 ${escapeHtml(ov.remedy_used_today)} / ${escapeHtml(ov.remedy_limit)} 次`;
  return `<section class="diagnosis-card card" data-diagnosis-view>` +
    `<div class="diagnosis-overview">` +
      `<div class="diagnosis-stat"><span>作答</span><strong>${escapeHtml(ov.attempts)}</strong></div>` +
      `<div class="diagnosis-stat"><span>正确率</span><strong>${escapeHtml(accText)}</strong></div>` +
      `<div class="diagnosis-stat"><span>练习天数</span><strong>${escapeHtml(ov.practice_days)}</strong></div>` +
      `<div class="diagnosis-stat"><span>错词</span><strong>${escapeHtml(ov.wrong_word_count)}</strong></div>` +
      `<div class="diagnosis-stat"><span>弱词</span><strong>${escapeHtml(ov.weak_word_count)}</strong></div>` +
      `<div class="diagnosis-stat"><span>待复习</span><strong>${escapeHtml(ov.due_review_count)}</strong></div>` +
    `</div>` +
    `<p class="diagnosis-meta">${quota} · 单词正确率是累计口径，题型正确率是所选窗口口径。</p>` +
    `<h3>题型正确率</h3><ul class="diagnosis-types">${types}</ul>` +
    `<h3>需要补弱的词</h3><div class="diagnosis-words">${weakRows}</div>` +
    `<h3>错题本</h3><div class="diagnosis-words">${wrongRows}</div>` +
    `<h3>每日练习</h3><ul class="diagnosis-days">${daily || `<li class="diagnosis-day">这个窗口里还没有练习记录。</li>`}</ul>` +
    `</section>`;
}

function renderRemedyCard(D) {
  const R = D.remedy;
  const q = R.question;
  const head = `<div class="remedy-head"><h3>补弱重练 · ${escapeHtml(R.wordId)}</h3>` +
    `<button class="secondary-btn" type="button" data-action="remedy-back"${R.submitting ? " disabled" : ""}>换一个词</button></div>`;
  if (R.loading) {
    return `<section class="remedy-card card" data-remedy-view>${head}<div class="empty-state">正在出题…</div></section>`;
  }
  if (R.loadError) {
    return `<section class="remedy-card card" data-remedy-view>${head}` +
      `<div class="error-banner" role="alert">${escapeHtml(R.loadError)}</div></section>`;
  }
  if (!q) {
    return `<section class="remedy-card card" data-remedy-view>${head}<div class="empty-state">暂时没有题目。</div></section>`;
  }
  const locked = R.submitting;
  const isOption = q.question_type === "audio_choice" || (q.options || []).length > 0;
  let body = `<p class="remedy-prompt">${escapeHtml(q.prompt || "")}</p>`;
  if (isOption) {
    const options = (q.options || []).map((opt) => {
      const id = String(opt.id || "");
      const chosen = R.selected === id;
      const disabled = locked || !!R.result || !R.played;
      return `<button class="listening-option${chosen ? " selected" : ""}" type="button"` +
        ` data-action="remedy-select" data-option-id="${escapeHtml(id)}"${disabled ? " disabled" : ""}>` +
        `<span class="listening-option-id">${escapeHtml(id)}</span>` +
        `<span class="listening-option-text">${escapeHtml(opt.text)}</span></button>`;
    }).join("");
    let playLabel = "播放单词";
    if (R.playing) playLabel = "正在朗读…";
    else if (R.playError) playLabel = "重新播放";
    else if (R.played) playLabel = "再听一遍";
    body += `<div class="remedy-actions"><button class="primary-btn" type="button" data-action="remedy-play"` +
      `${locked || R.result || R.playing ? " disabled" : ""}>${escapeHtml(playLabel)}</button></div>` +
      `${R.playError ? `<div class="error-banner" role="alert">${escapeHtml(R.playError)}</div>` : ""}` +
      `${!R.played && !R.result ? `<p class="remedy-hint">先点「播放单词」听一遍，听到后再选答案。</p>` : ""}` +
      `<div class="listening-options">${options}</div>`;
  } else {
    body += `<textarea class="remedy-input" data-remedy-input rows="2" maxlength="200"` +
      `${locked || R.result ? " disabled" : ""}>${escapeHtml(R.answerText)}</textarea>`;
  }
  body += `${R.submitError ? `<div class="error-banner" role="alert">${escapeHtml(R.submitError)}</div>` : ""}`;
  if (R.result) {
    body += `<div class="remedy-result card" data-remedy-result="${R.result.is_correct ? "correct" : "wrong"}">` +
      `<p class="remedy-result-title">${R.result.is_correct ? "答对了！" : "这次没答对。"}</p>` +
      `<p class="diagnosis-meta">这次重练已计入单词训练进度。</p></div>` +
      `<div class="remedy-actions"><button class="primary-btn" type="button" data-action="remedy-back">回到诊断</button></div>`;
  } else {
    const canSubmit = isOption ? (R.played && !!R.selected) : true;
    body += `<div class="remedy-actions"><button class="primary-btn" type="button" data-action="remedy-submit"` +
      `${locked || !canSubmit ? " disabled" : ""}>${locked ? "正在提交…" : "提交答案"}</button></div>`;
  }
  return `<section class="remedy-card card" data-remedy-view>${head}${body}</section>`;
}

function renderDiagnosis() {
  const D = state.diagnosis;
  const R = D.remedy;
  const parts = [];
  parts.push(`<div class="diagnosis-head">` +
    `<button class="back-link" type="button" data-action="home"${R.submitting ? " disabled" : ""}>← 返回小书房</button>` +
    `<h2>诊断与补弱</h2>` +
    `<p class="diagnosis-note">诊断只读取训练记录，不会改动任何数据；补弱重练会计入单词训练进度。</p></div>`);
  const windowButtons = DIAGNOSIS_DAYS_OPTIONS.map((d) =>
    `<button class="secondary-btn${D.days === d ? " selected" : ""}" type="button" data-action="diagnosis-window"` +
    ` data-days="${d}"${D.loading ? " disabled" : ""}>最近 ${d} 天</button>`).join("");
  parts.push(`<div class="diagnosis-actions">${windowButtons}` +
    `<button class="secondary-btn" type="button" data-action="diagnosis-retry"${D.loading ? " disabled" : ""}>刷新</button></div>`);
  if (D.loading) parts.push(`<div class="empty-state card">正在读取训练记录…</div>`);
  else if (D.error) parts.push(`<div class="error-banner" role="alert">${escapeHtml(D.error)}</div>`);
  else if (D.data) parts.push(renderDiagnosisBody(D));
  if (R.wordId || R.loading || R.question || R.loadError) parts.push(renderRemedyCard(D));
  app.innerHTML = parts.join("");
}

app.addEventListener("click", (event) => {
  if (state.submitting) return;
  const target = event.target.closest("[data-action]");
  if (!target) return;
  const action = target.dataset.action;
  // 离开听力页（切页/切题）时必须停止上一题尚未结束的朗读
  if (state.view === "listening" && !LISTENING_ACTIONS.includes(action)) stopListeningSpeech();
  // 离开诊断页（切页/切题）时必须停止补弱题尚未结束的朗读
  if (state.view === "diagnosis" && !DIAGNOSIS_ACTIONS.includes(action)) stopRemedySpeech();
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
  } else if (action === "open-parent") {
    openParent();
  } else if (action === "parent-tab") {
    const tab = target.dataset.tab || "import";
    state.view = "parent";
    state.parent.tab = tab === "list" || tab === "review" ? tab : "import";
    state.parent.reviewNotice = "";
    state.parent.confirm = null;
    renderParent();
    if (state.parent.tab === "list") refreshImports();
  } else if (action === "parent-open-import") {
    openImportDetail(target.dataset.importId || "");
  } else if (action === "parent-retry-list") {
    refreshImports();
  } else if (action === "parent-retry-detail") {
    reloadDetail().then(() => { if (state.view === "parent") renderParent(); });
  } else if (action === "parent-filter") {
    state.parent.filter = target.dataset.filter || "all";
    state.parent.confirm = null;
    renderParent();
  } else if (action === "parent-review") {
    parentAskReview(target.dataset.itemId || "", target.dataset.decision || "");
  } else if (action === "parent-confirm-review") {
    parentConfirmReview();
  } else if (action === "parent-cancel-review") {
    parentCancelReview();
  } else if (action === "parent-export") {
    parentExport();
  } else if (action === "parent-submit-import") {
    submitParentImport();
  } else if (action === "parent-read-file") {
    parentPickFile();
  } else if (action === "open-listening") {
    openListening();
  } else if (action === "listening-play" || action === "listening-replay") {
    speakListeningWord();
  } else if (action === "listening-select") {
    selectListeningOption(target.dataset.optionId);
  } else if (action === "listening-submit") {
    submitListeningAnswer();
  } else if (action === "listening-next") {
    nextListeningQuestion();
  } else if (action === "listening-recheck") {
    retryListeningVoice();
  } else if (action === "open-diagnosis") {
    openDiagnosis();
  } else if (action === "diagnosis-window") {
    const rawDays = Number(target.dataset.days);
    loadDiagnosis(rawDays > 0 ? rawDays : state.diagnosis.days, false);
  } else if (action === "diagnosis-retry") {
    loadDiagnosis(state.diagnosis.days, false);
  } else if (action === "remedy-start") {
    startRemedy(target.dataset.wordId || "");
  } else if (action === "remedy-play" || action === "remedy-replay") {
    speakRemedyWord();
  } else if (action === "remedy-select") {
    selectRemedyOption(target.dataset.optionId);
  } else if (action === "remedy-submit") {
    submitRemedyAnswer();
  } else if (action === "remedy-back") {
    backToDiagnosis();
  }
});

app.addEventListener("input", (event) => {
  const remedyInput = event.target.closest("[data-remedy-input]");
  if (remedyInput) {
    state.diagnosis.remedy.answerText = remedyInput.value || "";
    return;
  }
  const field = event.target.closest("[data-parent-field]");
  if (field) {
    const name = field.dataset.parentField;
    const f = state.parent.form;
    if (name === "filename") f.filename = field.value || "";
    else if (name === "format") f.format = field.value || "";
    else if (name === "content") f.content = field.value || "";
    if (state.view === "parent" && name === "content") parentUpdateCount();
    return;
  }
  const note = event.target.closest("[data-parent-note]");
  if (note) {
    state.parent.noteDrafts[String(note.dataset.parentNote || "")] = note.value || "";
  }
});

app.addEventListener("change", (event) => {
  const input = event.target.closest('[data-action="select-answer"]');
  if (input) {
    onAnswerSelected(input.dataset.questionId, input.value);
    return;
  }
  const fileInput = event.target.closest("[data-parent-file]");
  if (fileInput) {
    parentReadFile(fileInput);
    return;
  }
  const field = event.target.closest("[data-parent-field]");
  if (field) {
    const name = field.dataset.parentField;
    const f = state.parent.form;
    if (name === "filename") f.filename = field.value || "";
    else if (name === "format") f.format = field.value || "";
    else if (name === "content") f.content = field.value || "";
  }
});

brandHome.addEventListener("click", () => {
  if (state.submitting) return;
  stopListeningSpeech(); // 离开听力页时停止未结束的朗读
  stopRemedySpeech(); // 离开诊断页时停止未结束的朗读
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