from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from invesalius.data.measures import (
    CircleDensityMeasure,
    DensityMeasurement,
    PolygonDensityMeasure,
)


@pytest.mark.parametrize(
    ("orientation", "center", "point1", "point2"),
    [
        ("AXIAL", (10.0, 10.0, 0.0), (15.0, 10.0, 0.0), (10.0, 14.0, 0.0)),
        ("CORONAL", (10.0, 0.0, 10.0), (15.0, 0.0, 10.0), (10.0, 0.0, 14.0)),
        ("SAGITAL", (0.0, 10.0, 10.0), (0.0, 15.0, 10.0), (0.0, 10.0, 14.0)),
    ],
)
def test_circle_density_calc_without_current_mask(orientation, center, point1, point2):
    """CircleDensityMeasure.calc_density should succeed when Slice.current_mask is None."""
    measure = CircleDensityMeasure(orientation, 0)
    measure.set_center(center)
    measure.set_point1(point1)
    measure.set_point2(point2)

    measurement = DensityMeasurement()
    measure.set_measurement(measurement)

    img = np.arange(32 * 32, dtype=np.float32).reshape(32, 32)
    mock_slc = MagicMock()
    mock_slc.current_mask = None
    mock_slc.spacing = (1.0, 1.0, 1.0)
    mock_slc.get_image_slice.return_value = img

    with (
        patch("invesalius.data.slice_.Slice", return_value=mock_slc),
        patch.object(measure, "set_density_values") as mock_set_values,
    ):
        measure.calc_density()

    mock_set_values.assert_called_once()
    assert measurement.area > 0
    assert measurement.perimeter > 0
    assert measurement.mean > 0


@pytest.mark.parametrize(
    ("orientation", "points"),
    [
        ("AXIAL", [(5.0, 5.0, 0.0), (15.0, 5.0, 0.0), (15.0, 15.0, 0.0), (5.0, 15.0, 0.0)]),
        ("CORONAL", [(5.0, 0.0, 5.0), (15.0, 0.0, 5.0), (15.0, 0.0, 15.0), (5.0, 0.0, 15.0)]),
        ("SAGITAL", [(0.0, 5.0, 5.0), (0.0, 15.0, 5.0), (0.0, 15.0, 15.0), (0.0, 5.0, 15.0)]),
    ],
)
def test_polygon_density_calc_without_current_mask(orientation, points):
    """PolygonDensityMeasure.calc_density should succeed when Slice.current_mask is None and update perimeter."""
    measure = PolygonDensityMeasure(orientation, 0)
    for pt in points:
        measure.insert_point(pt)
    measure.complete_polygon()

    measurement = DensityMeasurement()
    measure.set_measurement(measurement)

    img = np.arange(32 * 32, dtype=np.float32).reshape(32, 32)
    mock_slc = MagicMock()
    mock_slc.current_mask = None
    mock_slc.spacing = (1.0, 1.0, 1.0)
    mock_slc.get_image_slice.return_value = img

    arr = np.zeros((32, 32, 4), dtype=np.uint8)
    arr[5:16, 5:16, 0] = 255
    mock_canvas = MagicMock()
    mock_canvas.draw_element_to_array.return_value = arr

    with (
        patch("invesalius.data.slice_.Slice", return_value=mock_slc),
        patch.object(measure, "set_density_values") as mock_set_values,
    ):
        measure.calc_density(mock_canvas)

    mock_set_values.assert_called_once()
    assert measurement.area == pytest.approx(100.0)
    assert measurement.perimeter == pytest.approx(40.0)
    assert measurement.mean > 0
