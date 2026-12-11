from unittest import mock

import pytest

torch = pytest.importorskip("torch")

from invesalius.segmentation.deep_learning.totalseg.inference import (  # noqa: E402
    select_torch_device,
)


def _select(device_id, use_gpu, cuda=False, mps=False):
    with (
        mock.patch("torch.cuda.is_available", return_value=cuda),
        mock.patch("torch.backends.mps.is_available", return_value=mps),
    ):
        return select_torch_device(device_id, use_gpu)


def test_cpu_when_gpu_not_requested():
    assert _select("cuda:0", use_gpu=False, cuda=True) == torch.device("cpu")


def test_cuda_when_available():
    assert _select("cuda:1", use_gpu=True, cuda=True) == torch.device("cuda:1")


def test_mps_when_available():
    assert _select("mps", use_gpu=True, mps=True) == torch.device("mps")


def test_falls_back_to_cpu_when_requested_gpu_missing():
    assert _select("cuda:0", use_gpu=True, cuda=False) == torch.device("cpu")
    assert _select("mps", use_gpu=True, mps=False) == torch.device("cpu")
