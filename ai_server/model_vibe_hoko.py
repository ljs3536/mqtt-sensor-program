"""수신 진동 파형(RAW)에 맞춘 HOKO 이상탐지 (원 HOKO 저장소 어댑터 방식).

내륜/외륜/볼 분류는 하지 않는다. 정상 파형만으로 "다음 구간 예측"을 학습하고(라벨 불필요),
학습된 동역학 상태(state_base 56차원)가 정상 분포에서 얼마나 벗어났는지로 이상을 판정한다.

파형 → 관측 변환 (원 저장소 hust_uniform_envelopes / coordinate_paths_and_state 와 같은 흐름)
  1) DC 제거 후 rfft, 주파수 축을 32개 균등 대역으로 나눠 대역별 포락선(analytic envelope)을 구한다.
  2) 포락선을 256 좌표로 평균 축소 → [32 대역, 256 좌표]
  3) 학습 데이터에서 정한 고정 스케일로 나눈다(행별 표준화를 하지 않으므로 진폭 변화가 살아 있다).
  4) 대역 혼합(mixer) → log1p → 수준(level)/퍼짐(spread) 상태 + 중심화한 경로
  5) 경로를 창(32, hop 8)으로 잘라 선택적 DFT(0.5~7.5 차수, 15개)를 취해 회전 경로를 만든다.

예전 방식(시간 조각을 대역처럼 쓰고, 인접 샘플 2개를 복소수로 묶고, 행별 표준화 후 12차원 정규화 표현)
으로 만든 ckpt 는 구조가 달라 쓸 수 없다. VERSION 이 없는 ckpt 는 재학습해야 한다.
"""

import torch
from torch import nn

from .hoko_field import BalancedSubbandAttentionMixer, DualViewKoopmanMoriField

VERSION = 2
ATOMS = 32
COORDS = 256
SAMPLES_PER_UNIT = 16
WINDOW = 32
HOP = 8
CARRIER_BANDS = 4
EMBEDDING_WIDTH = 48


class HokoAnomaly(nn.Module):
    def __init__(self):
        super().__init__()
        self.mixer = BalancedSubbandAttentionMixer(
            atom_count=ATOMS,
            band_count=CARRIER_BANDS,
            harmonics=4,
            iterations=20,
        )
        self.trunk = DualViewKoopmanMoriField(
            carrier_bands=CARRIER_BANDS,
            field_width=12,
            state_width=0,
            embedding_width=EMBEDDING_WIDTH,
            operation_count=1,
            attention_heads=4,
            temporal_layers=1,
            feedforward_width=96,
            mixture_count=4,
            minimum_query_width=0.15,
            maximum_query_width=1.5,
            hop_revolutions=HOP / SAMPLES_PER_UNIT,
            forecast_horizons=2,
        )
        modes = torch.arange(0.5, 7.5 + 0.25, 0.5)
        self.register_buffer("modes", modes)
        self.register_buffer("mode_index", torch.round(modes * WINDOW / SAMPLES_PER_UNIT).long())
        # 학습 데이터에서 정해 ckpt(state_dict)에 같이 저장되는 값
        self.register_buffer("scale", torch.ones(()))
        base_width = EMBEDDING_WIDTH + 2 * CARRIER_BANDS  # state_base = 시간 상태 48 + level/spread 8
        self.register_buffer("base_mean", torch.zeros(base_width))
        self.register_buffer("base_std", torch.ones(base_width))

    @staticmethod
    def envelopes(wave):
        """[배치, 파형] → [배치, 32 대역, 256 좌표] 대역 포락선."""
        if wave.ndim != 2:
            raise ValueError("입력은 [배치, 파형 길이] 여야 합니다.")
        length = wave.shape[-1]
        if length < COORDS * 2:
            raise ValueError("파형이 너무 짧아 HOKO 에 넣을 수 없습니다. 길이 %d (최소 %d)" % (length, COORDS * 2))
        x = wave.double()
        x = x - x.mean(dim=-1, keepdim=True)
        spec = torch.fft.rfft(x, dim=-1)
        bins = spec.shape[-1]
        edges = torch.linspace(0, bins, ATOMS + 1).long().tolist()
        mask = torch.zeros((ATOMS, length), dtype=torch.float64, device=wave.device)
        for atom, (left, right) in enumerate(zip(edges[:-1], edges[1:])):
            mask[atom, left:right] = 1.0
            mask[atom, max(left, 1):min(right, bins - 1)] = 2.0
        full = torch.zeros((x.shape[0], length), dtype=spec.dtype, device=wave.device)
        full[:, :bins] = spec
        env = torch.fft.ifft(full[:, None, :] * mask[None], dim=-1).abs()
        pooled = (length // COORDS) * COORDS
        return env[..., :pooled].reshape(x.shape[0], ATOMS, COORDS, -1).mean(-1).float()

    def _selected_dft(self, windows):
        length = windows.shape[-1]
        position = torch.arange(length, dtype=windows.dtype, device=windows.device)
        phase = 2.0 * torch.pi * self.mode_index.to(windows.dtype)[:, None] * position[None] / length
        taper = torch.hann_window(length, periodic=False, dtype=windows.dtype, device=windows.device)
        tapered = windows * taper
        norm = taper.square().sum().sqrt()
        real = torch.einsum("...n,kn->...k", tapered, torch.cos(phase)) / norm
        imag = -torch.einsum("...n,kn->...k", tapered, torch.sin(phase)) / norm
        return torch.stack((real, imag), dim=-1)

    def observation(self, envelope):
        local = torch.log1p(self.mixer((envelope / self.scale).clamp_min(0.0)))
        level = local.mean(-1)
        centered = local - level[..., None]
        spread = centered.square().mean(-1).add(1e-8).sqrt()
        state = torch.cat((level, spread), dim=-1)
        paths = self._selected_dft(centered.unfold(-1, WINDOW, HOP)).permute(0, 2, 1, 3, 4).contiguous()
        valid = torch.ones(paths.shape[:2], dtype=torch.bool, device=paths.device)
        return paths, valid, state

    def forecast_loss(self, envelope):
        paths, valid, _state = self.observation(envelope)
        return self.trunk.dynamics_loss(paths, valid, self.modes)

    def representation(self, envelope):
        """정규화 전 동역학 상태(56차원)."""
        paths, valid, state = self.observation(envelope)
        return self.trunk.state_base(paths, valid, self.modes, state)

    def score(self, envelope):
        """학습 정상 분포 기준 z 거리(차원 수로 나눈 RMS)."""
        base = self.representation(envelope)
        z = (base - self.base_mean) / self.base_std
        return torch.linalg.norm(z, dim=1) / (z.shape[1] ** 0.5)
