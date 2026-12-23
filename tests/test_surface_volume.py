import queue
from pathlib import Path

import numpy as np
import pytest

from invesalius.data.surface_process import create_surface_piece, join_process_surface


@pytest.mark.parametrize("core", [1500, 2000])
def test_volume_matches_the_mask(tmp_path: Path, core: int) -> None:
    # A ball with a brighter core, like muscle around bone. The threshold is 500 to 1500,
    # so a core of 1500 is part of the surface and a core of 2000 is a hole in it.
    z, y, x = np.mgrid[-18:19, -18:19, -18:19]
    radius = np.sqrt(x**2 + y**2 + z**2)
    image = np.zeros(radius.shape, dtype=np.int16)
    image[radius <= 16] = 1000
    image[radius <= 11] = core
    image.tofile(tmp_path / "image.dat")

    mask = np.zeros([size + 1 for size in image.shape], dtype=np.uint8)
    mask.tofile(tmp_path / "mask.dat")

    piece = create_surface_piece(
        filename=tmp_path / "image.dat",
        shape=image.shape,
        dtype=image.dtype,
        mask_filename=tmp_path / "mask.dat",
        mask_shape=mask.shape,
        mask_dtype=mask.dtype,
        roi=slice(0, image.shape[0]),
        spacing=(1.0, 1.0, 1.0),
        mode="CONTOUR",
        min_value=500,
        max_value=1500,
        decimate_reduction=0.0,
        smooth_relaxation_factor=0.0,
        smooth_iterations=0,
        language="en",
        flip_image=True,
        from_binary=False,
        algorithm="Default",
        imagedata_resolution=0,
        fill_border_holes=True,
    )
    _, measures = join_process_surface(
        filenames=[piece],
        algorithm="Default",
        smooth_iterations=0,
        smooth_relaxation_factor=0.0,
        decimate_reduction=0.0,
        keep_largest=False,
        fill_holes=False,
        options={},
        msg_queue=queue.Queue(),
    )

    voxels = np.count_nonzero((image >= 500) & (image <= 1500))  # 1 mm³ each
    assert measures["volume"] == pytest.approx(voxels, rel=0.03)
