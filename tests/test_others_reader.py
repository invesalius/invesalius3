import json

import numpy as np
import pytest

from invesalius.reader.others_reader import guess_modality

CT = np.array([-1024, 40, 1400], dtype=np.int16)
MR = np.array([0, 300, 3000], dtype=np.int16)


@pytest.mark.parametrize(
    "filename, matrix, expected",
    [
        ("scan.nii.gz", CT, "CT"),
        ("scan.nii", CT, "CT"),
        ("scan.nii.gz", MR, "MRI"),
        ("scan.mgz", CT, "MRI"),
    ],
)
def test_modality_from_values(tmp_path, filename, matrix, expected):
    assert guess_modality(str(tmp_path / filename), matrix) == expected


@pytest.mark.parametrize(
    "modality, matrix, expected", [("CT", MR, "CT"), ("MR", CT, "MRI"), ("PT", MR, "MRI")]
)
def test_modality_from_sidecar(tmp_path, modality, matrix, expected):
    (tmp_path / "scan.json").write_text(json.dumps({"Modality": modality}))
    assert guess_modality(str(tmp_path / "scan.nii.gz"), matrix) == expected


def test_broken_sidecar_uses_values(tmp_path):
    (tmp_path / "scan.json").write_text("not json")
    assert guess_modality(str(tmp_path / "scan.nii.gz"), CT) == "CT"
