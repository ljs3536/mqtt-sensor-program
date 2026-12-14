import argparse
import os
import json
import re
import sys
from collections import OrderedDict

import numpy as np
import torch

_TORCH_THREADS = int(os.environ.get("OMP_NUM_THREADS", "2") or 2)
if _TORCH_THREADS > 0:
    torch.set_num_threads(_TORCH_THREADS)

_SAFE_LOCATION = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
EXPECTED_BINS = 320

try:
    from .model_ultrasonic_cnn import Classifier
except ImportError:
    from model_ultrasonic_cnn import Classifier

try:
    from .model_io import resolve_model_pair, load_checkpoint, load_prototype
except ImportError:
    from model_io import resolve_model_pair, load_checkpoint, load_prototype

MAX_MODEL_CACHE = 32


def load_cached_model(cache: OrderedDict, ckpt_path: str, proto_path: str):
    """(경로, mtime_ns) 기준으로 모델과 prototype을 캐싱한다. 파일이 교체되면 자동으로 다시 로드.

    2026-12-10 LDMS와 맞춤: 읽기는 model_io(바꿔치기와 겹치면 한 번 더 읽기), prototype은 ckpt 안의 것을 먼저 쓴다
    (ckpt와 prototype이 항상 같은 학습 결과). LDMS는 캐시를 없앴지만 여기서는 둔다. 학습 저장이 임시 파일 → 바꿔치기라
    파일이 바뀌면 mtime이 달라져 캐시가 저절로 버려지고, 패킷마다 1 MB ckpt를 다시 읽지 않아도 된다.
    """
    key = (ckpt_path, proto_path)
    stamp = (os.stat(ckpt_path).st_mtime_ns, os.stat(proto_path).st_mtime_ns)
    hit = cache.get(key)
    if hit is not None and hit[0] == stamp:
        cache.move_to_end(key)
        return hit[1], hit[2]

    bundle = load_checkpoint(ckpt_path)
    state_dict = bundle['state_dict'] if isinstance(bundle, dict) and 'state_dict' in bundle else bundle
    n_filters = int(bundle.get('n_filters', 20)) if isinstance(bundle, dict) else 20

    model = Classifier(n_filters=n_filters)
    model.load_state_dict(normalize_state_dict(state_dict), strict=False)
    model.eval()

    prototype = load_prototype(proto_path, bundle).astype(np.float32)
    proto = torch.from_numpy(prototype).float()
    if proto.ndim == 2:
        proto = proto.squeeze(0)

    cache[key] = (stamp, model, proto)
    cache.move_to_end(key)
    while len(cache) > MAX_MODEL_CACHE:
        cache.popitem(last=False)
    return model, proto


def parse_signal_text(text: str) -> np.ndarray:
    parts = [p.strip() for p in str(text).split('|') if p.strip() != '']
    arr = np.asarray([float(p) for p in parts], dtype=np.float32)
    # 2026-12-10(LDMS A-4): NaN/Inf가 섞이면 점수가 NaN이 된다. 받지 않고 오류로 돌려준다.
    if arr.size == 0 or not np.isfinite(arr).all():
        raise ValueError('추론 데이터에 비어 있거나 유효하지 않은 값(NaN/Inf)이 있습니다')
    if arr.size != EXPECTED_BINS:
        raise ValueError(f'추론 데이터 길이는 {EXPECTED_BINS}개여야 합니다 (현재 {arr.size}개)')
    return arr


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument('--stdin', action='store_true')
    parser.add_argument('--threshold', type=float, default=None)
    return parser.parse_args()

def normalize_state_dict(state_dict):
    # 변경: LightningModule로 저장된 checkpoint의 'model.' prefix를 제거한다.
    normalized = {}
    for key, value in state_dict.items():
        if key.startswith('model.'):
            normalized[key[len('model.'):]] = value
        else:
            normalized[key] = value
    return normalized


def main():
    args = parse_args()

    if not args.stdin:
        raise ValueError('This script requires --stdin JSON input.')

    model_cache: OrderedDict = OrderedDict()

    while True:
        line = sys.stdin.readline()
        if not line:
            break

        try:
            payload = json.loads(line)

            location = str(payload['location'] or '').strip()
            if not _SAFE_LOCATION.match(location) or '..' in location or location.startswith('.'):
                raise ValueError('유효하지 않은 location 형식입니다')
            sensor_data = payload['sensorData']
            url = payload['url']

            ckpt_path = os.path.join(url, f'{location}.ckpt')
            default_ckpt_path = os.path.join(url, 'default.ckpt')
            proto_path = os.path.join(url, f'{location}_prototype.npy')
            default_proto_path = os.path.join(url, 'default_prototype.npy')

            # 센서별 ckpt·prototype이 둘 다 있을 때만 센서별 모델, 아니면 기본 모델 짝을 쓴다(2026-12-10 LDMS와 같음).
            # 예전에는 센서별 ckpt + 기본 prototype처럼 서로 다른 모델의 파일을 섞어 쓸 수 있었다.
            target_ckpt, target_npy = resolve_model_pair(ckpt_path, proto_path, default_ckpt_path, default_proto_path)

            # ----------------------------
            # 모델·prototype 로드 (파일 mtime 기반 LRU 캐시)
            # ----------------------------
            model, proto = load_cached_model(model_cache, target_ckpt, target_npy)

            # ----------------------------
            # 데이터 파싱
            # ----------------------------
            signal = parse_signal_text(sensor_data)

            # ----------------------------
            # 추론
            # ----------------------------
            with torch.no_grad():
                x = torch.from_numpy(signal[None, :]).float()

                emb = model(x).squeeze(0)

                dist = torch.norm(emb - proto)
                score = float(dist.item())

            # NaN 점수는 JSON으로 내보낼 수 없어(HTTP 500) 실패로 돌려준다(2026-12-10, LDMS A-4).
            if not np.isfinite(score):
                raise ValueError('점수가 유효하지 않은 값(NaN/Inf)입니다')

            # ----------------------------
            # 결과
            # ----------------------------
            result = {
                'ok': True,
                'location': location,
                'prototypeReady': True,
                'score': score,
            }

            if args.threshold is not None:
                result['pred'] = 1 if score > args.threshold else 0

            print(json.dumps(result, ensure_ascii=False))
            sys.stdout.flush()

        except Exception as e:
            print(json.dumps({
                "ok": False,
                "error": str(e)
            }))
            sys.stdout.flush()


if __name__ == '__main__':
    main()