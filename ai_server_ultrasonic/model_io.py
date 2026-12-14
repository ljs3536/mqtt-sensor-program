"""
모델 파일(.ckpt, _prototype.npy) 저장·불러오기 공용 함수. (2026-12-10 LDMS python_env/ldt_ssad/model_io.py에서 가져옴)

예전에는 학습 결과를 최종 파일에 바로 덮어썼다(torch.save(obj, ckpt_path)).
그래서 다음 경우에 파일이 깨지거나 짝이 맞지 않는 모델로 추론했다.
  - 저장하는 도중에 다른 워커(실시간 추론)가 같은 파일을 읽는 경우
  - 저장하는 도중에 학습 워커가 타임아웃으로 강제 종료되는 경우
  - ckpt 는 새것인데 prototype 은 아직 예전 것(또는 기본 모델 것)인 경우

여기서는
  1) 같은 폴더의 임시 파일에 끝까지 쓰고 디스크에 반영(fsync)한 뒤
     os.replace 로 한 번에 바꿔치기한다. 읽는 쪽은 예전 파일이나 새 파일
     둘 중 하나만 보게 되고, 쓰다 만 파일은 보지 않는다.
  2) prototype 을 ckpt 안에도 같이 넣는다("prototype" 키). 추론 쪽은 ckpt 안의
     prototype 을 먼저 쓰므로 ckpt 와 prototype 이 항상 같은 학습 결과로 짝이 맞는다.
     _prototype.npy 파일도 예전처럼 계속 만든다(진단모델 DB 의 PROTO_PATH, 예전 버전 호환).
     예전에 만든 ckpt(안에 prototype 없음)는 지금처럼 .npy 파일에서 읽는다.
     파일은 prototype → ckpt 순으로 바꾼다. 추론 쪽은 ckpt 가 있어야 센서별 모델을
     쓰므로, 처음 만들어질 때 prototype 없이 ckpt 만 보이는 순간이 없다.
  3) 추론 쪽은 센서별 ckpt·prototype 이 둘 다 있을 때만 센서별 모델을 쓰고,
     아니면 기본 모델 짝을 쓴다(서로 다른 모델의 파일을 섞지 않는다).
  4) 읽기 실패 시 잠깐 기다렸다가 한 번 더 읽는다(Windows 에서 바꿔치기와
     읽기가 겹치는 경우 대비).
"""
import os
import tempfile
import time

import numpy as np
import torch

_REPLACE_RETRY = 10
_REPLACE_WAIT_SEC = 0.1
_LOAD_RETRY = 2
_LOAD_WAIT_SEC = 0.3


def _write_temp(target_path, writer):
    """target_path 와 같은 폴더에 임시 파일을 만들어 writer(file) 로 쓰고 경로를 돌려준다."""
    directory = os.path.dirname(os.path.abspath(target_path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        dir=directory, prefix="." + os.path.basename(target_path) + ".", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "wb") as f:
            writer(f)
            f.flush()
            os.fsync(f.fileno())
        # Linux에서 tempfile.mkstemp()는 0600으로 생성되므로, non-root 웹/운영자도 읽고 백업할 수 있게 0644로 맞춘다.
        try:
            os.chmod(tmp_path, 0o644)
        except OSError:
            pass
    except BaseException:
        _remove_quietly(tmp_path)
        raise
    return tmp_path


def _replace(tmp_path, target_path):
    """임시 파일을 대상 파일로 바꿔치기한다. Windows 에서 다른 프로세스가 읽는 중이면 잠깐 기다렸다 다시 시도."""
    for attempt in range(_REPLACE_RETRY):
        try:
            os.replace(tmp_path, target_path)
            return
        except PermissionError:
            if attempt == _REPLACE_RETRY - 1:
                _remove_quietly(tmp_path)
                raise
            time.sleep(_REPLACE_WAIT_SEC)


def _remove_quietly(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _torch_writer(obj):
    return lambda f: torch.save(obj, f)


def _numpy_writer(arr):
    # 파일 객체에 쓰면 np.save 가 확장자(.npy)를 붙이지 않는다.
    return lambda f: np.save(f, arr)


def save_checkpoint(obj, ckpt_path):
    """ckpt 하나만 저장(AE 모델처럼 prototype 이 없는 경우)."""
    tmp = _write_temp(ckpt_path, _torch_writer(obj))
    _replace(tmp, ckpt_path)


def save_model_pair(ckpt_obj, ckpt_path, proto_arr, proto_path):
    """ckpt 와 prototype 을 짝으로 저장한다. 둘 다 임시 파일에 쓴 뒤 prototype → ckpt 순으로 바꾼다."""
    proto_arr = np.asarray(proto_arr, dtype=np.float32)
    if isinstance(ckpt_obj, dict):
        ckpt_obj = dict(ckpt_obj)
        ckpt_obj["prototype"] = torch.from_numpy(proto_arr.copy())
    tmp_ckpt = _write_temp(ckpt_path, _torch_writer(ckpt_obj))
    try:
        tmp_proto = _write_temp(proto_path, _numpy_writer(proto_arr))
    except BaseException:
        _remove_quietly(tmp_ckpt)
        raise
    try:
        _replace(tmp_proto, proto_path)
    except BaseException:
        _remove_quietly(tmp_ckpt)
        raise
    _replace(tmp_ckpt, ckpt_path)


def resolve_model_pair(ckpt_path, proto_path, default_ckpt_path, default_proto_path):
    """
    센서별 ckpt·prototype 이 둘 다 있으면 그 짝을, 아니면 기본 모델 짝을 돌려준다.
    예전처럼 센서별 ckpt + 기본 prototype 처럼 섞어 쓰지 않는다.
    """
    if os.path.exists(ckpt_path) and os.path.exists(proto_path):
        return ckpt_path, proto_path
    if os.path.exists(default_ckpt_path) and os.path.exists(default_proto_path):
        return default_ckpt_path, default_proto_path
    if os.path.exists(ckpt_path) or os.path.exists(proto_path):
        raise FileNotFoundError(
            f"모델 파일 짝이 맞지 않습니다(ckpt={os.path.exists(ckpt_path)}, "
            f"prototype={os.path.exists(proto_path)}): {ckpt_path}"
        )
    raise FileNotFoundError(f"Checkpoint not found: {ckpt_path}")


def _load_with_retry(loader, path):
    last_exc = None
    for attempt in range(_LOAD_RETRY):
        try:
            return loader(path)
        except FileNotFoundError:
            raise
        except Exception as exc:  # 바꿔치기와 겹쳐 읽기에 실패한 경우 한 번 더 시도
            last_exc = exc
            if attempt < _LOAD_RETRY - 1:
                time.sleep(_LOAD_WAIT_SEC)
    raise RuntimeError(f"모델 파일을 읽지 못했습니다({os.path.basename(path)}): {last_exc}")


def load_checkpoint(ckpt_path):
    return _load_with_retry(lambda p: torch.load(p, map_location="cpu"), ckpt_path)


def load_prototype(proto_path, bundle=None):
    """ckpt(bundle) 안에 prototype 이 있으면 그것을, 없으면(예전 모델) .npy 파일을 읽는다."""
    if isinstance(bundle, dict) and isinstance(bundle.get("prototype"), torch.Tensor):
        return bundle["prototype"].detach().cpu().numpy()
    return _load_with_retry(np.load, proto_path)
