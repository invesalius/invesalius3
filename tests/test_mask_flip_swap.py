import numpy as np
import pytest

from invesalius.data.imagedata_utils import array2memmap
from invesalius.data.slice_ import Slice
from invesalius.project import Project


def make_edited_mask():
    """Open a small image and erase one voxel from its mask by hand."""
    slc = Slice()
    Project().Close()

    image = np.zeros((4, 5, 6), dtype=np.int16)
    image[1:3, 1:4, 1:5] = 300
    slc.matrix = array2memmap(image)
    slc.matrix_filename = slc.matrix.filename
    slc.spacing = (1.0, 1.0, 1.0)

    mask = slc.create_new_mask(name="Edited", threshold_range=(200, 400), show=False)
    slc.do_threshold_to_all_slices(mask)
    mask.matrix[2, 2, 2] = 1
    mask.was_edited = True
    return slc, mask


def selected_voxels(mask):
    return np.array(mask.matrix[1:, 1:, 1:]) > 127


@pytest.mark.parametrize("axis", [0, 1, 2])
def test_flip_keeps_manual_edits(axis):
    slc, mask = make_edited_mask()
    expected = np.flip(selected_voxels(mask), axis)

    slc.OnFlipVolume(axis)
    slc.do_threshold_to_all_slices(mask)

    np.testing.assert_array_equal(selected_voxels(mask), expected)


@pytest.mark.parametrize("axes", [(2, 1), (2, 0), (1, 0)])
def test_swap_axes_keeps_manual_edits(axes):
    slc, mask = make_edited_mask()
    expected = selected_voxels(mask).swapaxes(*axes)

    slc.OnSwapVolumeAxes(axes)
    slc.do_threshold_to_all_slices(mask)

    np.testing.assert_array_equal(selected_voxels(mask), expected)
