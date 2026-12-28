"""Coordinate conversion round-trip between world and InVesalius space."""

import os
import tempfile

import imageio.v2 as imageio
import numpy as np
import pytest

try:
    import invesalius_rs  # noqa: F401
except ImportError:
    pytest.skip("invesalius_rs is not built in this checkout", allow_module_level=True)

from invesalius.data import imagedata_utils


class _FakeSlice:
    def __init__(self, affine, matrix):
        self.affine = affine
        self.matrix = matrix
        self.spacing = (1.0, 2.0, 3.0)


def test_world_to_invesalius_is_the_inverse_of_invesalius_to_world(monkeypatch):
    # A translation makes a wrong matrix order visible.
    affine = np.eye(4)
    affine[:3, 3] = (10.0, 20.0, 30.0)
    fake = _FakeSlice(affine, np.zeros((20, 24, 16)))
    monkeypatch.setattr(imagedata_utils.sl, "Slice", lambda: fake)

    position = np.array([12.5, -4.0, 7.0])
    orientation = np.array([10.0, 20.0, 30.0])

    world_position, world_orientation = imagedata_utils.convert_invesalius_to_world(
        position, orientation
    )
    back_position, back_orientation = imagedata_utils.convert_world_to_invesalius(
        world_position, world_orientation
    )

    np.testing.assert_allclose(back_position, position)
    np.testing.assert_allclose(back_orientation, orientation, atol=1e-6)


def test_world_conversion_needs_a_project_affine(monkeypatch):
    fake = _FakeSlice(None, np.zeros((20, 24, 16)))
    monkeypatch.setattr(imagedata_utils.sl, "Slice", lambda: fake)
    assert imagedata_utils.convert_world_to_invesalius([0.0, 0.0, 0.0], [0.0, 0.0, 0.0]) == (
        None,
        None,
    )


def test_world_conversion_needs_a_loaded_matrix(monkeypatch):
    fake = _FakeSlice(np.eye(4), None)
    monkeypatch.setattr(imagedata_utils.sl, "Slice", lambda: fake)
    assert imagedata_utils.convert_world_to_invesalius([0.0, 0.0, 0.0], [0.0, 0.0, 0.0]) == (
        None,
        None,
    )


@pytest.mark.parametrize(
    "orientation, resolution, expected_shape",
    [
        ("AXIAL", 1.0, (2, 6, 8)),
        ("CORONAL", 1.0, (6, 2, 8)),
        ("SAGITTAL", 1.0, (6, 8, 2)),
        ("AXIAL", 0.5, (2, 3, 4)),
        ("CORONAL", 0.5, (3, 2, 4)),
        ("SAGITTAL", 0.5, (3, 4, 2)),
    ],
)
def test_bitmap2memmap_dimensions(monkeypatch, tmp_path, orientation, resolution, expected_shape):
    files = []

    for i in range(2):
        data = np.arange(48, dtype=np.uint8).reshape(6, 8) + i
        path = tmp_path / f"slice_{i}.png"
        imageio.imwrite(path, data)
        files.append(str(path))

    fd, filename = tempfile.mkstemp(dir=tmp_path)
    matrix = None

    try:
        with monkeypatch.context() as m:
            m.setattr(
                imagedata_utils.tempfile,
                "mkstemp",
                lambda: (fd, filename),
            )
            m.setattr(
                imagedata_utils.vtk_utils,
                "ShowProgress",
                lambda *args: lambda *args: None,
            )

            matrix, _, _ = imagedata_utils.bitmap2memmap(
                files,
                (8, 6),
                orientation,
                (1.0, 1.0, 1.0),
                resolution,
            )

        assert matrix.shape == expected_shape
        assert matrix.dtype == np.int16

        axis = {"AXIAL": 0, "CORONAL": 1, "SAGITTAL": 2}[orientation]

        for index, filename in enumerate(files):
            expected = imagedata_utils.bitmap_reader.ReadBitmap(filename)

            if resolution != 1.0:
                image = imagedata_utils.converters.to_vtk(expected)
                resized = imagedata_utils.ResampleImage2D(image, resolution_percentage=resolution)
                width, height, _ = resized.GetDimensions()

                expected = imagedata_utils.numpy_support.vtk_to_numpy(
                    resized.GetPointData().GetScalars()
                ).reshape(height, width)

            if orientation != "AXIAL":
                expected = expected[:, ::-1]

            np.testing.assert_array_equal(
                np.take(matrix, index, axis=axis),
                expected,
            )

    finally:
        if matrix is None:
            os.close(fd)
        else:
            del matrix
