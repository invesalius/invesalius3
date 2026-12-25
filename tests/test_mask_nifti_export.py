from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import nibabel as nib
import numpy as np

import invesalius.control as control

# Mask matrix values used by the slice editor:
#   0   outside the threshold
#   1   erased with the brush
#   254 drawn with the brush
#   255 inside the threshold
ERASED = 1
DRAWN = 254
THRESHOLDED = 255


def make_mask_matrix() -> np.ndarray:
    # Shape is (Z + 1, Y + 1, X + 1): index 0 on each axis is padding.
    matrix = np.zeros((3, 4, 5), dtype=np.uint8)
    voxels = matrix[1:, 1:, 1:]
    voxels[:] = THRESHOLDED
    voxels[:, :, 0] = ERASED
    voxels[:, :, 1] = DRAWN
    voxels[:, :, 2] = 0
    return matrix


def export_mask(matrix: np.ndarray, path: Path) -> MagicMock:
    mask = SimpleNamespace(matrix=matrix, name="mask")
    fake_controller = SimpleNamespace(
        Slice=SimpleNamespace(
            spacing=(1.0, 1.0, 1.0),
            # The test matrix is already fully thresholded.
            do_threshold_to_all_slices=lambda mask: None,
        )
    )
    project = MagicMock()
    project.GetMask.return_value = mask

    with (
        patch.object(control.dialogs, "MaskProgressDialog") as progress,
        patch.object(control.dialogs, "ErrorMessageBox") as error_box,
        patch.object(control.prj, "Project", return_value=project),
    ):
        progress.return_value.Update.return_value = True
        progress.return_value.WasCancelled.return_value = False
        control.Controller.OnExportMaskNifti(fake_controller, [0], str(path))

    return error_box


def test_export_mask_nifti_excludes_erased_voxels(tmp_path: Path) -> None:
    matrix = make_mask_matrix()
    path = tmp_path / "mask.nii.gz"

    error_box = export_mask(matrix, path)

    error_box.assert_not_called()
    exported = np.asarray(nib.load(path).dataobj)
    # Same axis transform the exporter applies to go from InVesalius to NIfTI layout.
    expected = np.swapaxes(np.fliplr(matrix[1:, 1:, 1:] > 127), 0, 2) * 255
    np.testing.assert_array_equal(exported, expected)
