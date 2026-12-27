"""
TotalSegmentator must see every image in RAS+ and the masks must land back on the right voxels.
The model is replaced by a fake one, so no weights are needed.
"""

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import invesalius.data.voxel_orientation as vo
from invesalius.segmentation.deep_learning.totalseg import inference, weights
from invesalius.segmentation.deep_learning.totalseg.segment_process import TotalSegProcess

KIDNEY_RIGHT, KIDNEY_LEFT = 2, 3
RAS_ZYX = np.random.default_rng(0).integers(0, 1000, (5, 6, 8)).astype(np.int16)
SPACING_ZYX = (3.0, 2.0, 1.0)


def run(monkeypatch, tmp_path: Path, axcodes: str):
    """Segment RAS_ZYX stored in the orientation given by axcodes."""
    seen = SimpleNamespace()

    def fake_run(volume, spacing, *args, **kwargs):
        # Like the real models: the high X half is the right side of the patient
        seen.volume, seen.spacing = volume, spacing
        labels = np.full(volume.shape, KIDNEY_LEFT, np.uint8)
        labels[:, :, volume.shape[2] // 2 :] = KIDNEY_RIGHT
        return labels

    sidecar = tmp_path / "sidecar.json"
    sidecar.write_text(json.dumps({"modality": "CT"}))
    monkeypatch.setattr(weights, "get_sidecar_path", lambda *a, **k: str(sidecar))
    monkeypatch.setattr(weights, "get_model_path", lambda *a, **k: "")
    monkeypatch.setattr(inference, "load_model", lambda *a, **k: {"type": "fake"})
    monkeypatch.setattr(inference, "run", fake_run)

    image = np.ascontiguousarray(vo.reorient(RAS_ZYX, vo.RAS_ZYX_AXCODES, axcodes))
    spacing_zyx = vo.reorient_spacing(SPACING_ZYX, vo.RAS_ZYX_AXCODES, axcodes)
    process = TotalSegProcess(
        image, True, "jit", "cpu", False, "ct_total_3mm", spacing_zyx[::-1], axcodes=axcodes
    )
    process._run_segmentation()
    labels = np.array(
        np.memmap(process._prob_array_filename, dtype=np.float32, shape=image.shape, mode="r")
    )
    return seen, labels


# DICOM axial and coronal, DICOM sagittal and NIfTI, and some the user can get with
# Flip and Swap axes
@pytest.mark.parametrize("axcodes", ["SAL", "SPR", "SAR", "SPL", "IAL", "ASL", "LPS", "PRI"])
def test_sides_are_right_for_every_orientation(monkeypatch, tmp_path, axcodes):
    seen, labels = run(monkeypatch, tmp_path, axcodes)
    np.testing.assert_array_equal(seen.volume, RAS_ZYX)
    assert seen.volume.dtype == np.float32
    assert tuple(seen.spacing) == SPACING_ZYX

    labels_ras = vo.reorient(labels, axcodes, vo.RAS_ZYX_AXCODES)
    assert (labels_ras[:, :, :4] == KIDNEY_LEFT).all()
    assert (labels_ras[:, :, 4:] == KIDNEY_RIGHT).all()


def test_axial_dicom_is_unchanged(monkeypatch, tmp_path):
    # This one was already right: X was flipped for every image
    seen, labels = run(monkeypatch, tmp_path, "SAL")
    image = np.ascontiguousarray(vo.reorient(RAS_ZYX, vo.RAS_ZYX_AXCODES, "SAL"))
    np.testing.assert_array_equal(seen.volume, image[:, :, ::-1])
    assert (labels[:, :, 4:] == KIDNEY_LEFT).all()


def test_orientation_is_required():
    with pytest.raises(TypeError, match="axcodes"):
        TotalSegProcess(RAS_ZYX, True, "jit", "cpu", False, "ct_total_3mm", (1, 1, 1))
