'use strict';
/**
 * H3-1 阅读页（开发演示）。
 *
 * 边界：不发任何网络请求（wx.request 属 H3-3）；查词/句解/判分全部使用本地虚拟数据；
 * attempt_id 只保存在页面内存态（禁止 wx.setStorage）；不调用真实 wx.login。
 *
 * 切分口径来自 utils/tokenize.js（已用冻结实现黄金用例验证），
 * 因此 token_idx / sent_idx 与服务端一致；真实联调在 H3-3。
 */
const tokenize = require('../../utils/tokenize.js');
const attempt = require('../../utils/attempt.js');
const mockStories = require('../../data/mock_stories.json');
const mockAttempts = require('../../data/mock_attempts.json');
const mockExplain = require('../../data/mock_explain.json');

Page({
  data: {
    view: 'normal', // normal | loading | empty | error
    story: null,
    sentences: [],
    questions: [],
    selections: {},
    explainWord: null,
    explainSentence: null,
    result: null,
    submitError: ''
  },

  onLoad(options) {
    // 内存态：attempt_id 状态与查词缓存，页面销毁即丢失（H3-1 禁止落盘）
    this.attemptState = null;
    this.wordCache = {};

    const storyId = (options && options.story_id) || 'DEMO-S1';
    const entry = mockStories[storyId];
    if (!entry || !entry.story) {
      this.setData({ view: 'error' });
      return;
    }

    const story = entry.story;
    this.setData({
      story: story,
      sentences: this.buildSentences(story.text),
      questions: story.questions.map(function (q) {
        return {
          question_id: q.question_id,
          question: q.question,
          options: q.options,
          selected: ''
        };
      }),
      selections: {}
    });

    if (options && options.attempt_id) {
      this.showHistoryAttempt(storyId);
    }
  },

  onUnload() {
    // 退出即清空内存缓存（Q-H3-F：仅内存，退出/撤销/401 时清空）
    this.wordCache = {};
    this.attemptState = null;
  },

  /** 用与冻结实现同口径的切分结果构造可渲染片段。 */
  buildSentences(text) {
    const tk = tokenize.tokenize(text);
    const sp = tokenize.sentenceSpans(text);
    return sp.sentences.map(function (s) {
      const segs = [];
      let pos = s.start;
      tk.tokens.forEach(function (t) {
        if (t.start < s.start || t.end > s.end) {
          return;
        }
        if (t.start > pos) {
          segs.push({ key: 's' + s.index + '-t' + segs.length, kind: 'text', text: tk.norm.slice(pos, t.start) });
        }
        segs.push({
          key: 's' + s.index + '-w' + t.index,
          kind: 'token',
          tokenIdx: t.index,
          text: t.surface
        });
        pos = t.end;
      });
      if (pos < s.end) {
        segs.push({ key: 's' + s.index + '-e', kind: 'text', text: tk.norm.slice(pos, s.end) });
      }
      return {
        index: s.index,
        text: s.text,
        submit: tokenize.toSubmitSentence(s.text),
        segs: segs
      };
    });
  },

  setView(e) {
    this.setData({ view: e.currentTarget.dataset.view });
  },

  /** 查词演示：虚拟结果 + 仅内存缓存。 */
  onWord(e) {
    const word = e.currentTarget.dataset.word;
    const tokenIdx = e.currentTarget.dataset.token;
    const cacheKey = String(word).toLowerCase();
    let entry = this.wordCache[cacheKey];
    if (!entry) {
      entry = mockExplain.words[cacheKey] || mockExplain.words_default;
      this.wordCache[cacheKey] = entry;
    }
    this.setData({
      explainWord: Object.assign({ word: word, tokenIdx: tokenIdx }, entry),
      explainSentence: null
    });
  },

  /** 句解演示：虚拟结果，提交前把换行替换为空格。 */
  onSentence(e) {
    const sentIdx = e.currentTarget.dataset.sent;
    const sentence = this.data.sentences[sentIdx];
    if (!sentence) {
      return;
    }
    const key = this.data.story.story_id + ':' + sentIdx;
    const entry = mockExplain.sentences[key] || mockExplain.sentences_default;
    this.setData({
      explainSentence: Object.assign({ sentIdx: sentIdx, sentence: sentence.submit }, entry),
      explainWord: null
    });
  },

  selectOption(e) {
    const qid = e.currentTarget.dataset.qid;
    const option = e.currentTarget.dataset.option;
    const selections = Object.assign({}, this.data.selections);
    selections[qid] = option;
    const questions = this.data.questions.map(function (q) {
      if (q.question_id !== qid) {
        return q;
      }
      return Object.assign({}, q, { selected: option });
    });
    this.setData({ selections: selections, questions: questions, submitError: '' });
  },

  /** 模拟提交：不发请求，用本地虚拟答案判分，仅演示 attempt_id 幂等规则。 */
  submit() {
    const questions = this.data.questions;
    const selections = this.data.selections;
    const answers = [];
    for (let i = 0; i < questions.length; i += 1) {
      const q = questions[i];
      const selected = selections[q.question_id];
      if (!selected) {
        this.setData({ submitError: '请先选完所有题目（演示校验）' });
        return;
      }
      answers.push({ question_id: q.question_id, selected_option: selected });
    }

    const decision = attempt.decideAttemptId(this.attemptState, answers);
    this.attemptState = { attemptId: decision.attemptId, fingerprint: decision.fingerprint };

    const mock = mockAttempts[this.data.story.story_id];
    const results = questions.map(function (q) {
      const m = mock.attempt.results.find(function (r) {
        return r.question_id === q.question_id;
      });
      const selected = selections[q.question_id];
      return {
        question_id: q.question_id,
        question: q.question,
        selected_option: selected,
        correct_option: m.correct_option,
        is_correct: selected === m.correct_option,
        evidence: m.evidence
      };
    });
    const score = results.filter(function (r) {
      return r.is_correct;
    }).length;

    this.setData({
      submitError: '',
      result: {
        attempt_id: decision.attemptId,
        score: score,
        total: questions.length,
        results: results,
        reuse: decision.reuse,
        fromHistory: false
      }
    });
  },

  /** 历史记录重开：展示虚拟 attempt 结果。 */
  showHistoryAttempt(storyId) {
    const mock = mockAttempts[storyId];
    if (!mock) {
      return;
    }
    this.setData({
      result: {
        attempt_id: mock.attempt.attempt_id,
        score: mock.attempt.score,
        total: mock.attempt.total,
        results: mock.attempt.results,
        reuse: false,
        fromHistory: true
      }
    });
  }
});
