import nibabel as nib
import numpy as np
import pytest

from invesalius.data.fmri import FMRISeries, display_frame, structural_grid
from invesalius.data.time_series import Playback


def test_lazy_playback(tmp_path):
    data = np.arange(120, dtype=np.int16).reshape(3, 4, 5, 2)
    image = nib.Nifti1Image(data, np.eye(4))
    image.header.set_xyzt_units("mm", "msec")
    image.header.set_zooms((1, 1, 1, 1500))
    image.header["toffset"] = 250
    path = tmp_path / "bold.nii.gz"
    nib.save(image, path)
    series = FMRISeries(nib.load(path))
    player = Playback(series.axis)
    player.seek(1)
    assert player.time == pytest.approx(1.75)
    frame = series.overlay(player.index, (5, 4, 3), np.eye(4))
    np.testing.assert_array_equal(frame, data[..., 1].T[:, ::-1])
    assert not series.image.in_memory
    with pytest.raises(IndexError):
        series.read_frame(2)


def test_landmark_in_structural_grid():
    data = np.zeros((6, 8, 10), dtype=np.float32)
    data[3, 2, 4] = -7
    series = FMRISeries(nib.Nifti1Image(data, np.eye(4)))
    inverse = np.eye(4)
    inverse[0, 3] = -1
    grid = structural_grid(inverse, (2, 1, 2))
    frame = series.overlay(0, (5, 8, 3), grid)
    assert frame[2, 5, 1] == -7
    transform = np.eye(4)
    transform[1, 3] = 1
    assert series.overlay(0, frame.shape, grid, transform)[2, 4, 1] == -7


def test_same_shape_different_orientation():
    data = np.arange(24, dtype=np.float32).reshape(2, 3, 4)
    affine = np.diag([-1, 1, 1, 1])
    affine[0, 3] = 1
    series = FMRISeries(nib.Nifti1Image(data, affine))
    frame = series.overlay(0, (4, 3, 2), np.eye(4))
    np.testing.assert_array_equal(frame, data[::-1].T[:, ::-1])


def test_reject_invalid_geometry_and_missing_time_units():
    with pytest.raises(ValueError):
        structural_grid(np.zeros((4, 4)), (1, 1, 1))
    with pytest.raises(ValueError):
        FMRISeries(nib.Nifti1Image(np.zeros((2, 2, 2, 2)), np.eye(4)))
    series = FMRISeries(nib.Nifti1Image(np.zeros((2, 2, 2)), np.eye(4)))
    grid = np.eye(4)
    grid[0, 3] = 10
    with pytest.raises(ValueError):
        series.overlay(0, (2, 2, 2), grid)


def test_fixed_scale_and_transparency():
    blank, limits = display_frame(np.zeros(4))
    assert limits is None and not blank.any()
    frame, limits = display_frame(np.array([-2, 0, np.nan, 2]))
    np.testing.assert_array_equal(frame, [1, 0, 0, 255])
    second, _ = display_frame(np.array([1, 2, 4]), limits)
    np.testing.assert_array_equal(second, [191, 255, 255])
