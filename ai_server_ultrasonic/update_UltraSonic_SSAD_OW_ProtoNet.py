import argparse
import os
import json
import sys
import warnings
import logging

warnings.filterwarnings("ignore")
logging.getLogger("lightning.pytorch").setLevel(logging.ERROR)
logging.getLogger("pytorch_lightning").setLevel(logging.ERROR)

import numpy as np
import torch
import lightning.pytorch as pl
import random
import math
import re

_TORCH_THREADS = int(os.environ.get("OMP_NUM_THREADS", "2") or 2)
if _TORCH_THREADS > 0:
    torch.set_num_threads(_TORCH_THREADS)

_SAFE_LOCATION = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
EXPECTED_BINS = 320

random.seed(42)
np.random.seed(42)
torch.manual_seed(42)

try:
    from .dataset import LeakDataset, KAERIBatchSampler
    from .loss import euclidean_dist
    from .model_ultrasonic_cnn import Classifier
    from . import taug
except ImportError:
    from dataset import LeakDataset, KAERIBatchSampler
    from loss import euclidean_dist
    from model_ultrasonic_cnn import Classifier
    import taug

try:
    from .model_io import save_model_pair
except ImportError:
    from model_io import save_model_pair

def augment_list():
    return [
        (taug.flip, 0., 1.0), (taug.jitter, 0., 0.24), (taug.scailing, 0., 0.8),
        (taug.magnitude_warp, 0., 1.6), (taug.time_warp, 0., 1.6),
        (taug.window_slice, 0., 0.8), (taug.window_warp, 0., 0.8),
    ]

class RandAugment:
    def __init__(self, n, m):
        self.n = n
        self.m = m
        self.augment_list = augment_list()

    def __call__(self, img):
        ops = random.choices(self.augment_list, k=self.n)
        for op, minval, maxval in ops:
            val = (float(self.m) / 10) * float(maxval - minval) + minval
            img = op(img, val)
        return img

def parse_signal_text(text: str) -> np.ndarray:
    parts = [p.strip() for p in str(text).split('|') if p.strip() != '']
    arr = np.asarray([float(p) for p in parts], dtype=np.float32)
    # 2026-12-10(LDMS A-4): NaN/Inf가 하나라도 섞이면 모델 값이 NaN이 되므로 받지 않는다.
    if arr.size == 0 or not np.isfinite(arr).all():
        raise ValueError('학습 데이터에 비어 있거나 유효하지 않은 값(NaN/Inf)이 있습니다')
    if arr.size != EXPECTED_BINS:
        raise ValueError(f'학습 데이터 길이는 {EXPECTED_BINS}개여야 합니다 (현재 {arr.size}개)')
    return arr


# ---------------------------------------------------------------------------------------------
# 기준값(임계치) 산정 — 2026-12-10 LDMS(update_UltraSonic, 설계서 LDMS_ULTRASONIC_THRESHOLD_DESIGN.md)와 같은 방식.
# 예전에는 학습에 쓴 데이터의 점수 최댓값을 임계치로 썼다. 모델은 학습한 데이터에 점수를 낮게 주므로
# 처음 보는 정상 데이터도 이상으로 판정했다(web_ultrasonic 실측: 이후 정상 데이터 오탐 15~20%, 학습 3건이면 100%).
# 그래서 고른 데이터에서 검증용을 먼저 떼어 두고(학습에 쓰지 않음), 그 검증 점수로 임계치를 정한다.
# ---------------------------------------------------------------------------------------------
# 최소 5건(학습 3 + 검증 2). LDMS는 3건(학습 2 + 검증 1)이지만, 2026-12-10 실데이터 시험(센서 4대 × 시작 위치 2곳)에서
# 학습용이 2건이면 16번 중 4번 모델 값이 NaN이 되어 실패했고, 학습용 3건 이상(5건 이상 선택)에서는 한 번도 실패하지 않았다.
# (학습용이 적으면 같은 데이터를 반복 복사해 학습하는데, 정상과 가짜 이상 쌍이 같은 데이터라 거리가 0으로 몰려 1/거리가 터진다)
# 검증용이 없으면 기준값을 정할 수 없다. 건수가 적을수록 임계치가 크게 흔들리므로(5~8건 시험에서 0.3~3.8) 여러 날에 걸쳐 충분히 고른다.
MIN_SAMPLES = 5
MIN_VAL = 4
MAX_VAL = 50
SPLIT_SEED = 42


def split_train_val(signals):
    """원본을 검증 max(4, 20%)건(최대 50건)과 학습 나머지로 나눈다. 데이터가 적으면 학습용이 절반 이상 남도록
    검증 건수를 줄인다(검증 최소 1건, 학습 최소 2건). 같은 데이터면 항상 같게 나뉘도록 시드를 고정한다.
    예: 3건 → 학습 2/검증 1, 10건 → 6/4, 100건 → 80/20, 500건 → 450/50.
    시간순이 아니라 섞어서 나눈다(특정 시점만 검증으로 떼면 그 시점 편향이 생김). 고른 데이터가 여러 날에 걸쳐 있어야
    이후 데이터에도 맞는 임계치가 나온다(LDMS 실측: 첫날 반나절치로만 만들면 이후 오탐 38.7%)."""
    n = len(signals)
    n_val = max(1, min(MAX_VAL, max(MIN_VAL, int(round(n * 0.2))), n // 2, n - 2))
    order = np.random.RandomState(SPLIT_SEED).permutation(n)
    return signals[order[n_val:]], signals[order[:n_val]]


def calc_threshold(val_scores):
    """학습에 쓰지 않은 검증 점수로 기준값을 정한다. 세 값 중 가장 큰 값(가장 느슨한 값)을 쓴다.
      - 검증 99.9% 지점 × 1.3 : 가끔 튀는 값에 강하지만 검증이 1,000건 미만이면 사실상 최댓값과 같다
      - 검증 최댓값 × 1.3     : 검증 데이터는 모두 정상으로 통과시키고 30% 여유
      - 검증 평균 + 6 × 표준편차: 데이터 전체를 써서 검증 건수가 적을 때도 덜 흔들린다
    ×1.3은 앞으로 들어올 정상 데이터가 검증 때 본 범위를 조금 넘을 수 있어서 두는 여유다(LDMS 실측에서 여유가 9%까지
    좁아진 경우가 있어 1.3보다 낮추지 않는다). 모델마다 점수 크기가 달라 고정 하한은 두지 않는다(진동 모델과 같은 공식)."""
    arr = np.asarray(val_scores, dtype=np.float64)
    return float(max(np.percentile(arr, 99.9) * 1.3,
                     np.max(arr) * 1.3,
                     np.mean(arr) + 6.0 * np.std(arr)))


class BaseTrainer(pl.LightningModule):
    def __init__(self, n_filters, n_support, n_query, n, m, lr, normal_signals):
        super().__init__()
        # logger=False·enable_checkpointing=False라 self.hparams를 쓰지 않으며,
        # save_hyperparameters()는 inspect.currentframe()을 써서 Nuitka 컴파일 시 깨질 수 있어 호출하지 않는다.
        self.n_filters = n_filters
        self.n_support = n_support
        self.n_query = n_query
        self.lr = lr
        
        self.model = Classifier(n_filters=self.n_filters)
        self.transforms = RandAugment(n=n, m=m)
        self.normal_signals = np.asarray(normal_signals, dtype=np.float32)

    def train_dataloader(self):
        normal_data = self.normal_signals
        labels = np.array([1] * len(normal_data), dtype=int)
        labels = np.concatenate([labels, -labels])
        leak_data = normal_data.copy()
        data = np.concatenate([normal_data, leak_data])

        dataset = LeakDataset(data=data, labels=labels, transforms=self.transforms, normalize=False)
        sampler = KAERIBatchSampler(
            labels=labels, n_support=self.n_support, n_query=self.n_query, n_iters=20
        )
        return torch.utils.data.DataLoader(dataset, num_workers=0, batch_sampler=sampler, pin_memory=False)

    def configure_optimizers(self):
        optimizer = torch.optim.AdamW(self.model.parameters(), self.lr)
        scheduler = torch.optim.lr_scheduler.CosineAnnealingWarmRestarts(optimizer=optimizer, T_0=25)
        return [optimizer], [scheduler]

    def training_step(self, data, idx):
        signals, labels = data['data'], data['label']
        logits = self.model(signals)
        support_logits = logits[:self.n_support]
        prototypes = support_logits.mean(0)
        query_logits = logits[self.n_support:]
        dists = euclidean_dist(query_logits, prototypes).clamp(min=1e-6)
        query_labels = torch.LongTensor([0] * self.n_query + [1] * self.n_query).to(signals.device)
        loss = (dists ** (1 - 2 * query_labels)).sum()
        return loss

def main():
    while True:
        line = sys.stdin.readline()
        if not line:
            break

        try:
            payload = json.loads(line)
            # 2026-12-10: 시드를 요청마다 다시 정한다. 예전(LDMS도)에는 워커가 뜰 때 한 번만 정해서, 같은 데이터라도
            # 그 워커가 앞서 몇 번 학습했는지에 따라 결과(임계치)가 달라졌다.
            random.seed(42)
            np.random.seed(42)
            torch.manual_seed(42)
            location = str(payload['location'] or '').strip()
            if not _SAFE_LOCATION.match(location) or '..' in location or location.startswith('.'):
                raise ValueError('유효하지 않은 location 형식입니다')
            sensor_data_list = payload['sensorData']
            # 2026-12-02: saveUrl이 없으면 LDMS 폴더(C:/LDMS/...)에 몰래 쓰던 기본값을 없앴다. 저장 위치는 부르는 쪽이 정한다.
            save_url = payload.get('saveUrl')
            if not save_url:
                raise ValueError('saveUrl(모델 저장 폴더)이 필요합니다')
            # 2026-12-02 web_ultrasonic 진단모델 화면: 학습 값을 요청으로 받는다. 없으면 예전 고정값(LDMS와 같음).
            def _opt_int(key, default):
                v = payload.get(key)
                return default if v is None or v == '' else int(v)
            def _opt_float(key, default):
                v = payload.get(key)
                return default if v is None or v == '' else float(v)
            n_filters = _opt_int('nFilters', 20)
            n_support = _opt_int('nSupport', 5)
            n_query = _opt_int('nQuery', 8)
            lr = _opt_float('lr', 5.0e-05)
            max_epochs = _opt_int('epochs', 20)
            if min(n_filters, n_support, n_query, max_epochs) < 1 or not (0 < lr < 1):
                raise ValueError('nFilters·nSupport·nQuery·epochs는 1 이상, lr은 0과 1 사이여야 합니다')

            os.makedirs(save_url, exist_ok=True)
            ckpt_path = os.path.join(save_url, f'{location}.ckpt')
            proto_path = os.path.join(save_url, f'{location}_prototype.npy')

            raw_signals = np.asarray([parse_signal_text(x) for x in sensor_data_list], dtype=np.float32)
            if len(raw_signals) < MIN_SAMPLES:
                raise ValueError(f'기준값을 정하려면 정상 데이터가 최소 {MIN_SAMPLES}건 필요합니다. (현재 {len(raw_signals)}건)')

            # 반복 복사(np.tile) 전에 원본에서 검증용을 먼저 떼어 둔다. 복사한 뒤 나누면 같은 데이터가 학습·검증 양쪽에
            # 들어가 검증 점수가 작게 나온다(데이터 누수).
            train_signals, val_signals = split_train_val(raw_signals)

            required_samples = n_support + n_query
            fit_signals = train_signals
            if len(fit_signals) < required_samples:
                repeat_count = (required_samples // len(fit_signals)) + 1
                fit_signals = np.tile(fit_signals, (repeat_count, 1))

            # 1. 모델 학습 (학습용 데이터만 사용)
            model = BaseTrainer(n_filters=n_filters, n_support=n_support, n_query=n_query, n=7, m=6, lr=lr, normal_signals=fit_signals)
            trainer = pl.Trainer(logger=False, max_epochs=max_epochs, accelerator='cpu', devices=1, deterministic=True, enable_checkpointing=False, enable_progress_bar=False, enable_model_summary=False)
            trainer.fit(model)

            # 2. 학습용 데이터(복사 전 원본)로 prototype, 검증용 데이터로 거리(Score) 계산
            model.eval()
            with torch.no_grad():
                train_emb = model.model(torch.from_numpy(train_signals).float())
                prototype = train_emb.mean(0).detach().cpu()
                if prototype.ndim == 1:
                    prototype = prototype.unsqueeze(0)

                val_emb = model.model(torch.from_numpy(val_signals).float())
                val_scores = torch.norm(val_emb.cpu() - prototype, dim=1).numpy().astype(np.float64)

            if not np.isfinite(val_scores).all() or not np.isfinite(prototype.numpy()).all():
                raise ValueError('검증 점수나 prototype에 유효하지 않은 값(NaN/Inf)이 있어 모델을 저장하지 않습니다')
            threshold = calc_threshold(val_scores)
            if not np.isfinite(threshold) or threshold <= 0:
                raise ValueError('검증 점수로 유효한 임계치를 계산할 수 없습니다(데이터가 모두 동일하거나 0일 수 있습니다)')

            # 검증에 쓴 모델을 그대로 저장한다(다시 학습하면 점수 크기가 달라져 임계치와 맞지 않음).
            # 임시 파일에 쓴 뒤 바꿔치기(추론 워커가 쓰다 만 파일을 읽지 않도록), prototype은 ckpt 안에도 넣는다(model_io).
            save_model_pair({'state_dict': model.state_dict(), 'n_filters': n_filters, 'location': location}, ckpt_path,
                            prototype.numpy(), proto_path)

            # 3. 결과 리턴. 2026-12-10부터 scores·min·max·mean은 검증 점수 기준이고, 판정 임계치는 threshold로 준다.
            #    (예전 호출 쪽은 max를 임계치로 썼다. web_ultrasonic은 threshold가 있으면 그것을 쓴다)
            scores = [float(s) for s in val_scores]
            result = {
                'ok': True,
                'location': location,
                'count': len(scores),
                'trainCount': int(len(train_signals)),
                'valCount': int(len(val_signals)),
                'scores': scores,
                'min': float(np.min(val_scores)),
                'max': float(np.max(val_scores)),
                'mean': float(np.mean(val_scores)),
                'std': float(np.std(val_scores)),
                'threshold': threshold,
            }
            
            print(json.dumps(result, ensure_ascii=False))
            sys.stdout.flush()

        except Exception as e:
            print(json.dumps({'ok': False, 'error': str(e)}))
            sys.stdout.flush()

if __name__ == '__main__':
    main()