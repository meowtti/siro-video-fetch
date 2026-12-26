// 받아쓰기 되풀이(같은 줄이 끝없이 이어지는 것)를 알아채고 막는 길 (저장소 폴더에서 node --test)
'use strict';
process.env.SIRO_NO_MAIN = '1';
const test = require('node:test');
const assert = require('node:assert');
const path = require('path');
const { whisperArgs, longestRepeat, repeatWarning, whisperSig, TOOLS } = require(path.join(__dirname, '..', 'server', 'index.js'));

const seg = (text, i) => ({ text, offsets: { from: i * 1000, to: (i + 1) * 1000 } });
const base = { modelPath: 'm.bin', wavPath: 'a.wav', outBase: 'out', language: 'ko', threads: 4, vadModelPath: 'v.bin' };

test('no_context를 켜면 앞 글을 보지 않게 하고, 끄면 인자가 전과 같다', () => {
  const off = whisperArgs({ ...base, vad: false, noContext: false });
  assert.deepStrictEqual(off, ['-m', 'm.bin', '-f', 'a.wav', '-l', 'ko', '-t', '4', '-oj', '-ojf', '-osrt', '-of', 'out', '-pp']);
  const on = whisperArgs({ ...base, vad: true, noContext: true });
  assert.strictEqual(on[on.indexOf('-mc') + 1], '0');
  assert.ok(on.includes('-sns'), '말이 아닌 소리 무시도 같이 켜야 되풀이가 멎는다');
  assert.strictEqual(on[on.indexOf('-vm') + 1], 'v.bin');
});

test('가장 길게 이어진 같은 줄을 찾는다 (빈 줄과 앞뒤 공백은 무시)', () => {
  const r = longestRepeat(['안녕', ' 네', '네 ', '', '네', '끝', '네'].map(seg));
  assert.deepStrictEqual(r, { text: '네', count: 3, from: 1, to: 5 });
  assert.strictEqual(longestRepeat([]), null);
});

test('열 번 넘게 이어지면 다시 하는 법까지 알려 준다', () => {
  const nine = Array.from({ length: 9 }, (_, i) => seg('네', i)); const ten = Array.from({ length: 10 }, (_, i) => seg('네', i));
  assert.strictEqual(repeatWarning(nine, false), null);
  assert.match(repeatWarning(ten, false), /10번.*no_context=true/);
  // 이미 켰는데도 되풀이되면 같은 말을 또 권하지 않는다
  assert.doesNotMatch(repeatWarning(ten, true), /no_context=true/);
});

test('이어하기: 끄면 전과 같은 서명이라 끝난 결과를 다시 쓰고, 켜면 새로 받아쓴다', () => {
  const j = { model: 'm', vad: true }; const src = { rel: 'a.m4a', size: 1 };
  assert.strictEqual(whisperSig({ ...j, noContext: false }, src), whisperSig(j, src));
  assert.notStrictEqual(whisperSig({ ...j, noContext: true }, src), whisperSig(j, src));
});

test('transcribe와 process_video 둘 다 no_context를 받는다', () => {
  for (const n of ['transcribe', 'process_video']) assert.strictEqual(TOOLS.find(t => t.name === n).inputSchema.properties.no_context.type, 'boolean', n);
});
