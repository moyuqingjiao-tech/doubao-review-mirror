/**
 * H3-1 纯函数单元测试（Node，无第三方依赖）。
 *
 * 期望值来源：tests/golden_expected.json —— 由 tests/gen_golden.py 调用**冻结实现**
 * （reading_explain.tokenize / split_sentences）生成，禁止手写、禁止客户端自比。
 *
 * 用法：
 *   node lab/english_kb/miniprogram/tests/run_tests.mjs
 */
import { createRequire } from 'node:module';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const here = path.dirname(fileURLToPath(import.meta.url));

const tk = require(path.join(here, '..', 'utils', 'tokenize.js'));
const at = require(path.join(here, '..', 'utils', 'attempt.js'));

const golden = JSON.parse(fs.readFileSync(path.join(here, 'golden_expected.json'), 'utf8'));

let total = 0;
let passed = 0;
const failures = [];

function check(name, cond, detail) {
  total += 1;
  if (cond) {
    passed += 1;
  } else {
    failures.push({ name, detail: detail === undefined ? '' : detail });
  }
}

function eq(name, got, want) {
  const g = JSON.stringify(got);
  const w = JSON.stringify(want);
  check(name, g === w, `got=${g} want=${w}`);
}

// ---------------------------------------------------------------- 1. 黄金用例
for (const c of golden.cases) {
  const t = tk.tokenize(c.text);
  eq(`golden.tokens.${c.id}`, t.tokens, c.tokens);
  eq(`golden.sentences.${c.id}`, tk.splitSentences(c.text), c.sentences);

  // span 与文本数组必须自洽（渲染依赖 span）
  const spans = tk.sentenceSpans(c.text).sentences;
  eq(`golden.spanTexts.${c.id}`, spans.map((s) => s.text), c.sentences);
  const spanOk = spans.every((s, i) => s.index === i && s.end > s.start && c.text.length >= 0);
  check(`golden.spanShape.${c.id}`, spanOk, JSON.stringify(spans));
}

// ---------------------------------------------------------------- 2. 归一化
eq('normalize.curly', tk.normalizeApostrophes('It\u2019s Tom\u2018s'), "It's Tom's");
eq('normalize.null', tk.normalizeApostrophes(null), '');
eq('normalize.undefined', tk.normalizeApostrophes(undefined), '');
eq('normalize.number', tk.normalizeApostrophes(123), '123');

// ---------------------------------------------------------------- 3. 提交句归一
eq('submit.newline', tk.toSubmitSentence('Line one.\nLine two.'), 'Line one. Line two.');
eq('submit.noop', tk.toSubmitSentence('Hello world.'), 'Hello world.');
eq('submit.null', tk.toSubmitSentence(null), '');

// ---------------------------------------------------------------- 4. attempt_id
check('attempt.valid.uuid', at.isValidAttemptId('3f1c2b1a-0d4e-4a7c-9c1b-2f5e6d7a8b9c'));
check('attempt.valid.fallback', at.isValidAttemptId('att_1700000000000_0123456789'));
check('attempt.invalid.short', !at.isValidAttemptId('att_1'));
check('attempt.invalid.chars', !at.isValidAttemptId('att_!!@@##'));
check('attempt.invalid.long', !at.isValidAttemptId('a'.repeat(65)));
check('attempt.invalid.type', !at.isValidAttemptId(12345));
check('attempt.invalid.empty', !at.isValidAttemptId(''));

const uuidId = at.newAttemptId({ crypto: { randomUUID: () => '11111111-2222-3333-4444-555555555555' } });
eq('attempt.new.uuid', uuidId, '11111111-2222-3333-4444-555555555555');

const fb = at.newAttemptId({ crypto: null, now: () => 1700000000000, random: () => 0.123456789 });
check('attempt.new.fallback.format', /^att_1700000000000_[0-9a-f]{1,10}$/.test(fb), fb);
check('attempt.new.fallback.valid', at.isValidAttemptId(fb), fb);

// 默认路径（不注入）也必须产出合法 ID
const dflt = at.newAttemptId();
check('attempt.new.default.valid', at.isValidAttemptId(dflt), dflt);

// ---------------------------------------------------------------- 5. 幂等规则
const answersA = [
  { question_id: 'q1', selected_option: 'A' },
  { question_id: 'q2', selected_option: 'B' }
];
const answersB = [
  { question_id: 'q1', selected_option: 'A' },
  { question_id: 'q2', selected_option: 'C' }
];

eq('fp.same', at.answersFingerprint(answersA), at.answersFingerprint(JSON.parse(JSON.stringify(answersA))));
check('fp.diff', at.answersFingerprint(answersA) !== at.answersFingerprint(answersB));
check('fp.order', at.answersFingerprint(answersA) !== at.answersFingerprint([answersA[1], answersA[0]]));
eq('fp.empty', at.answersFingerprint([]), '[]');
eq('fp.notarray', at.answersFingerprint(null), '[]');

let seq = 0;
const det = { crypto: null, now: () => 1700000000000 + seq, random: () => 0.5 };

const first = at.decideAttemptId(null, answersA, det);
seq += 1;
check('decide.first.new', first.reuse === false && at.isValidAttemptId(first.attemptId), JSON.stringify(first));

const retry = at.decideAttemptId({ attemptId: first.attemptId, fingerprint: first.fingerprint }, answersA, det);
seq += 1;
check('decide.retry.reuse', retry.reuse === true && retry.attemptId === first.attemptId, JSON.stringify(retry));

const changed = at.decideAttemptId({ attemptId: first.attemptId, fingerprint: first.fingerprint }, answersB, det);
check('decide.changed.newid', changed.reuse === false && changed.attemptId !== first.attemptId, JSON.stringify(changed));

const badState = at.decideAttemptId({ attemptId: 'bad', fingerprint: first.fingerprint }, answersA, det);
check('decide.badstate.newid', badState.reuse === false && at.isValidAttemptId(badState.attemptId), JSON.stringify(badState));

// ---------------------------------------------------------------- 输出
console.log('H3-1 UNIT RESULT: %d/%d PASSED', passed, total);
if (failures.length > 0) {
  console.log('FAILURES:');
  for (const f of failures) {
    console.log(' - ' + f.name + ' :: ' + f.detail);
  }
  process.exit(1);
}
console.log('golden cases: %d (authority: reading_explain.py)', golden.case_count);
process.exit(0);
