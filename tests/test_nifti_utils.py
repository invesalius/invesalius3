import numpy as np
import pytest

from invesalius.reader import nifti_utils


def test_nonzero_values_become_255():
    data = np.array([[[0, 3, 8]]])

    result = nifti_utils.check_is_mask(data)

    assert result.dtype == np.uint8
    assert np.array_equal(result, np.array([[[0, 255, 255]]]))


def test_2d_mask_is_rejected():
    data = np.array([[0, 1]])

    with pytest.raises(ValueError):
        nifti_utils.check_is_mask(data)


def test_different_shapes_are_rejected():
    with pytest.raises(ValueError):
        nifti_utils.validate_mask_compatibility((5, 5, 5), (4, 4, 4))
