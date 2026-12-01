from types import SimpleNamespace

import numpy as np
from vtkmodules.vtkCommonDataModel import vtkImageData

from invesalius.data.slice_ import Slice


def test_colour_range_is_reused_and_refreshed_for_a_different_matrix():
    image = vtkImageData()
    image.SetDimensions(2, 2, 1)
    image.AllocateScalars(3, 1)
    state = SimpleNamespace(
        matrix=np.array([0, 100]),
        _colour_range=None,
        from_=0,
        window_width=256,
        window_level=128,
        saturation_range=(0, 0),
        hue_range=(0, 0),
        value_range=(0, 1),
    )
    Slice.do_colour_image(state, image)
    cached_range = state._colour_range
    np.testing.assert_array_equal(cached_range[1], [0, 100])

    Slice.do_colour_image(state, image)
    assert state._colour_range is cached_range

    state.matrix = np.array([-50, 200])
    Slice.do_colour_image(state, image)
    assert state._colour_range[0]() is state.matrix
    np.testing.assert_array_equal(state._colour_range[1], [-50, 200])
