// start_download 입력 풀기 시험 (저장소 폴더에서 node --test)
// 서버를 띄우지 않고(SIRO_NO_MAIN=1) parseSource · downloadSpec만 부른다. 망에는 나가지 않는다.
'use strict';
process.env.SIRO_NO_MAIN = '1';
process.env.SIRO_OUTPUT_DIR = 'X:\\out';
const test = require('node:test');
const assert = require('node:assert');
const path = require('path');
const { parseSource, downloadSpec, TOOLS } = require(path.join(__dirname, '..', 'server', 'index.js'));

const last = (spec) => spec.args[spec.args.length - 1];
const outTpl = (spec) => spec.args[spec.args.indexOf('-o') + 1];

test('유튜브 ID는 v1.6과 같은 주소 · 같은 파일 이름', () => {
  const spec = downloadSpec({ video_id: 'AbCdEfGhIjK', start: '0', end: '30:00' });
  assert.strictEqual(spec.site, 'youtube');
  assert.strictEqual(last(spec), 'https://www.youtube.com/watch?v=AbCdEfGhIjK');
  assert.strictEqual(spec.args[spec.args.length - 2], '--');
  // v1.6은 %(id)s였다. 유튜브 %(id)s는 영상 ID 그대로라 이름이 같다
  assert.strictEqual(outTpl(spec), 'AbCdEfGhIjK_0s-1800s_720p.%(ext)s');
});

test('치지직 주소 꼴들은 chzzk_<번호>로 모인다', () => {
  for (const u of ['https://chzzk.naver.com/video/1234567', 'http://chzzk.naver.com/video/1234567/',
    'chzzk.naver.com/video/1234567', 'https://m.chzzk.naver.com/video/1234567', 'https://chzzk.naver.com/video/1234567?t=30',
    '  https://CHZZK.naver.com/video/1234567  ', 'chzzk_1234567']) {
    const s = parseSource(u);
    assert.deepStrictEqual(s, { site: 'chzzk', id: 'chzzk_1234567', url: 'https://chzzk.naver.com/video/1234567' }, u);
  }
});

test('치지직 받기 인자: 정규 주소만 넘기고 이름에 출처가 붙는다', () => {
  const spec = downloadSpec({ video_id: 'https://chzzk.naver.com/video/1234567?t=30', mode: 'video+audio' });
  assert.strictEqual(last(spec), 'https://chzzk.naver.com/video/1234567');
  assert.strictEqual(outTpl(spec), 'chzzk_1234567_full_720pav.%(ext)s');
  assert.ok(!spec.args.some(a => /cookie/i.test(a)), '쿠키 인자는 넣지 않는다');
});

test('audio 모드: 치지직은 가장 작은 화질에서 소리만 뽑고, 유튜브 인자는 v1.6 그대로', () => {
  const c = downloadSpec({ video_id: 'chzzk_7654321', mode: 'audio', start: '0', end: '30' });
  assert.strictEqual(c.args[c.args.indexOf('-f') + 1], 'ba[ext=m4a]/ba/w');
  assert.ok(c.args.includes('-x') && c.args[c.args.indexOf('--audio-format') + 1] === 'm4a');
  assert.strictEqual(outTpl(c), 'chzzk_7654321_0s-30s_audio.%(ext)s');
  const y = downloadSpec({ video_id: 'AbCdEfGhIjK', mode: 'audio' });
  assert.deepStrictEqual(y.args, ['--ignore-config', '--newline', '--no-colors', '--encoding', 'utf-8', '--no-playlist', '--no-mtime',
    '-f', 'ba[ext=m4a]/ba', '-P', 'X:\\out', '-o', 'AbCdEfGhIjK_full_audio.%(ext)s', '--', 'https://www.youtube.com/watch?v=AbCdEfGhIjK']);
});

test('치지직은 HLS 조각을 8개씩 받는다(-N 8) · 유튜브는 안 붙인다', () => {
  for (const mode of ['video', 'video+audio', 'audio']) {
    const c = downloadSpec({ video_id: 'chzzk_2345678', mode });
    const i = c.args.indexOf('--concurrent-fragments');
    assert.ok(i >= 0 && c.args[i + 1] === '8', mode);
    assert.ok(i < c.args.indexOf('--'), '주소 앞에 둔다');
    const y = downloadSpec({ video_id: 'AbCdEfGhIjK', mode });
    assert.ok(!y.args.includes('--concurrent-fragments'), `유튜브 ${mode}`);
  }
});

test('배치 video_ids: 유튜브 ID · 치지직 주소를 받아 앞머리로 모으고, 같은 것은 한 번만', () => {
  const { batchIds } = require(path.join(__dirname, '..', 'server', 'index.js'));
  assert.deepStrictEqual(
    batchIds(['AbCdEfGhIjK', 'https://chzzk.naver.com/video/7654321', 'chzzk_7654321', ' AbCdEfGhIjK ', 'chzzk.naver.com/video/2345678']),
    ['AbCdEfGhIjK', 'chzzk_7654321', 'chzzk_2345678']);
  assert.throws(() => batchIds(['AbCdEfGhIjK', 'https://www.youtube.com/watch?v=AbCdEfGhIjK']), /video_ids/);
  assert.throws(() => batchIds([]), /video_ids/);
  assert.throws(() => batchIds('AbCdEfGhIjK'), /video_ids/);
});

test('배치 상태 파일 이름 → 영상 앞머리 (치지직 포함)', () => {
  const { stateIdOf } = require(path.join(__dirname, '..', 'server', 'index.js'));
  assert.strictEqual(stateIdOf('AbCdEfGhIjK.state.json'), 'AbCdEfGhIjK');
  assert.strictEqual(stateIdOf('chzzk_7654321.state.json'), 'chzzk_7654321');
  for (const no of ['AbCdEfGhIjK.summary.json', 'batch_1.json', 'chzzk_.state.json', 'x.state.json', 'chzzk_1.state.json.tmp']) assert.strictEqual(stateIdOf(no), null, no);
});

test('process_video 도구 무늬가 배치 입력과 같은 것을 받는다', () => {
  const t = TOOLS.find(x => x.name === 'process_video');
  const re = new RegExp(t.inputSchema.properties.video_ids.items.pattern);
  for (const ok of ['AbCdEfGhIjK', 'chzzk_1234567', 'https://chzzk.naver.com/video/1234567']) assert.ok(re.test(ok), ok);
  for (const no of ['https://www.youtube.com/watch?v=AbCdEfGhIjK', 'chzzk_']) assert.ok(!re.test(no), no);
});

test('번호가 짧은 치지직(chzzk_ + 5자리 = 11글자)도 유튜브 ID로 읽지 않는다', () => {
  for (const n of ['1', '12345', '123456789012']) {
    const s = parseSource(`chzzk_${n}`);
    assert.strictEqual(s.site, 'chzzk', n);
    assert.strictEqual(s.url, `https://chzzk.naver.com/video/${n}`);
  }
  // 배치는 주소를 앞머리로 줄였다가 받기 단계에서 다시 푼다 — 그 길도 치지직으로
  const { batchIds } = require(path.join(__dirname, '..', 'server', 'index.js'));
  const [id] = batchIds(['https://chzzk.naver.com/video/12345']);
  const spec = downloadSpec({ video_id: id, mode: 'audio' });
  assert.strictEqual(last(spec), 'https://chzzk.naver.com/video/12345');
  assert.ok(spec.args.includes('--concurrent-fragments'));
});

test('그 밖의 주소 · 꼴은 거절', () => {
  for (const bad of ['', 'https://www.youtube.com/watch?v=AbCdEfGhIjK', 'https://chzzk.naver.com/live/abcd',
    'https://chzzk.naver.com/abcdef/videos', 'https://evil.example/chzzk.naver.com/video/1', 'https://chzzk.naver.com.evil.example/video/1',
    'https://chzzk.naver.com/video/12a', 'chzzk_', 'chzzk_1 --exec x', 'https://chzzk.naver.com/video/1 --exec x',
    'https://chzzk.naver.com/video/1234567890123', '-oX']) {
    assert.throws(() => parseSource(bad), /video_id/, bad);
  }
});

test('도구 정의의 pattern이 코드와 같은 것을 받는다', () => {
  const t = TOOLS.find(x => x.name === 'start_download');
  const re = new RegExp(t.inputSchema.properties.video_id.pattern);
  for (const ok of ['AbCdEfGhIjK', 'chzzk_1234567', 'https://chzzk.naver.com/video/1234567', 'm.chzzk.naver.com/video/1/']) assert.ok(re.test(ok), ok);
  for (const no of ['https://www.youtube.com/watch?v=AbCdEfGhIjK', 'https://chzzk.naver.com/live/abcd', 'https://chzzk.naver.com/video/1 x']) assert.ok(!re.test(no), no);
});

test('끊겼다 이어진 방송에서 빠른 받기가 멈추면 ffmpeg 받기로 바꾼 인자를 준다', () => {
  const { brokenStreamArgs } = require(path.join(__dirname, '..', 'server', 'index.js'));
  const spec = downloadSpec({ video_id: 'chzzk_1234567', mode: 'audio' });
  const bad = ['[hlsnative] Total fragments: 3', 'ERROR: Initialization fragment found after media fragments, unable to download'];
  const again = brokenStreamArgs(spec.args, bad);
  assert.strictEqual(again[again.indexOf('--downloader') + 1], 'm3u8:ffmpeg');
  assert.ok(!again.includes('--concurrent-fragments') && again.indexOf('--downloader') < again.indexOf('--'));
  assert.strictEqual(again[again.length - 1], spec.url);
  // 다른 까닭의 실패나, 이미 바꿔 본 뒤에는 되풀이하지 않는다
  assert.strictEqual(brokenStreamArgs(spec.args, ['ERROR: HTTP Error 403']), null);
  assert.strictEqual(brokenStreamArgs(again, bad), null);
});
