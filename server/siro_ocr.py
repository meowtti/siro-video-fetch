#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# siro_ocr.py - '시로 영상 도구'(siro-video-fetch) 확장 전용 RapidOCR 실행 스크립트.
# 확장 서버(index.js)가 확장 전용 Python 환경(venv)의 python으로만 실행한다. 셸을 거치지 않고 인자 배열로 받는다.
#
# 동작(첫 인자):
#   info    - 설치된 버전·실행 제공자(provider) 목록을 JSON 한 줄로
#   mkkeys  - PaddlePaddle 공식 ONNX의 inference.yml 에서 인식 글자 목록(keys) 파일 만들기
#   warmup  - 모델을 불러와 시험 사진을 읽고, 장치(CUDA·DML 고성능/저전력·CPU)별 속도를 재서 JSON 한 줄로
#   clip    - make_clip 결과 영상을 읽어 OCR (mode: changes / caption / all)
#   folder  - 사진 폴더를 OCR (ocr_images 와 같은 모양 + score·box)
#
# 1.1.0 (확장 v1.5): 장치 cuda(onnxruntime-gpu 환경) 추가, --dml-device minimum_power 로 내장 GPU 고르기,
#   --strict(요청한 장치가 안 되면 CPU로 내려가지 않고 실패), --workers/--prefetch(겹쳐 돌리기:
#   영상 풀기·차이 계산은 본 스레드가 앞서 가고, OCR은 엔진 N개가 동시에. 결과는 프레임 순서대로 모아서
#   1.0.0 과 같은 결과를 낸다).
#
# 표준출력 줄 규칙 (index.js 가 읽는다):
#   progress <i>/<N>        진행률
#   log <글>                 로그 한 줄
#   result <json>           info / warmup / mkkeys 결과
#   done <json>             clip / folder 요약
#   error <code> <글>        실패 이유 (종료코드와 같이)
# 종료코드: 0 정상 / 2 인자 오류 / 3 모델 없음 / 4 OCR 엔진 준비 실패 / 5 입력(영상·사진) 읽기 실패 / 1 그 밖
import argparse
import collections
import difflib
import fnmatch
import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time

SCRIPT_VERSION = '1.1.0'
CKPT_SEC = float(os.environ.get('SIRO_OCR_CKPT_SEC') or 60)   # 중간 저장 간격(초). 환경변수는 시험용
IS_WIN = os.name == 'nt'
HERE = os.path.dirname(os.path.abspath(__file__))

# 워밍업 시험 사진(ocr_test.png)에 그려 둔 글자
TEST_LINES = ['오늘 점심은 순대국 어때요?', '안녕하세요 반갑습니다', 'Hello world  글자 읽기 시험',
              '영상 도구 OCR 준비 완료 2026']

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace', line_buffering=True)
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:  # noqa: BLE001
    pass


class Fail(Exception):
    def __init__(self, code, key, msg):
        super().__init__(msg)
        self.code, self.key, self.msg = code, key, msg


def out(kind, payload=''):
    if not isinstance(payload, str):
        payload = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
    sys.stdout.write(f'{kind} {payload}\n' if payload != '' else f'{kind}\n')
    sys.stdout.flush()


def log(msg):
    out('log', str(msg).replace('\r', ' ').replace('\n', ' | '))


_last_prog = [0.0]
_ocr_count = [None]


def progress(i, n, force=False):
    now = time.time()
    if force or now - _last_prog[0] >= 0.25 or i >= n:
        _last_prog[0] = now
        out('progress', f'{i}/{n}' + (f' {_ocr_count[0]}' if _ocr_count[0] is not None else ''))


# ─────────────────────────── 버전·환경 ───────────────────────────
def dist_version(name):
    try:
        from importlib import metadata
        return metadata.version(name)
    except Exception:  # noqa: BLE001
        return None


def env_info():
    info = {'script': SCRIPT_VERSION, 'python': sys.version.split()[0], 'executable': sys.executable,
            'platform': sys.platform}
    try:
        import platform
        info['os'] = platform.platform()
    except Exception:  # noqa: BLE001
        pass
    for mod, key in (('numpy', 'numpy'), ('cv2', 'opencv')):
        try:
            m = __import__(mod)
            info[key] = getattr(m, '__version__', '?')
        except Exception as e:  # noqa: BLE001
            info[key] = None
            info[key + '_error'] = str(e)[:300]
    try:
        import onnxruntime as ort
        info['onnxruntime'] = ort.__version__
        info['providers'] = list(ort.get_available_providers())
        info['ort_device'] = ort.get_device()
    except Exception as e:  # noqa: BLE001
        info['onnxruntime'] = None
        info['providers'] = []
        info['onnxruntime_error'] = str(e)[:300]
    pk = [p for p in ('onnxruntime-directml', 'onnxruntime', 'onnxruntime-gpu') if dist_version(p)]
    info['ort_packages'] = {p: dist_version(p) for p in pk}
    info['rapidocr'] = dist_version('rapidocr')
    info['dml'] = 'DmlExecutionProvider' in info.get('providers', [])
    info['cuda'] = 'CUDAExecutionProvider' in info.get('providers', [])
    if info['cuda']:
        try:
            from onnxruntime.capi import build_and_package_info as bi
            info['ort_cuda_version'] = getattr(bi, 'cuda_version', None) or None
        except Exception:  # noqa: BLE001
            info['ort_cuda_version'] = None
        nv = {}
        for p in ('nvidia-cudnn-cu13', 'nvidia-cudnn-cu12', 'nvidia-cuda-runtime', 'nvidia-cuda-runtime-cu12', 'nvidia-cublas', 'nvidia-cublas-cu12'):
            v = dist_version(p)
            if v:
                nv[p] = v
        info['nvidia_packages'] = nv
    return info


# CUDA판(onnxruntime-gpu)은 pip로 받은 nvidia-* 패키지의 DLL을 먼저 올려 둬야 CUDA 세션이 만들어진다 (onnxruntime 1.21+)
_CUDA_PRELOADED = [False]


def preload_cuda():
    if _CUDA_PRELOADED[0]:
        return
    _CUDA_PRELOADED[0] = True
    try:
        import contextlib
        import io
        import onnxruntime as ort
        fn = getattr(ort, 'preload_dlls', None)
        if fn is None:
            return
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):   # 표준출력 줄 규칙을 지키려고 경고는 log 줄로 바꿔 낸다
            fn(directory='')
        for ln in buf.getvalue().splitlines():
            if ln.strip():
                log('preload_dlls: ' + re.sub(r'\x1b\[[0-9;]*m', '', ln.strip())[:300])
    except Exception as e:  # noqa: BLE001
        log(f'CUDA DLL 미리 올리기 실패(계속): {type(e).__name__}: {str(e)[:200]}')


# ─────────────────────────── 모델 ───────────────────────────
# models.json(확장 서버가 받은 뒤 적는다): {"det": {"file": ...}, "cls": {...}, "rec": {"file": ..., "keys": ...|null}}
KNOWN = {
    'det': ['PP-OCRv6_small_det.onnx', 'PP-OCRv6_det_small.onnx'],
    'cls': ['ch_ppocr_mobile_v2.0_cls_mobile.onnx', 'ch_ppocr_mobile_v2.0_cls_infer.onnx'],
    'rec': ['korean_PP-OCRv5_mobile_rec.onnx', 'korean_PP-OCRv5_rec_mobile.onnx'],
}


def load_models(models_dir):
    if not models_dir or not os.path.isdir(models_dir):
        raise Fail(3, 'models_missing', f'모델 폴더가 없어요: {models_dir}')
    man = {}
    mj = os.path.join(models_dir, 'models.json')
    if os.path.isfile(mj):
        try:
            with open(mj, encoding='utf-8') as f:
                man = json.load(f)
        except Exception as e:  # noqa: BLE001
            log(f'models.json 을 읽지 못했어요: {e}')
            man = {}
    res = {}
    for role in ('det', 'cls', 'rec'):
        ent = man.get(role) or {}
        cands = ([ent['file']] if ent.get('file') else []) + KNOWN[role]
        path = next((os.path.join(models_dir, c) for c in cands if os.path.isfile(os.path.join(models_dir, c))), None)
        if not path:
            raise Fail(3, 'models_missing', f'{role} 모델 파일이 없어요 ({", ".join(cands)}). setup_ocr 를 다시 실행해 주세요.')
        res[role] = {'path': path, 'file': os.path.basename(path), 'source': ent.get('source'), 'sha256': ent.get('sha256')}
    keys = (man.get('rec') or {}).get('keys')
    if keys:
        kp = os.path.join(models_dir, keys)
        if not os.path.isfile(kp):
            raise Fail(3, 'models_missing', f'인식 글자 목록 파일이 없어요: {keys}. setup_ocr 를 다시 실행해 주세요.')
        res['rec']['keys'] = kp
    return res


def dml_options(spec):
    s = str(spec or 'high_performance').strip().lower()
    if s.isdigit():
        return {'device_id': int(s)}
    if s in ('default', 'none', ''):
        return {}
    if s in ('high_performance', 'minimum_power'):
        return {'performance_preference': s, 'device_filter': 'gpu'}
    raise Fail(2, 'bad_args', f'dml-device 값이 이상해요: {spec}')


def _session_providers(R):
    out_ = {}
    for name in ('text_det', 'text_rec', 'text_cls'):
        try:
            out_[name[5:]] = list(getattr(R, name).session.session.get_providers())
        except Exception:  # noqa: BLE001
            pass
    return out_


def _patch_rapidocr_dml():
    """rapidocr 3.9.2 의 ProviderConfig.dml_ep_cfg 는 설정값(OmegaConf DictConfig)을 그대로 돌려줘서
    onnxruntime 이 "'providers' values must be either strings or (string, dict) tuples" 로 거부하고
    조용히 CPU 로 바꿔 버린다(시험 환경에서 확인). 평범한 dict 로 바꿔 넘기게 고친다. 값이 없으면 빈 옵션."""
    try:
        from rapidocr.inference_engine.onnxruntime import provider_config as pc
    except Exception:  # noqa: BLE001
        return
    if getattr(pc.ProviderConfig, '_siro_patched', False):
        return

    def dml_ep_cfg(self):
        v = self.cfg.get('dml_ep_cfg', None)
        if v is None:
            return {}
        if not isinstance(v, dict):
            try:
                from omegaconf import OmegaConf
                v = OmegaConf.to_container(v, resolve=True)
            except Exception:  # noqa: BLE001
                v = dict(v)
        return {str(k): str(x) for k, x in dict(v).items()}
    pc.ProviderConfig.dml_ep_cfg = dml_ep_cfg
    pc.ProviderConfig._siro_patched = True


# CUDA 세션 설정: rapidocr 기본은 cudnn_conv_algo_search=EXHAUSTIVE 라서 입력 크기가 바뀔 때마다(인식 줄 폭이 매번 다름)
# 합성곱 방법을 새로 다 재 보느라 느려진다 → HEURISTIC. 메모리는 요청한 만큼만 늘린다(6GB에 whisper·NVENC와 같이 쓰니까)
CUDA_OPTS = {'device_id': 0, 'arena_extend_strategy': 'kSameAsRequested', 'cudnn_conv_algo_search': 'HEURISTIC',
             'do_copy_in_default_stream': True}
EP_NAME = {'dml': 'DmlExecutionProvider', 'cuda': 'CUDAExecutionProvider', 'cpu': 'CPUExecutionProvider'}


def _make_engine(models, provider, dml_opts, use_cls, det_limit=None):
    from rapidocr import RapidOCR, LangRec, OCRVersion, EngineType, ModelType
    if provider == 'dml':
        _patch_rapidocr_dml()
    if provider == 'cuda':
        preload_cuda()
    params = {
        'Global.log_level': 'error',
        'Global.use_cls': bool(use_cls),
        'Global.model_root_dir': os.path.dirname(models['det']['path']),
        'Det.model_path': models['det']['path'],
        'Cls.model_path': models['cls']['path'],
        'Rec.model_path': models['rec']['path'],
        'Rec.lang_type': LangRec.KOREAN,
        'Rec.ocr_version': OCRVersion.PPOCRV5,
        'Rec.model_type': ModelType.MOBILE,
        'Rec.engine_type': EngineType.ONNXRUNTIME,
        'EngineConfig.onnxruntime.use_dml': provider == 'dml',
        'EngineConfig.onnxruntime.use_cuda': provider == 'cuda',
    }
    if models['rec'].get('keys'):
        params['Rec.rec_keys_path'] = models['rec']['keys']
    if provider == 'dml':
        params['EngineConfig.onnxruntime.dml_ep_cfg'] = dict(dml_opts)
    if provider == 'cuda':
        for k, v in CUDA_OPTS.items():
            params[f'EngineConfig.onnxruntime.cuda_ep_cfg.{k}'] = v
    if det_limit:
        params['Det.limit_type'] = det_limit[0]
        params['Det.limit_side_len'] = int(det_limit[1])
    return RapidOCR(params=params)


def _probe_image():
    import numpy as np
    p = os.path.join(HERE, 'ocr_test.png')
    img = imread_any(p) if os.path.isfile(p) else None
    if img is None:
        img = np.full((120, 400, 3), 40, np.uint8)
    return img


class Engine:
    """RapidOCR 엔진. device=auto/cuda/dml/cpu.
    요청한 장치가 안 되면(세션 생성·첫 추론 실패, CPU로 밀림) strict=False면 다음 후보(DML 기본 장치 → CPU)로 다시 만들고,
    strict=True면 CPU로 내려가지 않고 Fail(4)로 끝낸다(배치의 주력·도우미 줄이 몰래 CPU 줄이 되지 않게).
    fixed=(provider, options)는 겹쳐 돌릴 엔진을 하나 더 만들 때 첫 엔진과 같은 장치로 만들기 위한 것."""

    def __init__(self, models_dir, device='auto', dml_device='high_performance', use_cls=False, det_limit=None,
                 strict=False, fixed=None, models=None, info=None):
        self.models = models or load_models(models_dir)
        self.info = info or env_info()
        self.attempts = []
        self.use_cls = use_cls
        self.det_limit = det_limit
        self.models_dir = models_dir
        has_dml = bool(self.info.get('dml')) and IS_WIN
        has_cuda = bool(self.info.get('cuda'))
        plan = []
        if fixed:
            plan.append(fixed)
        else:
            want = device
            if device == 'auto':
                want = 'cuda' if has_cuda else ('dml' if has_dml else 'cpu')
            if want == 'cuda':
                if has_cuda:
                    plan.append(('cuda', dict(CUDA_OPTS)))
                else:
                    self.attempts.append({'provider': 'cuda', 'ok': False,
                                          'error': 'CUDAExecutionProvider 없음 (CUDA판 환경이 아니에요)'})
            elif want == 'dml':
                if has_dml:
                    plan.append(('dml', dml_options(dml_device)))
                    if not strict and dml_options(dml_device) != {}:
                        plan.append(('dml', {}))   # 고른 장치가 안 되면 기본 장치로 한 번 더 (v1.4와 같음)
                else:
                    self.attempts.append({'provider': 'dml', 'ok': False,
                                          'error': 'DmlExecutionProvider 없음' if not self.info.get('dml') else 'Windows가 아님'})
            # CPU: cpu를 골랐거나, strict가 아니면 마지막 대안으로 (auto인데 GPU가 없으면 strict여도 CPU)
            if want == 'cpu' or not strict:
                plan.append(('cpu', {}))
        self.R = None
        probe = _probe_image()
        for prov, opts in plan:
            t0 = time.time()
            try:
                R = _make_engine(self.models, prov, opts, use_cls, det_limit)
                sp = _session_providers(R)
                first = [v[0] for v in sp.values() if v]
                if prov != 'cpu' and any(x != EP_NAME[prov] for x in first):
                    raise RuntimeError(f'{EP_NAME[prov]}를 요청했지만 {first} 로 밀렸어요')
                R(probe)  # 첫 추론까지 해 봐야 DML·CUDA 문제를 잡는다
                self.R, self.provider, self.dml_opts, self.session_providers = R, prov, opts, sp
                self.attempts.append({'provider': prov, 'options': opts, 'ok': True, 'seconds': round(time.time() - t0, 2)})
                break
            except Fail:
                raise
            except Exception as e:  # noqa: BLE001
                self.attempts.append({'provider': prov, 'options': opts, 'ok': False, 'error': f'{type(e).__name__}: {e}'[:400]})
                log(f'{prov} 준비 실패: {type(e).__name__}: {str(e)[:200]}')
        if self.R is None:
            why = '; '.join(a.get('error', '') for a in self.attempts if not a['ok'])[:600]
            if strict:
                raise Fail(4, 'engine_failed', f'요청한 장치({device}{"/" + str(dml_device) if device == "dml" else ""})로 RapidOCR 엔진을 만들지 못했어요 (strict라 CPU로 안 내려감): {why}')
            raise Fail(4, 'engine_failed', 'RapidOCR 엔진을 만들지 못했어요: ' + why)

    def clone(self):
        """같은 장치로 엔진 하나 더 (겹쳐 돌리기용). 세션은 따로라서 DML도 동시에 돌려도 된다(ORT: 세션마다 Run은 한 스레드씩)"""
        return Engine(self.models_dir, self.provider, use_cls=self.use_cls, det_limit=self.det_limit, strict=True,
                      fixed=(self.provider, dict(self.dml_opts or {})), models=self.models, info=self.info)

    def meta(self):
        return {
            'name': 'RapidOCR', 'rapidocr': self.info.get('rapidocr'), 'onnxruntime': self.info.get('onnxruntime'),
            'ort_packages': self.info.get('ort_packages'), 'python': self.info.get('python'), 'opencv': self.info.get('opencv'),
            'numpy': self.info.get('numpy'), 'providers_available': self.info.get('providers'),
            'device': self.provider, 'provider_used': EP_NAME.get(self.provider, 'CPUExecutionProvider'),
            'dml_options': self.dml_opts if self.provider == 'dml' else None,
            'cuda_options': self.dml_opts if self.provider == 'cuda' else None,
            'ort_cuda_version': self.info.get('ort_cuda_version'), 'session_providers': self.session_providers,
            'device_attempts': self.attempts, 'use_cls': self.use_cls,
            'det_limit': list(self.det_limit) if self.det_limit else None,
            'models': {k: {'file': v['file'], 'source': v.get('source'), 'sha256': v.get('sha256'),
                           **({'keys': os.path.basename(v['keys'])} if v.get('keys') else {})} for k, v in self.models.items()},
        }

    def __call__(self, img):
        r = self.R(img)
        boxes = getattr(r, 'boxes', None)
        txts = getattr(r, 'txts', None)
        scores = getattr(r, 'scores', None)
        lines = []
        if boxes is None or txts is None:
            return lines
        for b, t, s in zip(boxes, txts, scores):
            pts = [[int(round(float(p[0]))), int(round(float(p[1])))] for p in b]
            lines.append({'text': str(t), 'score': round(float(s), 3), 'box': pts})
        return lines


def bbox(pts):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)


# ─────────────────────────── 입력 ───────────────────────────
def imread_any(path):
    """한글 경로에서도 되게: 바이트로 읽어서 디코딩 (cv2.imread 는 Windows 한글 경로를 못 읽는다)"""
    import cv2
    import numpy as np
    with open(path, 'rb') as f:
        data = f.read()
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    return img


def probe_video(ffmpeg, path):
    """ffmpeg -i 출력에서 가로·세로·fps·길이 읽기 (인자로 안 받았을 때만)"""
    r = subprocess.run([ffmpeg, '-hide_banner', '-nostdin', '-i', path], capture_output=True,
                       creationflags=0x08000000 if IS_WIN else 0)
    txt = r.stderr.decode('utf-8', 'replace')
    m = re.search(r'Video: .*?, (\d{2,5})x(\d{2,5})', txt)
    f = re.search(r'([\d.]+) fps', txt)
    d = re.search(r'Duration:\s*(\d+):(\d\d):(\d\d(?:\.\d+)?)', txt)
    if not m:
        raise Fail(5, 'read_failed', '영상 정보를 읽지 못했어요: ' + (txt.strip().splitlines() or ['?'])[-1][:200])
    dur = (int(d.group(1)) * 3600 + int(d.group(2)) * 60 + float(d.group(3))) if d else None
    return int(m.group(1)), int(m.group(2)), (float(f.group(1)) if f else None), dur


class FrameReader:
    """ffmpeg 으로 영상을 bgr24 원시 프레임으로 풀어 읽는다 (클립의 프레임을 하나도 빼거나 더하지 않게 passthrough)."""

    def __init__(self, ffmpeg, path, w, h):
        self.ffmpeg, self.path, self.w, self.h = ffmpeg, path, w, h
        self.p = None
        self.err = []
        self.count = 0

    def _start(self, fps_flag):
        args = [self.ffmpeg, '-hide_banner', '-nostdin', '-loglevel', 'error', '-i', self.path, '-map', '0:v:0',
                '-an', '-sn', '-dn'] + fps_flag + ['-f', 'rawvideo', '-pix_fmt', 'bgr24', '-']
        self.err = []
        self.p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                  bufsize=0, creationflags=0x08000000 if IS_WIN else 0)

        def drain(s, sink):
            for line in iter(s.readline, b''):
                if len(sink) < 50:
                    sink.append(line.decode('utf-8', 'replace').rstrip())
        threading.Thread(target=drain, args=(self.p.stderr, self.err), daemon=True).start()
        _CHILDREN.append(self.p)

    def _read_exact(self, n):
        buf = bytearray()
        while len(buf) < n:
            chunk = self.p.stdout.read(n - len(buf))
            if not chunk:
                break
            buf += chunk
        return bytes(buf)

    def frames(self):
        import numpy as np
        size = self.w * self.h * 3
        for fps_flag in (['-fps_mode', 'passthrough'], ['-vsync', 'passthrough']):
            try:
                self._start(fps_flag)
            except FileNotFoundError:
                raise Fail(5, 'ffmpeg_missing', f'ffmpeg 를 찾지 못했어요: {self.ffmpeg}')
            first = self._read_exact(size)
            if len(first) < size:
                self.p.wait()
                msg = ' | '.join(self.err[-3:])
                if self.count == 0 and re.search(r'fps_mode|Unrecognized option', msg) and fps_flag[0] == '-fps_mode':
                    log('이 ffmpeg 는 -fps_mode 를 몰라서 -vsync 로 다시 해요')
                    continue
                raise Fail(5, 'read_failed', f'영상에서 프레임을 읽지 못했어요 (ffmpeg 종료코드 {self.p.returncode}): {msg[:300]}')
            self.count = 1
            yield np.frombuffer(first, np.uint8).reshape(self.h, self.w, 3)
            while True:
                b = self._read_exact(size)
                if len(b) < size:
                    break
                self.count += 1
                yield np.frombuffer(b, np.uint8).reshape(self.h, self.w, 3)
            self.p.wait()
            if self.p.returncode not in (0, None) and self.err:
                log('ffmpeg 경고: ' + ' | '.join(self.err[-3:])[:300])
            return

    def close(self):
        if self.p and self.p.poll() is None:
            try:
                self.p.kill()
            except Exception:  # noqa: BLE001
                pass


class CvReader:
    """ffmpeg 을 안 줬을 때(시험용): OpenCV VideoCapture"""

    def __init__(self, path):
        import cv2
        self.cap = cv2.VideoCapture(path)
        if not self.cap.isOpened():
            raise Fail(5, 'read_failed', f'영상을 열지 못했어요: {path}')
        self.count = 0

    def frames(self):
        while True:
            ok, fr = self.cap.read()
            if not ok:
                break
            self.count += 1
            yield fr

    def close(self):
        self.cap.release()


_CHILDREN = []


def _on_term(signum, frame):  # noqa: ARG001
    for p in _CHILDREN:
        try:
            p.kill()
        except Exception:  # noqa: BLE001
            pass
    os._exit(130)


# ─────────────────────────── 공통 도우미 ───────────────────────────
NORM_RE = re.compile(r'[\s·•.,~!?\'"“”‘’:;()\[\]{}<>|/\\_\-=+*^%$#@&]')


def norm(s):
    return NORM_RE.sub('', s or '').lower()


def parse_roi(spec, w, h):
    """"x:y:w:h" 또는 "bottom=0.4" / "top=0.3" / "left=0.5" / "right=0.5" → (x, y, w, h). 화면 안으로 자른다"""
    if not spec:
        return None
    s = str(spec).strip()
    m = re.fullmatch(r'(\d{1,5}):(\d{1,5}):(\d{1,5}):(\d{1,5})', s)
    if m:
        rw, rh, rx, ry = (int(v) for v in m.groups())
        # make_clip·extract_frames 의 crop 과 같은 순서("가로:세로:x:y")
        rx, ry = min(rx, w - 1), min(ry, h - 1)
        rw, rh = max(1, min(rw, w - rx)), max(1, min(rh, h - ry))
        return (rx, ry, rw, rh)
    m = re.fullmatch(r'(bottom|top|left|right)=(0?\.\d+|1(?:\.0+)?)', s)
    if m:
        side, frac = m.group(1), float(m.group(2))
        if side == 'bottom':
            hh = max(1, int(round(h * frac)))
            return (0, h - hh, w, hh)
        if side == 'top':
            return (0, 0, w, max(1, int(round(h * frac))))
        if side == 'left':
            return (0, 0, max(1, int(round(w * frac))), h)
        ww = max(1, int(round(w * frac)))
        return (w - ww, 0, ww, h)
    raise Fail(2, 'bad_args', f'roi 형식이 잘못됐어요: {spec} (예: "600:300:0:400" 또는 "bottom=0.4")')


def fmt_tc(sec):
    ms = int(round(sec * 1000))
    return f'{ms // 3600000}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}.{ms % 1000:03d}'


def write_json(path, obj, tries=8):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(obj, f, ensure_ascii=False, separators=(',', ':'))
    for i in range(tries):   # Windows 백신·색인이 파일을 잠깐 잡고 있을 수 있다
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(0.5 * (i + 1))


def mark_new(lines, prev_lines):
    prev = [norm(x['text']) for x in (prev_lines or [])]
    n_new = 0
    for ln in lines:
        k = norm(ln['text'])
        best = 0.0
        for p in prev:
            if p == k:
                best = 1.0
                break
            if abs(len(p) - len(k)) <= max(len(p), len(k)) * 0.5:
                best = max(best, difflib.SequenceMatcher(None, p, k).ratio())
        ln['new'] = best < 0.8
        n_new += ln['new']
    return n_new


# ─────────────────────────── 자막박스(caption) 규칙 ───────────────────────────
# 방송 자막 상자로 맞춘 규칙. 임계값은 모두 인자로 바꿀 수 있다.
def cap_boxinfo(img, P):
    import cv2
    import numpy as np
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    dark = ((hsv[:, :, 2] < P.cap_dark_v) & (hsv[:, :, 1] < P.cap_dark_s)).astype(np.uint8)
    rows = np.where(dark.mean(1) > P.cap_frac)[0]
    if len(rows) < P.cap_min_rows:
        return None
    y0, y1 = int(rows.min()), int(rows.max())
    cols = np.where(dark[y0:y1 + 1].mean(0) > P.cap_frac)[0]
    if len(cols) < P.cap_min_cols:
        return None
    x0, x1 = int(cols.min()), int(cols.max())
    sub = hsv[y0:y1 + 1, x0:x1 + 1]
    text = int(((sub[:, :, 2] > P.cap_text_v) & (sub[:, :, 1] < P.cap_text_s)).sum())
    return (x0, y0, x1, y1), text


def cap_is_end(v, nxt, P):
    """v=(box, text) 인 프레임이 쪽 끝인가 (다음 프레임 nxt 기준). 글자량 조건(min_text)은 따로 본다"""
    if nxt is None:
        return True
    if nxt[1] < v[1] * (1.0 - P.cap_drop):
        return True
    return abs((nxt[0][3] - nxt[0][1]) - (v[0][3] - v[0][1])) > P.cap_height_change


def cap_input(img, box, P):
    import cv2
    import numpy as np
    x0, y0, x1, y1 = box
    h, w = img.shape[:2]
    pad = int(P.cap_pad)
    X0, Y0, X1, Y1 = max(0, x0 - pad), max(0, y0 - pad), min(w, x1 + 1 + pad), min(h, y1 + 1 + pad)
    if P.cap_input == 'frame':
        return img, (0, 0)
    crop = img[Y0:Y1, X0:X1]
    if P.cap_input == 'box' and P.cap_desat > 0:
        # 반투명 박스 뒤로 비치는 색 있는 배경 글자를 박스 색으로 덮는다. 흰 글씨는 채도가 낮아 남는다
        crop = crop.copy()
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        col = hsv[:, :, 1] > P.cap_desat
        dark = (hsv[:, :, 2] < P.cap_dark_v) & (hsv[:, :, 1] < P.cap_dark_s)
        fill = np.median(crop[dark], axis=0) if dark.any() else np.array([60, 60, 60])
        crop[col] = fill.astype(np.uint8)
    if P.cap_input == 'mask':
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        m = ((hsv[:, :, 2] > P.cap_text_v) & (hsv[:, :, 1] < P.cap_text_s)).astype(np.uint8) * 255
        crop = cv2.cvtColor(255 - m, cv2.COLOR_GRAY2BGR)
    return crop, (X0, Y0)


def shift_lines(lines, off):
    if off == (0, 0):
        return lines
    for ln in lines:
        ln['box'] = [[p[0] + off[0], p[1] + off[1]] for p in ln['box']]
    return lines


def strip_label(lines, label):
    """자막박스 이름표 줄은 text에서 뺀다. 비어 있으면 그대로 둔다 (lines에는 label:true로 남김)"""
    if not label:
        return lines
    lab = label.lower()
    for ln in lines:
        k = norm(ln['text'])
        if k == lab or (0 < len(k) <= len(lab) + 1 and difflib.SequenceMatcher(None, k, lab).ratio() >= 0.5):
            ln['label'] = True   # 글자 한둘이 잘못 읽힌 이름표도
        elif k.startswith(lab) and len(k) > len(lab):
            ln['text'] = re.sub(r'^\s*' + re.escape(label) + r'\s*', '', ln['text'], flags=re.I)
    return lines


def mark_background(lines, img, box, P):
    """반투명 박스 뒤로 비치는 배경 글자 줄 걸러내기:
    줄 영역 안 흰 글씨(V>text_v, S<text_s) 비율이 cap_min_white 보다 작으면 bg:true (text 에서 뺌).
    frame 입력이면 박스 밖 줄도 outside:true 로 뺀다."""
    import cv2
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    m = (hsv[:, :, 2] > P.cap_text_v) & (hsv[:, :, 1] < P.cap_text_s)
    x0, y0, x1, y1 = box
    for ln in lines:
        x, y, w, h = bbox(ln['box'])
        if P.cap_input == 'frame':
            cy = y + h / 2
            if cy < y0 - 4 or cy > y1 + 4:
                ln['outside'] = True
                continue
        x, y = max(0, x), max(0, y)
        frac = float(m[y:y + h, x:x + w].mean()) if w > 0 and h > 0 else 0.0
        ln['white'] = round(frac, 3)
        if frac < P.cap_min_white and not ln.get('label'):
            ln['bg'] = True
    return lines


def text_of(lines):
    return '\n'.join(ln['text'] for ln in lines
                     if not (ln.get('label') or ln.get('bg') or ln.get('outside')) and ln['text'].strip())


# ─────────────────────────── clip ───────────────────────────
class OcrPool:
    """겹쳐 돌리기: 엔진마다 스레드 하나. submit 은 순번을 돌려주고, take(순번)은 그 순번 결과를 기다려 돌려준다.
    결과는 본 스레드가 순번대로 꺼내서 마무리(새 줄 표시·쪽 합치기)하니까, 결과 JSON은 엔진 1개일 때와 같다.
    onnxruntime 은 추론 중에 GIL 을 놓아서, 한 엔진이 CPU 쪽 전·후처리를 하는 동안 다른 엔진이 GPU 를 쓸 수 있다."""

    def __init__(self, engines):
        self.engines = engines
        self.q = queue.Queue()
        self.res = {}
        self.cv = threading.Condition()
        self.seq = 0
        self.busy_t = 0.0      # 엔진들이 OCR 하던 시간의 합(겹치면 벽시계보다 큼)
        self.first_t = None    # 첫 OCR 시작 시각
        self.last_t = None     # 마지막 OCR 끝 시각
        self.per_engine = [0] * len(engines)
        self.threads = []
        for i, eng in enumerate(engines):
            t = threading.Thread(target=self._work, args=(i, eng), daemon=True)
            t.start()
            self.threads.append(t)

    def _work(self, i, eng):
        while True:
            item = self.q.get()
            if item is None:
                return
            sq, img = item
            t0 = time.time()
            with self.cv:
                if self.first_t is None:
                    self.first_t = t0
            try:
                r = ('ok', eng(img))
            except BaseException as e:  # noqa: BLE001
                r = ('err', e)
            t1 = time.time()
            with self.cv:
                self.busy_t += t1 - t0
                self.last_t = t1
                self.per_engine[i] += 1
                self.res[sq] = r
                self.cv.notify_all()

    def submit(self, img):
        sq = self.seq
        self.seq += 1
        self.q.put((sq, img))
        return sq

    def ready(self, sq):
        with self.cv:
            return sq in self.res

    def take(self, sq):
        with self.cv:
            while sq not in self.res:
                self.cv.wait(0.5)
            kind, val = self.res.pop(sq)
        if kind == 'err':
            raise val
        return val

    def close(self):
        for _ in self.threads:
            self.q.put(None)

    def wall(self):
        return (self.last_t - self.first_t) if (self.first_t is not None and self.last_t is not None) else 0.0


def make_engines(a, det_limit):
    """첫 엔진은 요청한 장치로(strict면 CPU로 안 내려감), 나머지는 같은 장치로. 더 못 만들면 만든 만큼만"""
    t0 = time.time()
    eng = Engine(a.models_dir, a.device, a.dml_device, use_cls=a.use_cls, det_limit=det_limit, strict=a.strict)
    n = int(a.workers or 0)
    if n <= 0:   # 0 = 자동: GPU면 2개, CPU면 1개 (CPU는 onnxruntime 이 이미 코어를 다 씀)
        n = 1 if eng.provider == 'cpu' else 2
    n = max(1, min(n, 4))
    engines = [eng]
    for k in range(1, n):
        try:
            engines.append(eng.clone())
        except Exception as e:  # noqa: BLE001
            log(f'엔진 {k + 1}번째는 못 만들어서 {len(engines)}개로 해요: {type(e).__name__}: {str(e)[:200]}')
            break
    return engines, round(time.time() - t0, 2)


def engine_text(eng):
    if eng.provider == 'cuda':
        return 'CUDA GPU'
    if eng.provider == 'dml':
        pref = (eng.dml_opts or {}).get('performance_preference')
        did = (eng.dml_opts or {}).get('device_id')
        return 'DirectML GPU' + (' 저전력(내장 GPU)' if pref == 'minimum_power' else ' 고성능' if pref == 'high_performance'
                                 else f' 장치 {did}' if did is not None else ' 기본 장치')
    return 'CPU'


def run_clip(a):
    import cv2
    import numpy as np
    t_all = time.time()
    if a.ffmpeg:
        if not (a.width and a.height):
            a.width, a.height, fps_p, _ = probe_video(a.ffmpeg, a.input)
            a.fps = a.fps or fps_p
        reader = FrameReader(a.ffmpeg, a.input, a.width, a.height)
    else:
        reader = CvReader(a.input)
        a.width = a.width or int(reader.cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        a.height = a.height or int(reader.cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        a.fps = a.fps or float(reader.cap.get(cv2.CAP_PROP_FPS) or 0) or None
        a.frames = a.frames or int(reader.cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    if not a.fps or a.fps <= 0:
        raise Fail(2, 'bad_args', 'fps 를 알 수 없어요')
    N = int(a.frames or 0)
    if a.max_frames:
        N = min(N, a.max_frames) if N else a.max_frames
    start = float(a.start or 0.0)
    W, H = a.width, a.height
    roi = parse_roi(a.roi, W, H)
    det_limit = None
    if a.mode == 'caption' and a.cap_input != 'frame':
        det_limit = ('max', a.cap_det_side)
    engines, t_init = make_engines(a, det_limit)
    eng = engines[0]
    prefetch = max(1, int(a.prefetch or 1))
    log(f'엔진: {eng.provider} ({engine_text(eng)}) ×{len(engines)} · 미리 읽기 {prefetch} · rapidocr {eng.info.get("rapidocr")} · onnxruntime {eng.info.get("onnxruntime")} · 준비 {t_init}초')

    params = {'mode': a.mode, 'roi': a.roi, 'roi_px': list(roi) if roi else None, 'max_frames': a.max_frames}
    if a.mode == 'changes':
        params.update({'threshold': a.threshold, 'min_interval': a.min_interval, 'diff_width': a.diff_width,
                       'ocr_region': 'roi' if (a.ocr_roi and roi) else 'full'})
    elif a.mode == 'all':
        params.update({'step': a.step})
    else:
        params.update({k: getattr(a, k) for k in ('cap_dark_v', 'cap_dark_s', 'cap_frac', 'cap_min_rows', 'cap_min_cols',
                                                  'cap_text_v', 'cap_text_s', 'cap_drop', 'cap_height_change',
                                                  'cap_min_text', 'cap_input', 'cap_pad', 'cap_det_side', 'cap_label',
                                                  'cap_min_white', 'cap_desat')})
    emeta = eng.meta()
    emeta.update({'workers': len(engines), 'prefetch': prefetch, 'strict': bool(a.strict), 'init_seconds': t_init})
    doc = {
        'tool': a.tool or f'siro_ocr.py {SCRIPT_VERSION}', 'script': f'siro_ocr.py {SCRIPT_VERSION}',
        'created': time.strftime('%Y-%m-%dT%H:%M:%S%z'), 'complete': False,
        'mode': a.mode, 'input': a.input_rel or os.path.basename(a.input),
        'clip': {'width': W, 'height': H, 'fps': a.fps, 'start': start, 'frames_expected': N or None,
                 'clip_json': a.clip_json_rel, 'source': a.source, 'crop': a.crop, 'scale_width': a.scale_width},
        'time_formula': f't = start + n/fps = {start:g} + n/{a.fps:g} (n = 클립 프레임 번호, 0부터. 원본 영상 기준 초)',
        'coords': '좌표는 클립 프레임 픽셀 기준. 원본 좌표 = crop x·y + 좌표 × (crop 가로 / 클립 가로)',
        'engine': emeta, 'params': params, 'stats': {}, 'results': [],
    }
    results = doc['results']
    pool = OcrPool(engines)
    pending = collections.deque()   # (순번, 마무리 함수) — 넣은 순서 = 결과 순서
    n_ocr = [0]
    last_ckpt = [time.time()]

    def T(n):
        return round(start + n / a.fps, 3)

    def stats(nread):
        el = time.time() - t_all
        wall = pool.wall()
        s = {'frames_read': nread, 'frames_ocr': n_ocr[0], 'seconds': round(el, 1), 'ocr_seconds': round(pool.busy_t, 1),
             'sec_per_ocr': round(pool.busy_t / n_ocr[0], 3) if n_ocr[0] else None,
             'read_fps': round(nread / max(el - t_init, 1e-6), 1) if nread else None,   # 겹쳐 돌려서 OCR 시간을 뺄 수 없다: 전체 기준
             # 겹쳐 돌린 벽시계 기준: 첫 OCR 시작 ~ 마지막 OCR 끝, 1분에 몇 번 OCR 했나 (엔진 준비 시간은 뺌)
             'ocr_wall_seconds': round(wall, 1), 'ocr_per_min': round(n_ocr[0] / wall * 60, 1) if wall > 0 and n_ocr[0] else None,
             'init_seconds': t_init, 'workers': len(engines), 'prefetch': prefetch, 'per_engine': list(pool.per_engine)}
        if a.mode == 'caption':
            s['pages'] = len(results)
        return s

    def ckpt(force=False):
        if a.out and (force or time.time() - last_ckpt[0] > CKPT_SEC):
            last_ckpt[0] = time.time()
            doc['stats'] = stats(reader.count)
            try:
                write_json(a.out, doc, tries=3)
            except OSError as e:
                log(f'중간 저장 실패(계속 진행): {e}')

    def submit(img, finish):
        pending.append((pool.submit(img), finish))
        drain(force_to=prefetch)

    def drain(force_to=None, final=False):
        """끝난 것부터 순서대로 마무리. 밀린 게 force_to 개를 넘으면 가장 오래된 것을 기다린다(미리 읽기 상한)"""
        while pending:
            sq, finish = pending[0]
            must = final or (force_to is not None and len(pending) > force_to)
            if not must and not pool.ready(sq):
                break
            lines = pool.take(sq)
            pending.popleft()
            n_ocr[0] += 1
            _ocr_count[0] = n_ocr[0]
            finish(lines)
            ckpt()

    _ocr_count[0] = 0
    progress(0, N or 0, True)
    diffs = []
    try:
        if a.mode in ('changes', 'all'):
            ref = None
            last_t = -1e9
            prev_lines = [None]
            dw = int(a.diff_width)
            for n, fr in enumerate(reader.frames()):
                if a.max_frames and n >= a.max_frames:
                    break
                t = T(n)
                do = False
                d = None
                if a.mode == 'all':
                    do = (n % a.step == 0)
                else:
                    reg = fr if not roi else fr[roi[1]:roi[1] + roi[3], roi[0]:roi[0] + roi[2]]
                    g = cv2.cvtColor(reg, cv2.COLOR_BGR2GRAY)
                    sh = max(1, int(round(g.shape[0] * dw / g.shape[1])))
                    sm = cv2.resize(g, (dw, sh), interpolation=cv2.INTER_AREA).astype(np.int16)
                    if ref is None:
                        do = True
                    else:
                        d = float(np.abs(sm - ref).mean())
                        diffs.append(d)
                        do = d > a.threshold and (t - last_t) >= a.min_interval - 1e-9
                    if do:
                        ref = sm
                        last_t = t
                if do:
                    img = fr
                    off = (0, 0)
                    if a.mode == 'changes' and a.ocr_roi and roi:
                        img = fr[roi[1]:roi[1] + roi[3], roi[0]:roi[0] + roi[2]]
                        off = (roi[0], roi[1])

                    def finish(lines, n=n, t=t, d=d, off=off):
                        lines = shift_lines(lines, off)
                        rec = {'n': n, 't': t, 'tc': fmt_tc(t)}
                        if d is not None:
                            rec['diff'] = round(d, 2)
                        rec['new_lines'] = mark_new(lines, prev_lines[0])
                        prev_lines[0] = lines
                        rec['text'] = text_of(lines)
                        rec['lines'] = lines
                        results.append(rec)
                    submit(img, finish)
                else:
                    drain()
                progress(n + 1, max(N, n + 1))
            drain(final=True)
        else:  # caption
            prev = None      # (n, frame, info)
            run_start = None  # 이번 쪽의 첫 프레임 번호
            for n, fr in enumerate(reader.frames()):
                if a.max_frames and n >= a.max_frames:
                    break
                info = cap_boxinfo(fr, a)
                if prev is not None:
                    _cap_step(prev, info, run_start, a, results, submit, T)
                    pn, _, pinfo = prev
                    if pinfo is not None and cap_is_end(pinfo, info, a):
                        run_start = None
                    if pinfo is None:
                        run_start = None
                if info is not None and run_start is None:
                    run_start = n
                prev = (n, fr, info)
                drain()
                progress(n + 1, max(N, n + 1))
            if prev is not None:
                _cap_step(prev, None, run_start, a, results, submit, T)
            drain(final=True)
            # 다음 쪽이 이 쪽 글자로 시작하면(글자가 줄바꿈되며 박스 높이가 바뀐 경우) 표시
            for i in range(len(results) - 1):
                cur, nx = norm(results[i]['text']), norm(results[i + 1]['text'])
                gap = results[i + 1]['t_start'] - results[i]['t_end']
                if cur and len(nx) >= len(cur) and gap <= 3.0 / a.fps + 1e-6:
                    r = difflib.SequenceMatcher(None, cur, nx[:len(cur)]).ratio()
                    results[i]['grows_into_next'] = r >= 0.8
                else:
                    results[i]['grows_into_next'] = False
            if results:
                results[-1]['grows_into_next'] = False
    finally:
        reader.close()
        pool.close()
    if N and reader.count < N and not a.max_frames:
        log(f'주의: 예상 {N}프레임인데 {reader.count}프레임을 읽었어요')
    if diffs:
        import numpy as np
        q = np.percentile(np.array(diffs), [10, 50, 90, 99]).tolist()
        doc['stats_diff'] = {'p10': round(q[0], 2), 'p50': round(q[1], 2), 'p90': round(q[2], 2), 'p99': round(q[3], 2),
                             'over_threshold': int(sum(1 for d in diffs if d > a.threshold)), 'compared': len(diffs)}
    doc['stats'] = stats(reader.count)
    doc['complete'] = True
    progress(reader.count, max(N, reader.count), True)
    if a.out:
        write_json(a.out, doc)
    summ = dict(doc['stats'])
    summ.update({'device': eng.provider, 'provider': doc['engine']['provider_used'], 'dml_options': doc['engine']['dml_options'],
                 'results': len(results),
                 'preview': [r['text'].replace('\n', ' / ')[:80] for r in results if r.get('text')][:3]})
    if 'stats_diff' in doc:
        summ['diff'] = doc['stats_diff']
    out('done', summ)
    return doc


def _cap_step(prev, nxt_info, run_start, a, results, submit, T):
    n, fr, v = prev
    if v is None:
        return
    if not cap_is_end(v, nxt_info, a):
        return
    if v[1] <= a.cap_min_text:
        return
    img, off = cap_input(fr, v[0], a)
    s = run_start if run_start is not None else n
    x0, y0, x1, y1 = v[0]
    end_reason = 'box_gone' if nxt_info is None else ('text_drop' if nxt_info[1] < v[1] * (1.0 - a.cap_drop) else 'height_change')

    def finish(lines):
        lines = strip_label(shift_lines(lines, off), a.cap_label)
        lines = mark_background(lines, fr, v[0], a)
        results.append({'n': n, 't': T(n), 'tc': fmt_tc(T(n)), 'n_start': s, 'n_end': n,
                        't_start': T(s), 't_end': T(n), 't_ocr': T(n), 'box': [x0, y0, x1, y1], 'text_px': v[1],
                        'end_reason': end_reason, 'text': text_of(lines), 'lines': lines})
    submit(img, finish)


# ─────────────────────────── folder ───────────────────────────
def run_folder(a):
    t_all = time.time()
    if not os.path.isdir(a.input):
        raise Fail(2, 'bad_args', f'폴더가 없어요: {a.input}')
    pat = a.pattern or '*.jpg'
    names = sorted(n for n in os.listdir(a.input)
                   if fnmatch.fnmatch(n.lower(), pat.lower()) and os.path.isfile(os.path.join(a.input, n)))
    if a.limit:
        names = names[:a.limit]
    if not names:
        raise Fail(2, 'bad_args', f'{pat} 에 맞는 사진이 없어요')
    eng = Engine(a.models_dir, a.device, a.dml_device, use_cls=a.use_cls, strict=a.strict)
    log(f'엔진: {eng.provider} ({engine_text(eng)}) · 사진 {len(names)}장')
    arr = []
    t_ocr = 0.0
    progress(0, len(names), True)
    for i, nm in enumerate(names):
        p = os.path.join(a.input, nm)
        try:
            img = imread_any(p)
            if img is None:
                raise ValueError('사진을 풀지 못했어요')
            t0 = time.time()
            lines = eng(img)
            t_ocr += time.time() - t0
            ls = []
            for ln in lines:
                x, y, w, h = bbox(ln['box'])
                ls.append({'text': ln['text'], 'score': ln['score'], 'x': x, 'y': y, 'w': w, 'h': h, 'box': ln['box']})
            arr.append({'file': nm, 'width': int(img.shape[1]), 'height': int(img.shape[0]),
                        'text': '\n'.join(x['text'] for x in ls), 'lines': ls})
        except Exception as e:  # noqa: BLE001
            arr.append({'file': nm, 'error': f'{type(e).__name__}: {e}'[:300]})
        progress(i + 1, len(names))
    if a.out:
        write_json(a.out, arr)
    if a.meta_out:
        write_json(a.meta_out, {'tool': a.tool or f'siro_ocr.py {SCRIPT_VERSION}', 'created': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
                                'folder': a.input_rel or a.input, 'pattern': pat, 'count': len(arr), 'engine': eng.meta(),
                                'seconds': round(time.time() - t_all, 1), 'ocr_seconds': round(t_ocr, 1),
                                'sec_per_image': round(t_ocr / len(names), 3)})
    progress(len(names), len(names), True)
    out('done', {'images': len(arr), 'with_text': sum(1 for x in arr if x.get('text')),
                 'failed': sum(1 for x in arr if x.get('error')), 'seconds': round(time.time() - t_all, 1),
                 'sec_per_image': round(t_ocr / len(names), 3), 'device': eng.provider,
                 'provider': eng.meta()['provider_used'], 'dml_options': eng.meta()['dml_options'],
                 'preview': [f"{x['file']}: {x['text'][:60]}".replace('\n', ' / ') for x in arr if x.get('text')][:3]})


# ─────────────────────────── warmup / mkkeys / info ───────────────────────────
# 워밍업에서 재는 장치 이름 → (device, dml_device)
BENCH_DEVICES = {'cuda': ('cuda', None), 'dml': ('dml', 'high_performance'), 'dml_low': ('dml', 'minimum_power'), 'cpu': ('cpu', None)}


def run_warmup(a):
    img_path = a.image or os.path.join(HERE, 'ocr_test.png')
    img = imread_any(img_path)
    if img is None:
        raise Fail(5, 'read_failed', f'시험 사진을 읽지 못했어요: {img_path}')
    res = {'info': env_info(), 'image': os.path.basename(img_path), 'bench': {}}
    has_dml = bool(res['info'].get('dml') and IS_WIN)
    has_cuda = bool(res['info'].get('cuda'))
    if a.devices:
        devices = [d.strip() for d in a.devices.split(',') if d.strip()]
        bad = [d for d in devices if d not in BENCH_DEVICES]
        if bad:
            raise Fail(2, 'bad_args', f'devices 에 모르는 장치가 있어요: {bad} ({", ".join(BENCH_DEVICES)})')
    elif a.device == 'cpu':
        devices = ['cpu']
    elif a.device == 'cuda' or (a.device == 'auto' and has_cuda):
        devices = ['cuda', 'cpu'] if has_cuda else ['cpu']
    else:   # v1.4와 같음: DML 환경이면 DML(고성능)·CPU
        devices = ['dml', 'cpu'] if has_dml else ['cpu']
    best = None
    for label in devices:
        dev, dml_dev = BENCH_DEVICES[label]
        try:
            t0 = time.time()
            # dml(고성능)은 v1.4처럼 기본 장치로 한 번 더 해 보고(CPU로 밀리면 안 됨으로 적음), 나머지는 요청한 장치만
            eng = Engine(a.models_dir, dev, dml_dev or a.dml_device, use_cls=a.use_cls, strict=(label != 'dml'))
            init = time.time() - t0
            if eng.provider != dev:
                res['bench'][label] = {'ok': False, 'error': f'{dev}로 못 만들고 {eng.provider}로 밀렸어요', 'attempts': eng.attempts}
                continue
            lines = eng(img)
            times = []
            for _ in range(max(1, a.bench)):
                t1 = time.time()
                lines = eng(img)
                times.append(time.time() - t1)
            times.sort()
            txt = [ln['text'] for ln in lines]
            sim = difflib.SequenceMatcher(None, norm(''.join(TEST_LINES)), norm(''.join(txt))).ratio()
            b = {'ok': True, 'device': eng.provider, 'init_seconds': round(init, 2), 'sec_per_image': round(times[len(times) // 2], 4),
                 'runs': len(times), 'lines': txt, 'similarity': round(sim, 3), 'attempts': eng.attempts,
                 'dml_options': eng.dml_opts if eng.provider == 'dml' else None, 'models': eng.meta()['models']}
            res['bench'][label] = b
            if best is None or b['sec_per_image'] < res['bench'][best]['sec_per_image']:
                best = label
        except Fail as e:
            if e.code != 4:
                raise
            res['bench'][label] = {'ok': False, 'error': e.msg[:400]}
        except Exception as e:  # noqa: BLE001
            res['bench'][label] = {'ok': False, 'error': f'{type(e).__name__}: {e}'[:400]}
    if best is None:
        raise Fail(4, 'engine_failed', '워밍업 실패: ' + json.dumps(res['bench'], ensure_ascii=False)[:600])
    res['best'] = best
    res['best_device'] = BENCH_DEVICES[best][0]
    res['ok'] = res['bench'][best]['similarity'] >= 0.8
    out('result', res)


def run_mkkeys(a):
    import yaml
    with open(a.yml, encoding='utf-8') as f:
        d = yaml.safe_load(f)
    chars = ((d or {}).get('PostProcess') or {}).get('character_dict')
    if not isinstance(chars, list) or len(chars) < 10:
        raise Fail(3, 'models_missing', 'inference.yml 에 character_dict 가 없어요')
    chars = [str(c) for c in chars]
    if any('\n' in c or '\r' in c for c in chars):
        raise Fail(3, 'models_missing', 'character_dict 에 줄바꿈 글자가 있어요')
    res = {'count': len(chars)}
    if a.onnx:
        import onnxruntime as ort
        so = ort.SessionOptions()
        so.log_severity_level = 4
        s = ort.InferenceSession(a.onnx, so, providers=['CPUExecutionProvider'])
        dim = s.get_outputs()[0].shape[-1]
        res['onnx_classes'] = dim
        if isinstance(dim, int) and dim != len(chars) + 2:
            raise Fail(3, 'models_missing', f'글자 수({len(chars)})가 모델 출력({dim})과 맞지 않아요')
    tmp = a.out + '.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        f.write('\n'.join(chars) + '\n')
    os.replace(tmp, a.out)
    out('result', res)


def main(argv=None):
    ap = argparse.ArgumentParser(prog='siro_ocr.py')
    sub = ap.add_subparsers(dest='action', required=True)
    sub.add_parser('info')
    k = sub.add_parser('mkkeys')
    k.add_argument('--yml', required=True)
    k.add_argument('--out', required=True)
    k.add_argument('--onnx')

    def common(p):
        p.add_argument('--models-dir', required=True)
        p.add_argument('--device', choices=['auto', 'cuda', 'dml', 'cpu'], default='auto')
        p.add_argument('--dml-device', default='high_performance',
                       help='high_performance(고성능 GPU) / minimum_power(저전력 GPU, 보통 내장 GPU) / 장치 번호 / default')
        p.add_argument('--strict', action='store_true', help='요청한 장치가 안 되면 CPU로 내려가지 않고 실패(종료코드 4)')
        p.add_argument('--use-cls', action='store_true', help='글자 방향 분류기(cls) 켜기. 방송 글자는 뒤집히지 않아서 기본은 끔')
        p.add_argument('--tool')
    w = sub.add_parser('warmup')
    common(w)
    w.add_argument('--image')
    w.add_argument('--bench', type=int, default=5)
    w.add_argument('--devices', help='잴 장치 목록 (쉼표): cuda, dml(고성능), dml_low(저전력·내장), cpu. 생략하면 --device 기준')
    c = sub.add_parser('clip')
    common(c)
    c.add_argument('--input', required=True)
    c.add_argument('--input-rel')
    c.add_argument('--out')
    c.add_argument('--mode', choices=['changes', 'caption', 'all'], default='changes')
    c.add_argument('--ffmpeg')
    c.add_argument('--width', type=int)
    c.add_argument('--height', type=int)
    c.add_argument('--fps', type=float)
    c.add_argument('--start', type=float, default=0.0)
    c.add_argument('--frames', type=int)
    c.add_argument('--max-frames', type=int)
    c.add_argument('--clip-json-rel')
    c.add_argument('--source')
    c.add_argument('--crop')
    c.add_argument('--scale-width', type=int)
    c.add_argument('--roi')
    c.add_argument('--ocr-roi', action='store_true')
    c.add_argument('--workers', type=int, default=0, help='동시에 돌릴 OCR 엔진 수. 0=자동(GPU 2개, CPU 1개), 최대 4')
    c.add_argument('--prefetch', type=int, default=6, help='OCR을 기다리는 프레임을 최대 몇 개까지 미리 읽어 둘지 (기본 6)')
    c.add_argument('--threshold', type=float, default=3.0)
    c.add_argument('--min-interval', type=float, default=0.0)
    c.add_argument('--diff-width', type=int, default=160)
    c.add_argument('--step', type=int, default=1)
    c.add_argument('--cap-dark-v', type=int, default=125)
    c.add_argument('--cap-dark-s', type=int, default=60)
    c.add_argument('--cap-frac', type=float, default=0.45)
    c.add_argument('--cap-min-rows', type=int, default=25)
    c.add_argument('--cap-min-cols', type=int, default=150)
    c.add_argument('--cap-text-v', type=int, default=185)
    c.add_argument('--cap-text-s', type=int, default=50)
    c.add_argument('--cap-drop', type=float, default=0.25)
    c.add_argument('--cap-height-change', type=int, default=12)
    c.add_argument('--cap-min-text', type=int, default=150)
    c.add_argument('--cap-input', choices=['box', 'mask', 'frame'], default='box')
    c.add_argument('--cap-pad', type=int, default=6)
    c.add_argument('--cap-det-side', type=int, default=960)
    c.add_argument('--cap-label', default='')
    c.add_argument('--cap-min-white', type=float, default=0.05)
    c.add_argument('--cap-desat', type=int, default=60)
    f = sub.add_parser('folder')
    common(f)
    f.add_argument('--input', required=True)
    f.add_argument('--input-rel')
    f.add_argument('--pattern', default='*.jpg')
    f.add_argument('--limit', type=int)
    f.add_argument('--out')
    f.add_argument('--meta-out')
    a = ap.parse_args(argv)
    if a.action == 'clip':
        if a.step < 1 or a.diff_width < 16 or a.threshold < 0 or a.min_interval < 0:
            raise Fail(2, 'bad_args', 'step·diff-width·threshold·min-interval 값이 이상해요')
        if a.workers < 0 or a.workers > 4 or a.prefetch < 1 or a.prefetch > 64:
            raise Fail(2, 'bad_args', 'workers(0~4)·prefetch(1~64) 값이 이상해요')
    signal.signal(signal.SIGTERM, _on_term)
    if a.action == 'info':
        out('result', env_info())
    elif a.action == 'mkkeys':
        run_mkkeys(a)
    elif a.action == 'warmup':
        run_warmup(a)
    elif a.action == 'clip':
        run_clip(a)
    elif a.action == 'folder':
        run_folder(a)
    return 0


if __name__ == '__main__':
    import logging
    logging.disable(logging.WARNING)
    try:
        sys.exit(main())
    except Fail as e:
        out('error', f'{e.key} {e.msg}')
        sys.exit(e.code)
    except SystemExit:
        raise
    except KeyboardInterrupt:
        out('error', 'cancelled 취소됨')
        sys.exit(130)
    except Exception as e:  # noqa: BLE001
        import traceback
        out('error', f'unexpected {type(e).__name__}: {str(e)[:300]}')
        sys.stderr.write(traceback.format_exc())
        sys.exit(1)
