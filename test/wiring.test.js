// 도우미 함수가 실제 길에 이어져 있나 (저장소 폴더에서 node --test)
// yt-dlp 자리에 가짜를 끼워 넣어서 망에는 나가지 않는다.
'use strict';
const fs = require('fs');
const os = require('os');
const path = require('path');
const childProcess = require('node:child_process');
const OUT = fs.mkdtempSync(path.join(os.tmpdir(), 'siro-wire-'));
process.env.SIRO_NO_MAIN = '1';
process.env.SIRO_OUTPUT_DIR = OUT;

// 가짜 yt-dlp: 첫 번은 끊긴 방송 오류, --downloader가 붙으면 성공
const calls = [];
const realSpawn = childProcess.spawn;
childProcess.spawn = function (cmd, args, opts) {
  if (cmd !== 'yt-dlp') return realSpawn.apply(this, arguments);
  calls.push(args);
  const ok = args.includes('--downloader');
  const say = ok ? `console.log('[download] Destination: x.mp4')` : `console.error('ERROR: Initialization fragment found after media fragments, unable to download');process.exitCode=1`;
  return realSpawn.call(this, process.execPath, ['-e', say], opts);
};
const ENTRY = path.join(__dirname, '..', 'server', 'index.js');
const s = require(ENTRY);
const test = require('node:test');
const assert = require('node:assert');
test.after(() => fs.rmSync(OUT, { recursive: true, force: true }));

test('끊긴 방송이면 받기 작업이 ffmpeg 받기로 한 번만 다시 한다', async () => {
  s.startDownload({ video_id: 'chzzk_1234567' });
  let st = '';
  for (let i = 0; i < 100; i++) {
    st = await s.callTool('job_status', {});
    if (/상태: *done|done/.test(st)) break;
    await new Promise(r => setTimeout(r, 50));
  }
  assert.match(st, /done/);
  assert.strictEqual(calls.length, 2);
  assert.ok(!calls[0].includes('--downloader') && calls[1].includes('--downloader'));
});

test('서버가 사진을 그림 응답으로 내보낸다 (stdio)', () => {
  const d = path.join(OUT, 'frames', 'a');
  fs.mkdirSync(d, { recursive: true });
  fs.writeFileSync(path.join(d, '00001.jpg'), Buffer.from([0xff, 0xd8, 0xff]));
  const env = Object.assign({}, process.env, { SIRO_OUTPUT_DIR: OUT });
  delete env.SIRO_NO_MAIN;
  const input = JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'tools/call', params: { name: 'show_images', arguments: { folder: 'frames\\a' } } }) + '\n';
  const out = childProcess.execFileSync(process.execPath, [ENTRY], { env, input, encoding: 'utf8' });
  const types = JSON.parse(out.trim().split('\n')[0]).result.content.map(c => c.type);
  assert.deepStrictEqual(types, ['text', 'image', 'text']);
});

test('저장 폴더 밖으로 이어진 폴더는 보여 주지 않는다', { skip: process.platform !== 'win32' }, () => {
  const outside = fs.mkdtempSync(path.join(os.tmpdir(), 'siro-outside-'));
  try {
    fs.writeFileSync(path.join(outside, '00001.jpg'), 'x');
    fs.mkdirSync(path.join(OUT, 'frames'), { recursive: true });
    fs.symlinkSync(outside, path.join(OUT, 'frames', 'link'), 'junction');
    assert.throws(() => s.showImages({ folder: 'frames\\link' }), /저장 폴더 밖/);
  } finally {
    fs.rmSync(path.join(OUT, 'frames', 'link'), { force: true, recursive: false });
    fs.rmSync(outside, { recursive: true, force: true });
  }
});

test('SHA-256을 모르는 실행 파일은 설치하지 않는다', () => {
  assert.throws(() => s.needDigest({ name: 'w.zip', sha256: null }), /SHA-256/);
  assert.strictEqual(s.needDigest({ name: 'w.zip', sha256: 'a' }).sha256, 'a');
  assert.match(fs.readFileSync(ENTRY, 'utf8'), /asset = needDigest\(await resolveLatestAsset/);
});

test('끝난 받아쓰기는 설정이 모두 같을 때만 다시 쓴다', () => {
  const j = { model: 'm', vad: true, language: 'ko', noContext: false }, src = { rel: 'a.m4a' };
  const meta = { model: 'm', vad: true, language: 'ko', no_context: false, source: 'a.m4a', offset_seconds: 0 };
  assert.ok(s.sameTranscript(meta, j, src));
  for (const d of [{ language: 'en' }, { vad: false }, { no_context: true }, { model: 'x' }, { source: 'b' }, { offset_seconds: 3 }]) {
    assert.ok(!s.sameTranscript({ ...meta, ...d }, j, src), JSON.stringify(d));
  }
  assert.match(fs.readFileSync(ENTRY, 'utf8'), /if \(sameTranscript\(m, j, src\)/);
});

test('화면이 조금만 바뀌어도 읽는 기준이 도구와 배치에 똑같이 들어간다', () => {
  assert.strictEqual(s.ocrClipOptions({}).o.threshold, 3);
  assert.strictEqual(s.defaultOcrFor('chat').threshold, 3);
});

test('언어 칸은 코드 꼴만 받는다', () => {
  assert.strictEqual(s.languageOpt(undefined), 'ko');
  assert.strictEqual(s.languageOpt(' EN '), 'en');
  for (const bad of ['korean', 'k', '--x', 'ko;']) assert.throws(() => s.languageOpt(bad), /language/, bad);
});
