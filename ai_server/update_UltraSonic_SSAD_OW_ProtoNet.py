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

# 모델 파일은 임시 파일에 쓴 뒤 바꿔치기한다(추론 워커가 쓰다 만 파일을 읽지 않도록).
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
    return np.asarray([float(p) for p in parts], dtype=np.float32)


# 2026-12-10 기준값(임계치) 산출 변경 (ai_server_ultrasonic, LDMS와 같은 방식)
# 예전에는 학습에 쓴 데이터의 점수 최댓값(max)을 돌려주고 부르는 쪽이 그것을 임계치로 썼다. 학습에 쓴 데이터라 점수가
# 작게 나와 처음 보는 정상 데이터도 이상으로 판정했다. 그래서 검증용을 먼저 떼어 두고(학습에 쓰지 않음) 그 점수로 정한다.
# 최소 5건(학습 3 + 검증 2): 학습용이 2건이면 반복 복사 학습에서 NaN 이 나는 경우가 있었다(ai_server_ultrasonic 시험).
MIN_SAMPLES = 5
MIN_VAL = 4
MAX_VAL = 50
SPLIT_SEED = 42


def split_train_val(signals):
    """검증 max(4, 20%)건(최대 50건)과 학습 나머지로 나눈다. 학습용이 절반 이상 남도록 검증 건수를 줄인다(검증 최소 1, 학습 최소 2).
    예: 5건 → 3/2, 10건 → 6/4, 100건 → 80/20. 시드 고정으로 같은 데이터면 항상 같게 나뉜다."""
    n = len(signals)
    n_val = max(1, min(MAX_VAL, max(MIN_VAL, int(round(n * 0.2))), n // 2, n - 2))
    order = np.random.RandomState(SPLIT_SEED).permutation(n)
    return signals[order[n_val:]], signals[order[:n_val]]


def calc_threshold(val_scores):
    """검증 점수로 기준값: max(99.9% 지점 × 1.3, 최댓값 × 1.3, 평균 + 6 × 표준편차)."""
    arr = np.asarray(val_scores, dtype=np.float64)
    return float(max(np.percentile(arr, 99.9) * 1.3, np.max(arr) * 1.3, np.mean(arr) + 6.0 * np.std(arr)))


class BaseTrainer(pl.LightningModule):
    def __init__(self, n_filters, n_support, n_query, n, m, lr, normal_signals):
        super().__init__()
        self.save_hyperparameters(ignore=['normal_signals'])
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
        dists = euclidean_dist(query_logits, prototypes)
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
            # 워커는 계속 떠 있으므로 시드를 요청마다 다시 고정한다(같은 데이터면 같은 모델·기준값).
            random.seed(42)
            np.random.seed(42)
            torch.manual_seed(42)
            location = payload['location']
            sensor_data_list = payload['sensorData']
            save_url = payload.get('saveUrl', r"C:/LDMS/python_env/data")

            os.makedirs(save_url, exist_ok=True)
            ckpt_path = os.path.join(save_url, f'{location}.ckpt')
            proto_path = os.path.join(save_url, f'{location}_prototype.npy')

            raw_signals = np.asarray([parse_signal_text(x) for x in sensor_data_list], dtype=np.float32)
            # NaN/Inf 가 하나라도 섞이면 모델 값이 NaN 이 되므로 학습 전에 거부한다(ai_server_ultrasonic 과 같음).
            # parse_signal_text 는 diag_infer·diag_train 도 같이 쓰므로 거기는 건드리지 않고 여기서만 검사한다.
            if raw_signals.size == 0 or not np.isfinite(raw_signals).all():
                raise ValueError('학습 데이터에 비어 있거나 유효하지 않은 값(NaN/Inf)이 있습니다')
            if len(raw_signals) < MIN_SAMPLES:
                raise ValueError(f'기준값을 정하려면 정상 데이터가 최소 {MIN_SAMPLES}건 필요합니다. (현재 {len(raw_signals)}건)')

            # 반복 복사(np.tile) 전에 원본에서 검증용을 먼저 떼어 둔다(복사 후 나누면 학습·검증에 같은 데이터가 섞임).
            train_signals, val_signals = split_train_val(raw_signals)

            n_support = 5
            n_query = 8
            required_samples = n_support + n_query
            fit_signals = train_signals
            if len(fit_signals) < required_samples:
                repeat_count = (required_samples // len(fit_signals)) + 1
                fit_signals = np.tile(fit_signals, (repeat_count, 1))

            # 1. 모델 학습 (학습용 데이터만 사용)
            model = BaseTrainer(n_filters=20, n_support=n_support, n_query=n_query, n=7, m=6, lr=5.0e-05, normal_signals=fit_signals)
            trainer = pl.Trainer(logger=False, max_epochs=20, accelerator='cpu', devices=1, deterministic=True, enable_checkpointing=False, enable_progress_bar=False, enable_model_summary=False)
            trainer.fit(model)

            # 2. 학습용 원본으로 prototype, 검증용으로 점수 계산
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

            # 검증에 쓴 모델을 그대로 저장한다(다시 학습하면 점수 크기가 달라져 기준값과 맞지 않음).
            # 임시 파일에 쓴 뒤 바꿔치기(추론 워커가 쓰다 만 파일을 읽지 않도록). prototype 은 ckpt 안에도 같이 저장된다.
            save_model_pair({'state_dict': model.state_dict(), 'n_filters': 20, 'location': location}, ckpt_path,
                            prototype.numpy(), proto_path)

            # 3. 결과 리턴. scores·min·max·mean은 검증 점수 기준이고, 판정 기준값은 threshold로 준다(max 대신 threshold 사용).
            scores = [float(v) for v in val_scores]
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