"""Image landmark side checks use image-to-RAS, never rendering coordinates."""

import sys
from types import SimpleNamespace

import numpy as np
import pytest
from scipy.spatial.transform import Rotation

from invesalius.navigation.fiducial_sides import EarCheck, check_image_ears, ear_order

# The entire head lies on one side of the scanner origin in this example.
RAS = np.array([[40.0, -47.0, 12.0], [200.0, -47.0, 12.0], [120.0, 50.0, 13.0]])


@pytest.mark.parametrize("axis", [None, 0, 1, 2])
@pytest.mark.parametrize("angles", [[0, 0, 0], [20, -15, 130], [90, 0, 90]])
@pytest.mark.parametrize("swapped", [False, True])
def test_patient_side_is_invariant_to_image_axes_origin_and_spacing(axis, angles, swapped):
    affine = np.eye(4)
    affine[:3, :3] = Rotation.from_euler("xyz", angles, degrees=True).as_matrix() @ np.diag(
        [0.7, 1.3, 2.0]
    )
    if axis is not None:
        affine[:3, axis] *= -1
    affine[:3, 3] = [165, -92, 133]
    image = (RAS - affine[:3, 3]) @ np.linalg.inv(affine[:3, :3]).T
    if swapped:
        image = image[[1, 0, 2]]
    before = image.copy()
    expected = EarCheck.REVERSED if swapped else EarCheck.CONSISTENT
    assert ear_order(image, affine) == expected
    np.testing.assert_array_equal(image, before)
    image[2] = np.nan
    assert ear_order(image, affine) == expected


@pytest.mark.parametrize("index", [0, 1])
def test_collect_in_either_order_and_unset_an_ear(index):
    points = RAS.copy()
    points[index] = np.nan
    assert check_image_ears(points) == EarCheck.PENDING
    points[index] = RAS[index]
    assert ear_order(points, np.eye(4)) == EarCheck.CONSISTENT
    points[1 - index] = np.nan
    assert ear_order(points, np.eye(4)) == EarCheck.PENDING


@pytest.mark.parametrize(
    "invalid",
    [None, np.zeros((4, 4)), np.full((4, 4), np.nan), np.eye(3), np.diag([1, 1e-8, 1, 1])],
)
def test_bad_affine_never_reports_sides_verified(invalid):
    assert ear_order(RAS, invalid) == EarCheck.NO_ORIENTATION


def test_ambiguous_head_pose_and_inconsistent_geometry():
    for angle in (85, 95, 180):
        tilted = Rotation.from_euler("z", angle, degrees=True).apply(RAS)
        assert ear_order(tilted, np.eye(4)) == EarCheck.AMBIGUOUS
    assert ear_order(RAS[[0, 0, 2]], np.eye(4)) == EarCheck.PLACEMENT
    assert ear_order(RAS[[0, 2, 1]], np.eye(4)) == EarCheck.AMBIGUOUS
    both_on_left = RAS.copy()
    both_on_left[1, 0] = 77
    assert ear_order(both_on_left, np.eye(4)) == EarCheck.PLACEMENT
    # Turning the head can bring the nasion beyond one ear's raw scanner X.
    tilted = Rotation.from_euler("z", 48, degrees=True).apply(RAS)
    assert tilted[2, 0] < tilted[0, 0]
    assert ear_order(tilted, np.eye(4)) == EarCheck.CONSISTENT


def test_project_affine_is_refreshed_and_image_y_is_not_flipped_twice(monkeypatch):
    affine = np.diag([1.0, -1.0, 1.0, 1.0])
    eeg = SimpleNamespace(EEGMontage=SimpleNamespace(_image_to_scanner_ras_matrix=lambda: affine))
    monkeypatch.setitem(sys.modules, "invesalius.data.eeg", eeg)
    image = RAS * [1, -1, 1]
    assert check_image_ears(image) == EarCheck.CONSISTENT
    affine[0, 0] = -1
    assert check_image_ears(image) == EarCheck.REVERSED

    def missing():
        raise ValueError("no scanner transform")

    eeg.EEGMontage._image_to_scanner_ras_matrix = missing
    assert check_image_ears(image) == EarCheck.NO_ORIENTATION


def test_project_voxel_to_ras_conversion(monkeypatch):
    from invesalius.data import imagedata_utils

    image = SimpleNamespace(affine=np.eye(4), matrix=np.empty((1, 240, 1)), spacing=(1, 1, 1))
    monkeypatch.setattr(imagedata_utils.sl, "Slice", lambda: image)
    points = np.array([[35, 120, 90], [185, 120, 90], [110, 30, 95]])
    assert check_image_ears(points) == EarCheck.CONSISTENT
    image.affine[0, 0] = -1
    assert check_image_ears(points) == EarCheck.REVERSED
    image.affine = None
    assert check_image_ears(points) == EarCheck.NO_ORIENTATION
