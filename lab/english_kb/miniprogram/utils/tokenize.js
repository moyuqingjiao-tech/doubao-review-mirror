'use strict';
/**
 * H3-1 纯函数：与冻结实现同口径的文本切分（token / 句子）。
 *
 * 权威口径来源（只读，H3-1 不得修改）：
 *   lab/english_kb/kb.py               normalize_text        （撇号归一）
 *   lab/english_kb/reading.py          TOKEN_RE = [A-Za-z]+(?:'[A-Za-z]+)?
 *   lab/english_kb/reading_explain.py  tokenize / split_sentences
 *                                      SENTENCE_END_CHARS = ".!?"  SENTENCE_WS_CHARS = " \t\r\n"
 *   lab/english_kb/frontend/app.js     tokenizeForExplain / sentenceSpansForExplain（渲染用 span）
 *
 * 校验方是服务端（token_idx / word / sent_idx / sentence 必须与服务端切分一致），
 * 因此本实现以服务端口径为准。
 *
 * 与冻结前端唯一的有意差异：冻结前端用 /\s/ 判断首尾空白，Python 的 str.strip()
 * 还会把 \u001c-\u001f 与 \u0085 视为空白。为保证与权威服务端逐项一致，这里显式使用
 * PY_STRIP_WS_RE（Python str.isspace 口径），而不是 /\s/。差异已由黄金用例覆盖。
 */

var TOKEN_RE_SOURCE = "[A-Za-z]+(?:'[A-Za-z]+)?";
var SENTENCE_END_CHARS = '.!?';
var SENTENCE_WS_CHARS = ' \t\r\n';
// Python str.strip() 视为空白的字符集合（含 \u001c-\u001f、\u0085；JS 的 \s 不含它们）
var PY_STRIP_WS_RE = /[\u0009-\u000d\u001c-\u001f\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]/;

function toText(value) {
  if (value === null || value === undefined) {
    return '';
  }
  return String(value);
}

/** 统一弯撇号为直撇号（与 kb.normalize_text 一致）。 */
function normalizeApostrophes(text) {
  return toText(text).replace(/\u2019/g, "'").replace(/\u2018/g, "'");
}

/**
 * 切词。返回 { norm, tokens:[{index, surface, start, end}] }。
 * index 从 0 开始，与服务端 tokenize 的 index 完全一致。
 */
function tokenize(text) {
  var norm = normalizeApostrophes(text);
  var re = new RegExp(TOKEN_RE_SOURCE, 'g');
  var tokens = [];
  var match;
  var index = 0;
  while ((match = re.exec(norm)) !== null) {
    tokens.push({
      index: index,
      surface: match[0],
      start: match.index,
      end: match.index + match[0].length
    });
    index += 1;
  }
  return { norm: norm, tokens: tokens };
}

/** 句末标点后紧跟空白（仅 " \t\r\n"）或文本结尾才断句。 */
function isSentenceBreak(norm, i) {
  var ch = norm.charAt(i);
  if (SENTENCE_END_CHARS.indexOf(ch) === -1) {
    return false;
  }
  var next = i + 1 < norm.length ? norm.charAt(i + 1) : '';
  return next === '' || SENTENCE_WS_CHARS.indexOf(next) !== -1;
}

function stripRange(norm, start, end) {
  var s = start;
  var e = end;
  while (s < e && PY_STRIP_WS_RE.test(norm.charAt(s))) {
    s += 1;
  }
  while (e > s && PY_STRIP_WS_RE.test(norm.charAt(e - 1))) {
    e -= 1;
  }
  return { start: s, end: e };
}

function pushSpan(out, norm, start, end) {
  var r = stripRange(norm, start, end);
  if (r.end > r.start) {
    out.push({
      index: out.length,
      text: norm.slice(r.start, r.end),
      start: r.start,
      end: r.end
    });
  }
}

/**
 * 切句并保留 span（渲染需要）。返回 { norm, sentences:[{index, text, start, end}] }。
 * sentences[i].text 与服务端 split_sentences 的第 i 项逐字一致。
 */
function sentenceSpans(text) {
  var norm = normalizeApostrophes(text);
  var out = [];
  var bufStart = 0;
  var i;
  for (i = 0; i < norm.length; i += 1) {
    if (isSentenceBreak(norm, i)) {
      pushSpan(out, norm, bufStart, i + 1);
      bufStart = i + 1;
    }
  }
  pushSpan(out, norm, bufStart, norm.length);
  return { norm: norm, sentences: out };
}

/** 与服务端 split_sentences 等价：只返回句子文本数组。 */
function splitSentences(text) {
  return sentenceSpans(text).sentences.map(function (s) {
    return s.text;
  });
}

/** 提交句解前把换行替换为空格（与冻结前端一致；服务端会做空白归一）。 */
function toSubmitSentence(sentenceText) {
  return toText(sentenceText).replace(/\n/g, ' ');
}

module.exports = {
  normalizeApostrophes: normalizeApostrophes,
  tokenize: tokenize,
  sentenceSpans: sentenceSpans,
  splitSentences: splitSentences,
  toSubmitSentence: toSubmitSentence
};
