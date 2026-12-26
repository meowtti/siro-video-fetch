// 처음 까는 사람의 PC에서 깨지거나 위험해지는 길 (저장소 폴더에서 node --test)
'use strict';
process.env.SIRO_NO_MAIN = '1';
const test = require('node:test');
const assert = require('node:assert');
const { execFileSync } = require('node:child_process');
const fs = require('fs');
const path = require('path');
const SERVER = path.join(__dirname, '..', 'server');
const s = require(path.join(SERVER, 'index.js'));
const js = fs.readFileSync(path.join(SERVER, 'index.js'), 'utf8');
const WIN = process.platform === 'win32';

function valueWith(env, expr) {
  const e = Object.assign({}, process.env, { SIRO_NO_MAIN: '1', SIRO_OUTPUT_DIR: '', SIRO_TOOLS_DIR: '', SIRO_OCR_DIR: '' }, env);
  return JSON.parse(execFileSync(process.execPath, ['-e', `const s=require(process.argv[1]);process.stdout.write(JSON.stringify(${expr}))`, path.join(SERVER, 'index.js')], { env: e, encoding: 'utf8' }));
}

test('서버가 읽는 곁 파일이 다 들어 있다', () => {
  const py = fs.readFileSync(path.join(SERVER, 'siro_ocr.py'), 'utf8');
  const names = [...js.matchAll(/__dirname, '([^']+\.\w+)'/g), ...py.matchAll(/HERE, '([^']+\.\w+)'/g), ...js.matchAll(/'(requirements-ocr-[\w-]+\.txt)'/g)].map(m => m[1]);
  assert.ok(names.includes('ocr_test.png') && names.length >= 9, names.join());
  for (const n of names) assert.ok(fs.existsSync(path.join(SERVER, n)), `${n} 없음`);
});

test('도구 폴더를 어디로 정하든 지우고 쓰는 곳은 그 아래 전용 폴더다', { skip: !WIN }, () => {
  const own = path.join('D:\\dev', 'siro-video-fetch');
  for (const env of [{ SIRO_TOOLS_DIR: 'D:\\dev' }, { SIRO_OCR_DIR: 'D:\\dev' }, { SIRO_TOOLS_DIR: 'D:\\dev', SIRO_OCR_DIR: 'D:\\dev' }]) {
    const v = valueWith(env, '{t:s.TOOLS_DIR,o:s.OCR_DIR}');
    if (env.SIRO_TOOLS_DIR) assert.strictEqual(v.t, path.join(own, 'whisper'));
    assert.strictEqual(v.o, path.join(own, 'ocr'));
  }
});

test('설정에 붙은 따옴표를 벗기고, 전체 경로가 아닌 저장 폴더는 쓰지 않는다', { skip: !WIN }, () => {
  assert.strictEqual(valueWith({ SIRO_OUTPUT_DIR: '"D:\\my video"' }, 's.OUT_DIR'), 'D:\\my video');
  const v = valueWith({ SIRO_OUTPUT_DIR: 'video' }, '{d:s.OUT_DIR,n:s.OUT_DIR_NOTE}');
  assert.ok(path.isAbsolute(v.d) && v.n.includes('video'));
});

test('-로 시작하는 이름도 OCR 인자로 값이 붙어 간다', () => {
  for (const f of ['input-rel', 'clip-json-rel', 'source', 'cap-label', 'pattern']) {
    assert.ok(js.includes(`\`--${f}=\${`), f);
    assert.ok(!js.includes(`'--${f}',`), f);
  }
});

test('배치: 이름이 무엇이든 정해 준 영역은 글자를 읽는다', () => {
  for (const n of ['chat', 'subtitle', 'chat_left']) assert.ok(s.defaultOcrFor(n).mode, n);
  assert.strictEqual(s.defaultOcrFor('caption').mode, 'caption');
});

test('사용자의 yt-dlp 설정 파일이 끼어들지 않는다', () => {
  assert.strictEqual(s.downloadSpec({ video_id: 'AbCdEfGhIjK' }).args[0], '--ignore-config');
});

test('프레임 폴더 이름의 %는 번호 틀로 읽히지 않는다', () => {
  assert.strictEqual(s.framePattern('D:\\v\\100% real'), path.join('D:\\v\\100%% real', '%05d.jpg'));
});

test('배치도 언어를 받고, 언어가 다르면 끝난 결과를 다시 쓰지 않는다', () => {
  assert.ok(s.TOOLS.find(t => t.name === 'process_video').inputSchema.properties.language);
  const j = { model: 'm', vad: true }, src = { rel: 'a', size: 1 };
  assert.strictEqual(s.whisperSig({ ...j, language: 'ko' }, src), s.whisperSig(j, src));
  assert.notStrictEqual(s.whisperSig({ ...j, language: 'en' }, src), s.whisperSig(j, src));
});

test('도구 설명에 옛 판 이력을 적지 않는다', () => {
  assert.doesNotMatch(JSON.stringify(s.TOOLS), /v1\.\d/);
});
