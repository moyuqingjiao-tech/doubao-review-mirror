'use strict';
/**
 * H3-1 纯函数：attempt_id 生成与幂等规则。
 *
 * 规则来源（GPT 裁定 Q-H3-B 接受）：
 *   - 格式必须匹配 ^[A-Za-z0-9_-]{8,64}$（服务端 ATTEMPT_ID_RE）
 *   - 优先使用 crypto.randomUUID()，否则回退 "att_" + Date.now() + "_" + Math.random().toString(16).slice(2,12)
 *   - 同一份答案重试必须复用同一 attempt_id（服务端幂等）
 *   - 用户修改答案必须换新 attempt_id（否则服务端 409 attempt_conflict）
 *
 * H3-1 不实现、也不允许实现的相邻问题（留给 H3-3 设计）：
 *   本阶段禁止任何本地持久化，因此 attempt_id 只存在于内存。进程被杀后无法判断上一次提交是否成功，
 *   H3-3 必须给出处理方案：不得在无法判断时自动生成新 ID 再提交（可能产生重复记录）。
 */

var ATTEMPT_ID_RE = /^[A-Za-z0-9_-]{8,64}$/;

function isValidAttemptId(id) {
  return typeof id === 'string' && ATTEMPT_ID_RE.test(id);
}

function pickCrypto(opts) {
  if (opts && Object.prototype.hasOwnProperty.call(opts, 'crypto')) {
    return opts.crypto;
  }
  if (typeof globalThis !== 'undefined' && globalThis && globalThis.crypto) {
    return globalThis.crypto;
  }
  return null;
}

/**
 * 生成 attempt_id。
 * opts 可注入 { crypto, now, random } 以便单元测试（生产调用不传）。
 */
function newAttemptId(opts) {
  var o = opts || {};
  var cryptoObj = pickCrypto(o);
  if (cryptoObj && typeof cryptoObj.randomUUID === 'function') {
    return String(cryptoObj.randomUUID());
  }
  var now = typeof o.now === 'function' ? o.now() : Date.now();
  var rnd = typeof o.random === 'function' ? o.random() : Math.random();
  return 'att_' + now + '_' + rnd.toString(16).slice(2, 12);
}

/** 答案指纹：只取 question_id 与 selected_option，按数组顺序拼接。 */
function answersFingerprint(answers) {
  var list = Array.isArray(answers) ? answers : [];
  var parts = list.map(function (a) {
    var q = a && a.question_id !== undefined && a.question_id !== null ? String(a.question_id) : '';
    var s = a && a.selected_option !== undefined && a.selected_option !== null ? String(a.selected_option) : '';
    return q + '\u0001' + s;
  });
  return JSON.stringify(parts);
}

/**
 * 决定本次提交使用哪个 attempt_id。
 * state: { attemptId, fingerprint } 或 null
 * 返回 { attemptId, fingerprint, reuse }
 */
function decideAttemptId(state, answers, opts) {
  var fp = answersFingerprint(answers);
  if (state && isValidAttemptId(state.attemptId) && state.fingerprint === fp) {
    return { attemptId: state.attemptId, fingerprint: fp, reuse: true };
  }
  return { attemptId: newAttemptId(opts), fingerprint: fp, reuse: false };
}

module.exports = {
  isValidAttemptId: isValidAttemptId,
  newAttemptId: newAttemptId,
  answersFingerprint: answersFingerprint,
  decideAttemptId: decideAttemptId
};
