"""File type detection used when importing a folder of bitmap images."""

from pathlib import Path

import imageio
import numpy as np
import pytest

from invesalius.reader import bitmap_reader


@pytest.mark.parametrize(
    "suffix, expected",
    [
        (".png", "png"),
        (".jpg", "jpeg"),
        (".bmp", "bmp"),
        (".tif", "tiff"),
    ],
)
def test_detects_supported_image_types(tmp_path: Path, suffix, expected):
    # VtkRead compares against these lowercase names to pick a reader.
    path = tmp_path / f"slice{suffix}"
    imageio.imwrite(path, np.zeros((8, 8), dtype=np.uint8))

    assert bitmap_reader.VerifyDataType(str(path)) == expected


def test_detects_type_from_content_not_extension(tmp_path: Path):
    png_path = tmp_path / "slice.png"
    imageio.imwrite(png_path, np.zeros((8, 8), dtype=np.uint8))
    path = png_path.rename(tmp_path / "slice.jpg")

    assert bitmap_reader.VerifyDataType(str(path)) == "png"


def test_accepts_bytes_path(tmp_path: Path):
    # LoadBitmap passes file paths as bytes.
    path = tmp_path / "slice.png"
    imageio.imwrite(path, np.zeros((8, 8), dtype=np.uint8))

    assert bitmap_reader.VerifyDataType(str(path).encode()) == "png"


def test_returns_false_for_non_image_file(tmp_path: Path):
    # ReadBitmap relies on False to try reading the file as a pixel spacing info file.
    path = tmp_path / "info.txt"
    path.write_text("0.5 0.5 1.0")

    assert bitmap_reader.VerifyDataType(str(path)) is False


def test_returns_false_for_missing_file(tmp_path: Path):
    assert bitmap_reader.VerifyDataType(str(tmp_path / "missing.png")) is False
