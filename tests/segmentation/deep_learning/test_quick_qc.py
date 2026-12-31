import nibabel as nib
import numpy as np
import pytest

from invesalius.segmentation.deep_learning.fastsurfer_subpart import quick_qc

LEFT_VENTRICLE = quick_qc.VENT_LABELS["Left-Lateral-Ventricle"]
OTHER_LABEL = 2  # Left cerebral white matter: neither background nor ventricle


@pytest.fixture
def exposed_ventricle():
    """A single ventricle voxel surrounded by background."""
    seg = np.zeros((5, 5, 5), dtype=np.int16)
    seg[2, 2, 2] = LEFT_VENTRICLE
    return seg


@pytest.fixture
def enclosed_ventricle():
    """A single ventricle voxel surrounded by other tissue, inside background."""
    seg = np.zeros((7, 7, 7), dtype=np.int16)
    seg[2:5, 2:5, 2:5] = OTHER_LABEL
    seg[3, 3, 3] = LEFT_VENTRICLE
    return seg


def test_check_volume_fails_for_empty_segmentation():
    assert not quick_qc.check_volume(np.zeros((4, 4, 4), dtype=np.int16), voxvol=1.0)


# 8 voxels, so the total volume in liters is 8 * voxvol / 1e6.
@pytest.mark.parametrize(
    "voxvol, expected",
    [
        (62_500.0, False),  # 0.5 L, below
        (93_750.0, True),  # 0.75 L, equal
        (125_000.0, True),  # 1.0 L, above
    ],
)
def test_check_volume_threshold(voxvol, expected):
    seg = np.ones((2, 2, 2), dtype=np.int16)

    assert quick_qc.check_volume(seg, voxvol=voxvol, thres=0.75) is expected


def test_check_volume_default_threshold():
    seg = np.ones((10, 10, 10), dtype=np.int16)

    assert not quick_qc.check_volume(seg, voxvol=690.0)
    assert quick_qc.check_volume(seg, voxvol=710.0)


def test_check_volume_counts_voxels_not_label_values():
    seg = np.zeros((2, 2, 2), dtype=np.int16)
    seg[0, 0, 0] = 2035

    # One voxel of 0.1 L. Summing the label values would pass the threshold.
    assert not quick_qc.check_volume(seg, voxvol=100_000.0)


@pytest.mark.parametrize("label", quick_qc.VENT_LABELS.values())
def test_intersection_mask_is_background_around_region(label):
    seg = np.zeros((5, 5, 5), dtype=np.int16)
    seg[2, 2, 2] = label

    # The region is dilated by its 6 face neighbours; the region itself is excluded.
    expected = np.zeros_like(seg)
    for neighbour in [(1, 2, 2), (3, 2, 2), (2, 1, 2), (2, 3, 2), (2, 2, 1), (2, 2, 3)]:
        expected[neighbour] = 1

    np.testing.assert_array_equal(quick_qc.get_region_bg_intersection_mask(seg), expected)


def test_intersection_mask_is_empty_for_enclosed_region(enclosed_ventricle):
    assert not quick_qc.get_region_bg_intersection_mask(enclosed_ventricle).any()


def test_intersection_mask_is_empty_without_region():
    seg = np.zeros((5, 5, 5), dtype=np.int16)
    seg[2, 2, 2] = OTHER_LABEL

    assert not quick_qc.get_region_bg_intersection_mask(seg).any()


def test_intersection_mask_custom_labels():
    seg = np.full((3, 3, 3), 9, dtype=np.int16)
    seg[1, 1, 1] = 7
    seg[0, 1, 1] = 0  # Not the background here

    mask = quick_qc.get_region_bg_intersection_mask(seg, region_labels={"region": 7}, bg_label=9)

    assert mask.sum() == 5
    assert mask[0, 1, 1] == 0


def test_intersection_mask_does_not_modify_input(exposed_ventricle):
    original = exposed_ventricle.copy()

    quick_qc.get_region_bg_intersection_mask(exposed_ventricle)

    np.testing.assert_array_equal(exposed_ventricle, original)


@pytest.mark.parametrize("voxvol", [1.0, 0.5])
def test_ventricle_bg_intersection_volume_scales_with_voxel(exposed_ventricle, voxvol):
    volume = quick_qc.get_ventricle_bg_intersection_volume(exposed_ventricle, voxvol)

    assert volume == pytest.approx(6 * voxvol)


@pytest.mark.parametrize("threshold, passed", [(0.05, True), (0.5, False)])
def test_run_quick_qc_report(exposed_ventricle, threshold, passed):
    results = quick_qc.run_quick_qc(
        exposed_ventricle, voxel_volume=100_000.0, volume_threshold=threshold
    )

    assert results == {
        "volume_check_passed": passed,
        "total_volume_liters": pytest.approx(0.1),
        "ventricle_bg_intersection_volume_mm3": pytest.approx(600_000.0),
        "overall_passed": passed,
    }


def test_run_quick_qc_from_file_uses_header_voxel_size(tmp_path, exposed_ventricle):
    path = tmp_path / "seg.nii.gz"
    nib.save(nib.Nifti1Image(exposed_ventricle, np.diag([2.0, 3.0, 4.0, 1.0])), path)

    results = quick_qc.run_quick_qc_from_file(str(path), volume_threshold=1e-6)

    assert results["overall_passed"]
    assert results["total_volume_liters"] == pytest.approx(24 / 1_000_000)
    assert results["ventricle_bg_intersection_volume_mm3"] == pytest.approx(6 * 24)
