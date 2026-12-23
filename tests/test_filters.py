import numpy as np

from invesalius.data import filters


def test_median_blur_removes_single_spike():
    matrix = np.zeros((5, 5, 5), dtype=np.int16)
    matrix[2, 2, 2] = 100

    result = filters.median_blur_filter(matrix, 1)

    assert np.all(result == 0)


def test_sharpening_keeps_dtype_and_range():
    matrix = np.arange(125, dtype=np.int16).reshape((5, 5, 5))

    result = filters.sharpening_filter(matrix, 1.0)

    assert result.dtype == np.int16
    assert result.min() >= 0
    assert result.max() <= 124


def test_gaussian_keeps_shape():
    matrix = np.full((5, 5, 5), 7, dtype=np.int16)

    result = filters.mean_blur_filter(matrix, 1)

    assert np.all(result == 7)
