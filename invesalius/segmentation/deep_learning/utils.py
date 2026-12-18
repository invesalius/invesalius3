import logging

logger = logging.getLogger(__name__)

MPS_LABEL = "Apple GPU (MPS)"


def _mps_can_run_models(torch) -> bool:
    """Check whether the installed torch can run InVesalius' models on MPS.

    Older torch builds (< 2.9) report MPS as available but lack ops the models
    need (max_pool3d, conv_transpose3d, max_unpool2d), so the segmentation would
    fail halfway through. Running a tiny probe is more reliable than comparing
    version numbers.
    """
    try:
        if not torch.backends.mps.is_available():
            return False
        F = torch.nn.functional
        x = torch.zeros((1, 1, 4, 4, 4), device="mps")
        F.max_pool3d(x, kernel_size=2, stride=2)
        F.conv_transpose3d(x, torch.zeros((1, 1, 2, 2, 2), device="mps"), stride=2)
        pooled, indices = F.max_pool2d(x[:, :, 0], kernel_size=2, stride=2, return_indices=True)
        F.max_unpool2d(pooled, indices, kernel_size=2, stride=2)
        torch.mps.synchronize()
        return True
    except Exception as e:
        logger.info(f"MPS is available but cannot run the segmentation models: {e}")
        return False


def get_torch_devices():
    TORCH_DEVICES = {}

    try:
        import torch

        HAS_TORCH = True
    except ImportError:
        HAS_TORCH = False

    if HAS_TORCH:
        TORCH_DEVICES = {}
        if torch.cuda.is_available():
            count = torch.cuda.device_count()
            for i in range(count):
                name = torch.cuda.get_device_name(i)
                device_id = f"cuda:{i}"
                # Disambiguate when several GPUs exist (also covers identical models)
                label = f"{name} ({device_id})" if count > 1 else name
                TORCH_DEVICES[label] = device_id
        TORCH_DEVICES["CPU"] = "cpu"
        # Listed after CPU so CPU stays the default choice on Apple Silicon.
        if _mps_can_run_models(torch):
            TORCH_DEVICES[MPS_LABEL] = "mps"

    return TORCH_DEVICES
