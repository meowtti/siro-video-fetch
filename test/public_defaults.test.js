// 누구 컴퓨터에서나 말이 되는 기본값인지 본다 (저장소 폴더에서 node --test)
// 서버를 띄우지 않고 값만 읽는다. 망에는 나가지 않는다.
'use strict';
process.env.SIRO_NO_MAIN = '1';
const test = require('node:test');
const assert = require('node:assert');
const { execFileSync } = require('node:child_process');
const fs = require('fs');
const os = require('os');
const path = require('path');

const ENTRY = path.join(__dirname, '..', 'server', 'index.js');
const server = require(ENTRY);
const manifest = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'manifest.json'), 'utf8'));

// 저장 폴더는 불러올 때 정해지므로 새 프로세스에서 읽는다
function outDirWith(value) {
  const env = Object.assign({}, process.env, { SIRO_NO_MAIN: '1' });
  delete env.SIRO_OUTPUT_DIR;
  if (value !== undefined) env.SIRO_OUTPUT_DIR = value;
  return execFileSync(process.execPath, ['-e', 'process.stdout.write(require(process.argv[1]).OUT_DIR)', ENTRY], { env, encoding: 'utf8' });
}

test('저장 폴더를 안 정하면 내 동영상 폴더 아래를 쓴다', () => {
  const want = path.join(os.homedir(), 'Videos', 'siro-video-fetch');
  assert.strictEqual(outDirWith(undefined), want);
  assert.strictEqual(outDirWith(''), want);
  // 앱이 빈 설정을 치환하지 않고 그대로 넘길 때
  assert.strictEqual(outDirWith('${user_config.output_dir}'), want);
});

test('저장 폴더를 정하면 그대로 쓴다', () => {
  assert.strictEqual(outDirWith('X:\\out'), 'X:\\out');
});

test('배치 기본 묶음은 화면 배치를 가정하지 않는다', () => {
  const outs = server.MC_PRESETS[server.BATCH_DEFAULT_PRESET];
  assert.ok(outs && outs.length);
  assert.ok(outs.every(o => !o.crop), '기본 묶음에 영역 자르기가 있으면 다른 화면 배치에서 엉뚱한 곳을 자른다');
});

test('자막 이름표는 정해 줄 때만 뺀다', () => {
  assert.strictEqual(server.CAP_LABEL_DEFAULT, '');
  const py = fs.readFileSync(path.join(__dirname, '..', 'server', 'siro_ocr.py'), 'utf8');
  assert.match(py, /'--cap-label', default=''/);
});

test('manifest: 판 번호와 도구 목록이 코드와 같고, 고정된 저장 경로가 없다', () => {
  assert.strictEqual(manifest.version, server.SERVER_VERSION);
  assert.deepStrictEqual(manifest.tools.map(t => t.name).sort(), server.TOOLS.map(t => t.name).sort());
  assert.strictEqual(manifest.user_config.output_dir.default, undefined);
});
