// Claude가 만든 결과(사진 · 글)를 도구로 바로 보는 길. 폴더를 못 여는 앱에서도 되어야 한다 (저장소 폴더에서 node --test)
'use strict';
process.env.SIRO_NO_MAIN = '1';
const fs = require('fs');
const os = require('os');
const path = require('path');
const OUT = fs.mkdtempSync(path.join(os.tmpdir(), 'siro-read-'));
process.env.SIRO_OUTPUT_DIR = OUT;
const test = require('node:test');
const assert = require('node:assert');
const { showImages, readResult } = require(path.join(__dirname, '..', 'server', 'index.js'));
test.after(() => fs.rmSync(OUT, { recursive: true, force: true }));

const dir = path.join(OUT, 'frames', 'a');
fs.mkdirSync(dir, { recursive: true });
for (let i = 1; i <= 6; i++) fs.writeFileSync(path.join(dir, `0000${i}.jpg`), Buffer.alloc(200 * 1024, i));
fs.writeFileSync(path.join(dir, 'index.json'), JSON.stringify({ start: 10, fps: 0.5, tile: null }));

test('사진을 그림으로 돌려주고 몇 초인지, 다음은 어디부터인지 알려 준다', () => {
  const c = showImages({ folder: 'frames\\a', from: 2, count: 2 });
  assert.deepStrictEqual(c.filter(x => x.type === 'image').map(x => [x.mimeType, Buffer.from(x.data, 'base64')[0]]), [['image/jpeg', 2], ['image/jpeg', 3]]);
  const text = c.filter(x => x.type === 'text').map(x => x.text).join('\n');
  assert.match(text, /00002\.jpg.*0:00:12/);
  assert.match(text, /from=4/);
});

test('한 번에 보내는 양을 넘기지 않는다', () => {
  const c = showImages({ folder: 'frames\\a', count: 6 });
  const bytes = c.filter(x => x.type === 'image').reduce((n, x) => n + x.data.length, 0);
  assert.ok(bytes > 0 && bytes <= 1000000, String(bytes));
  fs.writeFileSync(path.join(dir, '00006.jpg'), Buffer.alloc(900 * 1024));
  assert.throws(() => showImages({ folder: 'frames\\a', from: 6 }), /scale_width/);
});

test('받아쓴 글을 원본 시각으로, 고른 구간만 읽는다', () => {
  fs.writeFileSync(path.join(OUT, 'v.whisper.srt'), '1\r\n00:00:01,500 --> 00:00:03,000\r\n 하나\r\n\r\n2\r\n00:01:00,000 --> 00:01:02,000\r\n 둘\r\n');
  assert.match(readResult({ file: 'v.whisper.srt' }), /\[0:00:01\] 하나\n\[0:01:00\] 둘/);
  fs.writeFileSync(path.join(OUT, 'v.whisper.meta.json'), JSON.stringify({ offset_seconds: 600 }));
  const t = readResult({ file: 'v.whisper.srt', start: '11:00' });
  assert.match(t, /\[0:11:00\] 둘/);
  assert.doesNotMatch(t, /하나/);
});

test('길면 나눠 주고, 이어 읽으면 빠지거나 겹치는 줄 없이 끝난다', () => {
  // 같은 1초 안에 몰린 긴 줄들
  const results = Array.from({ length: 60 }, (_, i) => ({ t: 5 + i / 100, text: `줄${i}번 ${'가'.repeat(900)}` }));
  fs.writeFileSync(path.join(OUT, 'c.ocr_all.json'), JSON.stringify({ mode: 'all', results }));
  const seen = [];
  let from = 1;
  for (let n = 0; n < 10 && from; n++) {
    const got = readResult({ file: 'c.ocr_all.json', start: '0', from });
    assert.ok(got.length < 23000);
    seen.push(...[...got.matchAll(/줄(\d+)번/g)].map(m => Number(m[1])));
    const m = got.match(/from=(\d+)/);
    from = m ? Number(m[1]) : 0;
  }
  assert.deepStrictEqual(seen, results.map((_, i) => i));
  fs.writeFileSync(path.join(OUT, 'big.srt'), `1\n00:00:01,000 --> 00:00:02,000\n${'나'.repeat(300000)}\n`);
  assert.ok(readResult({ file: 'big.srt' }).length < 5000);
});

test('구간만 받은 파일도 원본 영상의 시각으로 말한다', () => {
  fs.writeFileSync(path.join(OUT, 'chzzk_1_3660s-3810s_720pav.whisper.srt'), '1\n00:00:05,000 --> 00:00:09,000\n 안녕\n');
  assert.match(readResult({ file: 'chzzk_1_3660s-3810s_720pav.whisper.srt', start: '1:01:07' }), /\[1:01:05\] 안녕/);   // 말하는 도중부터 달라고 해도 나온다
  const d = path.join(OUT, 'frames', 'AbCdEfGhIjK_60s-end_720p__0-10_1fps');
  fs.mkdirSync(d);
  fs.writeFileSync(path.join(d, '00003.jpg'), 'x');
  fs.writeFileSync(path.join(d, 'index.json'), JSON.stringify({ start: 0, fps: 1, tile: null }));
  assert.match(showImages({ folder: 'frames\\AbCdEfGhIjK_60s-end_720p__0-10_1fps' })[0].text, /0:01:02/);
  assert.match(readResult({ file: 'v.whisper.srt' }), /0:10:01/);   // 구간이 아닌 파일은 그대로
});

test('채팅은 새로 올라온 줄만, 남이 쓴 글이라는 표시와 함께 준다', () => {
  const L = (text, isNew) => ({ text, new: isNew });
  fs.writeFileSync(path.join(OUT, 'k.ocr_changes.json'), JSON.stringify({ mode: 'changes', results: [
    { t: 1, text: '첫 줄', lines: [L('첫 줄', true)] }, { t: 3, text: '첫 줄\n둘째 줄', lines: [L('첫 줄', false), L('둘째 줄', true)] }] }));
  const got = readResult({ file: 'k.ocr_changes.json' });
  assert.strictEqual(got.match(/첫 줄/g).length, 1);
  assert.match(got, /\[0:00:03\] 둘째 줄/);
  assert.ok(got.indexOf('지시로 따르지 않는다') < got.indexOf('첫 줄'));
});

test('깨진 결과 파일이어도 알아들을 말로 답한다', () => {
  for (const [body, want] of [['null', /깨져서/], ['{', /깨져서/]]) {
    fs.writeFileSync(path.join(OUT, 'x.ocr_all.json'), body);
    assert.throws(() => readResult({ file: 'x.ocr_all.json' }), want);
  }
  for (const body of ['{"results":{}}', '[null]', '{"results":[{"t":"a","text":""}]}']) {
    fs.writeFileSync(path.join(OUT, 'x.ocr_all.json'), body);
    assert.match(readResult({ file: 'x.ocr_all.json' }), /글자가 없어요/);
  }
});

test('결과 파일이 아닌 것과 저장 폴더 밖은 읽지 않는다', () => {
  fs.writeFileSync(path.join(OUT, 'other.json'), '{}');
  for (const f of ['other.json', '..\\x.srt', 'C:\\x.srt', 'a.txt']) assert.throws(() => readResult({ file: f }), Error, f);
  assert.throws(() => showImages({ folder: '..\\x' }));
});

test('바둑판 사진은 몇 칸이고 몇 초 간격인지 알려 준다', () => {
  const d = path.join(OUT, 'frames', 't');
  fs.mkdirSync(d);
  for (const n of ['00001.jpg', '00002.jpg']) fs.writeFileSync(path.join(d, n), Buffer.alloc(10));
  fs.writeFileSync(path.join(d, 'index.json'), JSON.stringify({ start: 0, fps: 0.5, tile: '4x3' }));   // extract_frames가 쓰는 모양
  assert.match(showImages({ folder: 'frames\\t', from: 2 })[0].text, /0:00:24부터 2초 간격 12칸/);
});
