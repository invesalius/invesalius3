import subprocess
import sys
from pathlib import Path

import numpy as np
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian
from vtkmodules.vtkIOGeometry import vtkSTLReader

SLICE_VALUES = [3000, 400, -100, 1800]


def write_series(folder: Path, title: str, first: int, last: int) -> None:
    folder.mkdir(parents=True)
    for z in range(6):
        image = np.full((24, 24), -1000, dtype=np.int16)
        if 1 <= z <= 4:
            image[first:last, first:last] = SLICE_VALUES[z - 1]
        ds = Dataset()
        ds.file_meta = FileMetaDataset()
        ds.file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
        ds.file_meta.MediaStorageSOPInstanceUID = "1.2.3"
        ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
        ds.SeriesDescription = title
        ds.ImagePositionPatient = [0, 0, z]
        ds.ImageOrientationPatient = [1, 0, 0, 0, 1, 0]
        ds.Rows = ds.Columns = 24
        ds.BitsAllocated = 16
        ds.PixelData = image.tobytes()
        ds.save_as(folder / f"{z}.dcm", write_like_original=False)


def make_two_series(tmp_path: Path) -> Path:
    write_series(tmp_path / "dicom" / "a", "series_a", 2, 8)
    write_series(tmp_path / "dicom" / "b", "series_b", 14, 22)
    return tmp_path / "dicom"


def run_app(dicom_dir: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "app.py", "--no-gui", "--import-all", str(dicom_dir), *args],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
    )


def test_import_all_export_keeps_series_apart(tmp_path: Path) -> None:
    result = run_app(make_two_series(tmp_path), "-t", "500,3071", "-e", str(tmp_path / "out.stl"))
    assert result.returncode == 0, result.stderr
    reader = vtkSTLReader()
    reader.SetFileName(str(tmp_path / "out-series_a.stl"))
    reader.Update()
    assert reader.GetOutput().GetBounds()[1] < 10
    reader.SetFileName(str(tmp_path / "out-series_b.stl"))
    reader.Update()
    assert reader.GetOutput().GetBounds()[0] > 10


def test_import_all_export_to_all_covers_every_series(tmp_path: Path) -> None:
    result = run_app(make_two_series(tmp_path), "-a", str(tmp_path / "out"))
    assert result.returncode == 0, result.stderr
    assert list(tmp_path.glob("out-series_a-*.stl"))
    assert list(tmp_path.glob("out-series_b-*.stl"))
