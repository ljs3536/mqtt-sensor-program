import argparse
import json
import math
import os
import sys
import warnings

warnings.filterwarnings("ignore")

import numpy as np
import torch

# 진단모델 학습 스레드 수.
# 예전에는 1로 고정되어 16코어 PC에서도 코어 1개만 써서 CNN 50 epoch에 약 4분 20초가 걸렸다
# (8스레드 약 1분 30초, 2026-12-01 측정: CNN epoch당 1스레드 5.3초 → 8스레드 1.75초, 8개 이상은 효과 작음).
# 진단 학습 워커는 1개(fast_server DIAG_WORKERS)이고 실시간 추론 워커가 따로 돌므로
# 기본값은 CPU 코어 수의 절반(최대 8). DIAG_TORCH_THREADS 환경변수로 바꿀 수 있다.
def _train_threads():
    env = os.environ.get("DIAG_TORCH_THREADS", "").strip()
    if env.isdigit() and int(env) > 0:
        return int(env)
    return max(1, min(8, (os.cpu_count() or 2) // 2))


torch.set_num_threads(_train_threads())

import lightning.pytorch as pl

from .diag_spectrum import fft_magnitudes, normalize_window
from .model_vibe_autoencoder import AutoEncoder
from .update_vibe_SSAD_OW_ProtoNet import BaseTrainer, parse_signal_text
from .model_io import save_checkpoint, save_model_pair


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--stdin", action="store_true")
    return parser.parse_args()


def emit(payload):
    print(json.dumps(payload, ensure_ascii=False))
    sys.stdout.flush()


def parse_signals(sensor_data_list):
    signals = [parse_signal_text(text) for text in sensor_data_list if str(text).strip()]
    if not signals:
        raise ValueError("학습할 센서 데이터가 없습니다.")
    lengths = {len(signal) for signal in signals}
    if len(lengths) != 1:
        raise ValueError("선택한 센서 데이터 길이가 서로 다릅니다.")
    return np.asarray(signals, dtype=np.float32)


def threshold_from_scores(scores):
    valid_scores = [float(score) for score in scores if not (math.isnan(score) or math.isinf(score))]
    if not valid_scores:
        valid_scores = [0.0]
    mean_dist = float(np.mean(valid_scores))
    std_dist = float(np.std(valid_scores))
    max_dist = float(np.max(valid_scores))
    p999_dist = float(np.percentile(valid_scores, 99.9))
    calc_threshold = p999_dist * 1.5
    if calc_threshold < max_dist * 1.3:
        calc_threshold = max_dist * 1.3
    if calc_threshold < mean_dist + (6.0 * std_dist):
        calc_threshold = mean_dist + (6.0 * std_dist)
    if calc_threshold < 0.05:
        calc_threshold = 0.05
    return calc_threshold, mean_dist, std_dist


class AETrainer(pl.LightningModule):
    def __init__(self, n_filters, lr, batch_size, normal_signals):
        super().__init__()
        self.model = AutoEncoder(n_filters=n_filters)
        self.lr = lr
        self.batch_size = batch_size
        self.normal_signals = torch.from_numpy(normal_signals).float()
        self.loss_fn = torch.nn.MSELoss()

    def train_dataloader(self):
        dataset = torch.utils.data.TensorDataset(self.normal_signals)
        return torch.utils.data.DataLoader(dataset, batch_size=self.batch_size, shuffle=True)

    def configure_optimizers(self):
        return torch.optim.AdamW(self.model.parameters(), lr=self.lr)

    def training_step(self, batch, idx):
        x = batch[0]
        recon, _ = self.model(x)
        return self.loss_fn(recon, x)


def standardize_rows(signals):
    mean = signals.mean(axis=1, keepdims=True)
    std = np.maximum(signals.std(axis=1, keepdims=True), 1e-6)
    return ((signals - mean) / std).astype(np.float32)


def match_length(recon, target_len):
    if recon.shape[-1] == target_len:
        return recon
    return torch.nn.functional.interpolate(
        recon.unsqueeze(1), size=target_len, mode="linear", align_corners=False
    ).squeeze(1)


def train_ae(signals, payload, ckpt_path):
    signals = standardize_rows(signals)
    n_filters = int(payload.get("nFilters", 20))
    epochs = int(payload.get("epochs", 40))
    lr = float(payload.get("learningRate", 1e-4))
    batch_size = max(1, min(int(payload.get("batchSize", 4)), len(signals)))
    model = AETrainer(n_filters, lr, batch_size, signals)
    trainer = pl.Trainer(
        logger=False,
        max_epochs=epochs,
        accelerator="cpu",
        enable_checkpointing=False,
        enable_progress_bar=False,
        enable_model_summary=False,
    )
    trainer.fit(model)
    model.eval()
    with torch.no_grad():
        x = torch.from_numpy(signals).float()
        recon, _ = model.model(x)
        recon = match_length(recon, x.shape[-1])
        mse_scores = torch.mean((recon - x) ** 2, dim=1).numpy()
    threshold, mean_dist, std_dist = threshold_from_scores(mse_scores.tolist())
    save_checkpoint(
        {
            "state_dict": model.model.state_dict(),
            "n_filters": n_filters,
            "modelType": "AE",
            "fftWindow": normalize_window(payload.get("fftWindow")),
        },
        ckpt_path,
    )
    return threshold, mean_dist, std_dist, None


def train_cnn(signals, payload, ckpt_path, proto_path):
    n_filters = int(payload.get("nFilters", 20))
    epochs = int(payload.get("epochs", 50))
    lr = float(payload.get("learningRate", 5.0e-05))
    n_support = int(payload.get("nSupport", 5))
    n_query = int(payload.get("nQuery", 8))
    required = n_support + n_query
    if len(signals) < required:
        repeat_count = (required // len(signals)) + 1
        signals = np.tile(signals, (repeat_count, 1))
    model = BaseTrainer(
        n_filters=n_filters,
        n_support=n_support,
        n_query=n_query,
        n=7,
        m=6,
        lr=lr,
        normal_signals=signals,
    )
    trainer = pl.Trainer(
        logger=False,
        max_epochs=epochs,
        accelerator="cpu",
        devices=1,
        enable_checkpointing=False,
        enable_progress_bar=False,
        enable_model_summary=False,
    )
    trainer.fit(model)
    model.eval()
    with torch.no_grad():
        emb = model.model(torch.from_numpy(signals).float())
        prototype = emb.mean(0).detach().cpu()
        if prototype.ndim == 1:
            prototype = prototype.unsqueeze(0)
        dist = torch.norm(emb.cpu() - prototype, dim=1).numpy()
    threshold, mean_dist, std_dist = threshold_from_scores(dist.tolist())
    save_model_pair(
        {
            "state_dict": model.state_dict(),
            "n_filters": n_filters,
            "location": payload.get("location"),
            "axis": payload.get("axis"),
            "modelType": "CNN",
            "fftWindow": normalize_window(payload.get("fftWindow")),
        },
        ckpt_path,
        prototype.numpy(),
        proto_path,
    )
    return threshold, mean_dist, std_dist, proto_path


# HOKO 기준값은 학습에 쓰지 않은 검증 데이터 점수로 정한다(초음파 기준값과 같은 방식).
HOKO_MIN_SAMPLES = 3
HOKO_SPLIT_SEED = 42


def split_train_val(count):
    n_val = max(1, min(50, max(4, int(round(count * 0.2))), count // 2, count - 2))
    order = np.random.RandomState(HOKO_SPLIT_SEED).permutation(count)
    return order[n_val:], order[:n_val]


def train_hoko(signals, payload, ckpt_path, proto_path):
    from .model_vibe_hoko import VERSION, HokoAnomaly

    # 행별 표준화를 하지 않는다(진폭 변화도 이상으로 잡기 위해). 스케일은 학습 데이터로 한 번 정해 ckpt 에 저장한다.
    if len(signals) < HOKO_MIN_SAMPLES:
        raise ValueError("HOKO 기준값을 정하려면 정상 데이터가 최소 %d건 필요합니다. (현재 %d건)" % (HOKO_MIN_SAMPLES, len(signals)))
    epochs = int(payload.get("epochs", 20))
    lr = float(payload.get("learningRate", 1e-4))
    batch_size = max(1, min(int(payload.get("batchSize") or 4), len(signals)))
    torch.manual_seed(HOKO_SPLIT_SEED)
    model = HokoAnomaly()
    with torch.no_grad():
        envelopes = torch.cat([model.envelopes(torch.from_numpy(signals[start:start + 16]))
                               for start in range(0, len(signals), 16)])
    train_idx, val_idx = split_train_val(len(signals))
    train_env = envelopes[torch.from_numpy(train_idx)]
    val_env = envelopes[torch.from_numpy(val_idx)]
    model.scale.fill_(float(train_env.square().mean(dim=(1, 2)).sqrt().median().clamp_min(1e-6)))

    optimizer = torch.optim.AdamW(model.parameters(), lr=lr)
    model.train()
    for _epoch in range(max(1, epochs)):
        order = torch.randperm(len(train_env))
        for start in range(0, len(train_env), batch_size):
            optimizer.zero_grad()
            loss = model.forecast_loss(train_env[order[start:start + batch_size]])
            loss.backward()
            optimizer.step()
    model.eval()
    with torch.no_grad():
        base = torch.cat([model.representation(train_env[start:start + 16]) for start in range(0, len(train_env), 16)])
        model.base_mean.copy_(base.mean(0))
        model.base_std.copy_(base.std(0, unbiased=False) + 1e-6)
        val_scores = torch.cat([model.score(val_env[start:start + 16]) for start in range(0, len(val_env), 16)]).numpy()
    if not np.all(np.isfinite(val_scores)):
        raise ValueError("HOKO 검증 점수에 NaN/Inf 가 있습니다. 학습 데이터를 확인해 주세요.")
    threshold = float(max(np.percentile(val_scores, 99.9) * 1.3, np.max(val_scores) * 1.3,
                          np.mean(val_scores) + 6.0 * np.std(val_scores)))
    save_model_pair({"state_dict": model.state_dict(), "modelType": "HOKO", "hokoVersion": VERSION}, ckpt_path,
                    model.base_mean.detach().cpu().numpy(), proto_path)
    return threshold, float(np.mean(val_scores)), float(np.std(val_scores)), proto_path


def main():
    args = parse_args()
    if not args.stdin:
        raise ValueError("This script requires --stdin JSON input.")

    while True:
        line = sys.stdin.readline()
        if not line:
            break
        try:
            payload = json.loads(line)
            model_type = str(payload.get("modelType", "")).upper()
            if model_type not in ("CNN", "AE", "HOKO"):
                raise ValueError("modelType은 CNN, AE, HOKO 입니다.")

            save_url = payload.get("saveUrl")
            file_prefix = payload.get("filePrefix")
            if not save_url or not file_prefix:
                raise ValueError("saveUrl과 filePrefix가 필요합니다.")
            os.makedirs(save_url, exist_ok=True)

            signals = parse_signals(payload.get("sensorData") or [])
            if model_type in ("CNN", "AE"):
                payload["fftWindow"] = normalize_window(payload.get("fftWindow"))
                signals = fft_magnitudes(signals, payload["fftWindow"])
            ckpt_path = os.path.join(save_url, file_prefix + ".ckpt")
            proto_path = os.path.join(save_url, file_prefix + "_prototype.npy")

            if model_type == "AE":
                threshold, mean_dist, std_dist, proto_path = train_ae(signals, payload, ckpt_path)
            elif model_type == "HOKO":
                threshold, mean_dist, std_dist, proto_path = train_hoko(signals, payload, ckpt_path, proto_path)
            else:
                threshold, mean_dist, std_dist, proto_path = train_cnn(signals, payload, ckpt_path, proto_path)

            emit({
                "ok": True,
                "modelType": model_type,
                "modelPath": ckpt_path,
                "protoPath": proto_path,
                "threshold": threshold,
                "meanDist": mean_dist,
                "stdDist": std_dist,
                "sampleCnt": int(len(signals)),
            })
        except Exception as exc:
            emit({"ok": False, "error": str(exc)})


if __name__ == "__main__":
    main()
