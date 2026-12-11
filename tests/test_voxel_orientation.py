"""
The anatomical orientation of the image matrix (Project.matrix_axcodes) must match the real
voxels for every kind of import, and must follow flip, swap axes, reorient and save/open.

Every test uses a volume of random values, which has no symmetry, so it can only match the
original in one orientation.
"""

import itertools
import math
import plistlib
import tarfile
from types import SimpleNamespace

import nibabel as nib
import numpy as np
import pytest
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.uid import CTImageStorage, ExplicitVRLittleEndian, generate_uid

import invesalius.constants as const
import invesalius.data.imagedata_utils as iu
import invesalius.data.slice_ as sl
import invesalius.data.voxel_orientation as vo
import invesalius.project as prj
import invesalius.reader.dicom_reader as dicom_reader
import invesalius.reader.others_reader as others_reader
from invesalius.control import Controller
from invesalius.data import transformations

# Number of voxels to the right, anterior and superior. Sagittal slices are square because
# dcm2memmap can't import the ones that are not (#635).
SHAPE = (6, 8, 8)
SPACING = (1.0, 2.0, 2.0)

# name: (row direction, column direction, slice step) in LPS
DICOM_SERIES = {
    "axial": ([1, 0, 0], [0, 1, 0], [0, 0, 1]),
    "axial prone": ([-1, 0, 0], [0, -1, 0], [0, 0, 1]),
    "coronal": ([1, 0, 0], [0, 0, -1], [0, 1, 0]),
    "coronal from behind": ([-1, 0, 0], [0, 0, -1], [0, -1, 0]),
    "sagittal": ([0, 1, 0], [0, 0, -1], [1, 0, 0]),
    "sagittal inverted": ([0, -1, 0], [0, 0, -1], [1, 0, 0]),
}


def random_volume() -> np.ndarray:
    return np.random.default_rng(0).integers(0, 1000, SHAPE).astype(np.int16)


def is_same_anatomy(matrix: np.ndarray, axcodes: str, ras: np.ndarray) -> bool:
    return np.array_equal(
        vo.reorient(np.asarray(matrix), axcodes, vo.RAS_ZYX_AXCODES), ras.transpose(2, 1, 0)
    )


def write_dicom(folder, ras, series, instance_numbers=None):
    row, col, step = (np.array(v) for v in DICOM_SERIES[series])
    lps = ras[::-1, ::-1]
    directions = {"cols": row, "rows": col, "slice": step}
    axis = {k: int(np.argmax(np.abs(v))) for k, v in directions.items()}
    view = lps
    for direction in directions.values():
        if direction.sum() < 0:
            view = np.flip(view, int(np.argmax(np.abs(direction))))
    view = view.transpose(axis["slice"], axis["rows"], axis["cols"])
    start = np.zeros(3)
    for direction in directions.values():
        a = int(np.argmax(np.abs(direction)))
        if direction.sum() < 0:
            start[a] = (SHAPE[a] - 1) * SPACING[a]

    study, series_uid = generate_uid(), generate_uid()
    for i, pixels in enumerate(view):
        ds = Dataset()
        ds.file_meta = FileMetaDataset()
        ds.file_meta.MediaStorageSOPClassUID = CTImageStorage
        ds.file_meta.MediaStorageSOPInstanceUID = generate_uid()
        ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
        ds.is_little_endian, ds.is_implicit_VR = True, False
        ds.SOPClassUID = CTImageStorage
        ds.SOPInstanceUID = ds.file_meta.MediaStorageSOPInstanceUID
        ds.StudyInstanceUID, ds.SeriesInstanceUID = study, series_uid
        ds.PatientName, ds.PatientID = "TEST", "1"
        ds.Modality, ds.StudyID, ds.SeriesNumber = "CT", "1", "1"
        ds.InstanceNumber = str(instance_numbers[i] if instance_numbers else i + 1)
        ds.ImageType = ["ORIGINAL", "PRIMARY"]
        ds.Rows, ds.Columns = pixels.shape
        ds.PixelSpacing = [str(SPACING[axis["rows"]]), str(SPACING[axis["cols"]])]
        ds.SliceThickness = str(SPACING[axis["slice"]])
        position = start + i * step * SPACING[axis["slice"]]
        ds.ImagePositionPatient = [str(float(v)) for v in position]
        ds.ImageOrientationPatient = [str(v) for v in (*row, *col)]
        ds.SamplesPerPixel, ds.PhotometricInterpretation = 1, "MONOCHROME2"
        ds.BitsAllocated, ds.BitsStored, ds.HighBit, ds.PixelRepresentation = 16, 16, 15, 1
        ds.RescaleIntercept, ds.RescaleSlope = "0", "1"
        ds.WindowCenter, ds.WindowWidth = "200", "1000"
        ds.PixelData = np.ascontiguousarray(pixels).tobytes()
        ds.save_as(folder / f"{i}.dcm", write_like_original=False)


@pytest.fixture
def controller(monkeypatch):
    """Just what OpenDicomGroup, OpenOtherFiles and Create*Project need from the Controller."""
    import invesalius.session as ses

    class FakeSession:
        def CreateProject(self, filename):
            pass

        def GetConfig(self, key, default=None):
            return default

    monkeypatch.setattr(ses, "Session", FakeSession)
    monkeypatch.setattr(iu.vtk_utils, "ShowProgress", lambda *a, **k: lambda *a, **k: 0)
    # Other test modules may leave a mask selected
    monkeypatch.setattr(sl.Slice(), "current_mask", None)
    prj.Project().Close()
    controller = Controller.__new__(Controller)
    yield controller
    prj.Project().Close()
    sl.Slice().CloseProject()


def import_dicom(controller, folder, group_hook=None):
    group = dicom_reader.GetDicomGroups(str(folder))[0].GetGroups()[0]
    if group_hook:
        group_hook(group)
    matrix, filename, dicom = controller.OpenDicomGroup(group, 0, [0, 0], gui=False)
    controller.CreateDicomProject(dicom, matrix, filename)
    return matrix


def import_nifti(controller, path, ras, axcodes="RAS"):
    affine = np.diag([*SPACING, 1.0])
    image = nib.Nifti1Image(ras, affine)
    ornt = nib.orientations.ornt_transform(
        nib.orientations.axcodes2ornt("RAS"), nib.orientations.axcodes2ornt(tuple(axcodes))
    )
    nib.save(image.as_reoriented(ornt), path)
    matrix, filename = controller.OpenOtherFiles(others_reader.ReadOthers(str(path)))
    controller.CreateOtherProject("test", matrix, filename)
    return matrix


# ---------------------------------------------------------------- imports


@pytest.mark.parametrize("series", DICOM_SERIES)
def test_dicom_import(controller, tmp_path, series):
    ras = random_volume()
    write_dicom(tmp_path, ras, series)
    matrix = import_dicom(controller, tmp_path)
    axcodes = prj.Project().matrix_axcodes
    assert is_same_anatomy(matrix, axcodes, ras)

    spacing = vo.reorient_spacing(sl.Slice().spacing[::-1], axcodes, vo.RAS_ZYX_AXCODES)
    assert spacing == pytest.approx(SPACING[::-1])


@pytest.mark.parametrize("series", ["axial", "coronal", "sagittal"])
@pytest.mark.parametrize("descending", [False, True])
def test_dicom_import_sorted_by_instance_number(controller, tmp_path, series, descending):
    # When GDCM can't sort the files by position they are sorted by instance number, which may
    # go in the opposite direction.
    ras = random_volume()
    n = SHAPE[int(np.argmax(np.abs(DICOM_SERIES[series][2])))]
    write_dicom(tmp_path, ras, series, list(range(n, 0, -1)) if descending else None)

    def disable_gdcm_sort(group):
        group.GetFilenameList = lambda: []

    matrix = import_dicom(controller, tmp_path, disable_gdcm_sort)
    assert is_same_anatomy(matrix, prj.Project().matrix_axcodes, ras)


@pytest.mark.parametrize("stored_as", ["RAS", "LAS", "LPS", "PIR", "ASL"])
def test_nifti_import(controller, tmp_path, stored_as):
    ras = random_volume()
    matrix = import_nifti(controller, tmp_path / "image.nii", ras, stored_as)
    assert is_same_anatomy(matrix, prj.Project().matrix_axcodes, ras)


def test_imports_do_not_inherit_the_orientation_of_the_previous_one(controller, tmp_path):
    ras = random_volume()
    write_dicom(tmp_path, ras, "axial")
    for _ in range(2):
        matrix = import_dicom(controller, tmp_path)
        assert is_same_anatomy(matrix, prj.Project().matrix_axcodes, ras)
        matrix = import_nifti(controller, tmp_path / "image.nii", ras)
        assert is_same_anatomy(matrix, prj.Project().matrix_axcodes, ras)

    matrix = np.zeros((2, 3, 4), np.int16)
    controller.Slice = sl.Slice()
    controller.CreateBitmapProject(None, ["bitmap", "Axial"], matrix, "")
    assert prj.Project().matrix_axcodes is None


# ---------------------------------------------------------------- tools that change the matrix


@pytest.fixture
def slice_(tmp_path):
    ras = random_volume()
    data = vo.reorient(ras.transpose(2, 1, 0), vo.RAS_ZYX_AXCODES, "SPR")
    slice_ = sl.Slice()
    matrix = np.memmap(tmp_path / "matrix.dat", mode="w+", dtype=np.int16, shape=data.shape)
    matrix[:] = data
    slice_.matrix = matrix
    slice_.matrix_filename = str(tmp_path / "matrix.dat")
    slice_.spacing = SPACING
    project = prj.Project()
    project.Close()
    project.matrix_axcodes = "SPR"
    project.original_orientation = const.CORONAL
    yield slice_, ras
    project.Close()
    slice_.CloseProject()


@pytest.mark.parametrize("axis", [0, 1, 2])
def test_flip_volume(slice_, axis):
    slice_, ras = slice_
    slice_.OnFlipVolume(axis)
    assert is_same_anatomy(slice_.matrix, prj.Project().matrix_axcodes, ras)


@pytest.mark.parametrize("axes", [(2, 1), (2, 0), (1, 0)])
def test_swap_volume_axes(slice_, axes):
    slice_, ras = slice_
    slice_.OnSwapVolumeAxes(axes)
    axcodes = prj.Project().matrix_axcodes
    assert is_same_anatomy(slice_.matrix, axcodes, ras)
    spacing = vo.reorient_spacing(slice_.spacing[::-1], axcodes, vo.RAS_ZYX_AXCODES)
    assert spacing == pytest.approx(SPACING[::-1])


@pytest.mark.parametrize("tool", ["flip", "swap"])
def test_unknown_orientation_stays_unknown(slice_, tool):
    slice_, _ = slice_
    prj.Project().matrix_axcodes = None
    if tool == "flip":
        slice_.OnFlipVolume(0)
    else:
        slice_.OnSwapVolumeAxes((2, 1))
    assert prj.Project().matrix_axcodes is None


def reorientable(tmp_path):
    """A cube with one bright block per patient direction, so it survives interpolation."""
    ras = np.zeros((32, 32, 32), np.int16)
    for value, (axis, side) in zip(
        range(100, 700, 100), [(a, s) for a in range(3) for s in (slice(3, 9), slice(23, 29))]
    ):
        index = [slice(13, 19)] * 3
        index[axis] = side
        ras[tuple(index)] = value
    slice_ = sl.Slice()
    data = vo.reorient(ras.transpose(2, 1, 0), vo.RAS_ZYX_AXCODES, "SPR")
    matrix = np.memmap(tmp_path / "cube.dat", mode="w+", dtype=np.int16, shape=data.shape)
    matrix[:] = data
    slice_.matrix = matrix
    slice_.matrix_filename = str(tmp_path / "cube.dat")
    slice_.spacing = (1.0, 1.0, 1.0)
    slice_.center = [16.0, 16.0, 16.0]
    slice_.interp_method = 0
    return slice_, ras


@pytest.mark.parametrize("axis", [(1, 0, 0), (0, 1, 0), (0, 0, 1)])
@pytest.mark.parametrize("degrees", [0, 20, 90, 180, 270])
def test_reorient_image(tmp_path, axis, degrees):
    slice_, ras = reorientable(tmp_path)
    project = prj.Project()
    project.Close()
    project.matrix_axcodes = "SPR"
    try:
        slice_.q_orientation = transformations.quaternion_about_axis(math.radians(degrees), axis)
        slice_.apply_reorientation()
        if degrees in (0, 20):
            assert project.matrix_axcodes == "SPR"
        result = vo.reorient(
            np.asarray(slice_.matrix), project.matrix_axcodes, vo.RAS_ZYX_AXCODES
        ).transpose(2, 1, 0)
        for value in range(100, 700, 100):
            before = np.argwhere(np.abs(ras - value) < 5).mean(axis=0)
            after = np.argwhere(np.abs(result - value) < 5)
            assert len(after)
            # 20 degrees moves a block at most 4 voxels
            assert np.linalg.norm(after.mean(axis=0) - before) < (6 if degrees == 20 else 2)
    finally:
        project.Close()
        slice_.CloseProject()


# ---------------------------------------------------------------- project files


def save_and_open(tmp_path, change_plist=None):
    project = prj.Project()
    matrix = np.memmap(tmp_path / "in.dat", mode="w+", dtype=np.int16, shape=(2, 3, 4))
    matrix.flush()
    project.name, project.modality = "test", "CT"
    project.window, project.level = 1, 1
    project.threshold_range, project.spacing = (0, 1), (1.0, 1.0, 1.0)
    project.matrix_shape, project.matrix_dtype = matrix.shape, "int16"
    project.matrix_filename = str(tmp_path / "in.dat")
    project.SavePlistProject(str(tmp_path), "test.inv3")
    project.Close()
    assert project.matrix_axcodes is None
    folder = tmp_path / "extracted"
    with tarfile.open(tmp_path / "test.inv3") as tar:
        tar.extractall(folder, filter="data")
    main = next(folder.rglob("main.plist"))
    if change_plist:
        content = plistlib.loads(main.read_bytes())
        change_plist(content)
        main.write_bytes(plistlib.dumps(content))
    assert project.load_from_folder(str(main.parent))
    return project


@pytest.mark.parametrize("axcodes", ["SAL", "SPR", "LPI", None])
def test_saved_in_the_project_file(tmp_path, axcodes):
    project = prj.Project()
    project.Close()
    project.original_orientation = const.AXIAL
    project.matrix_axcodes = axcodes
    try:
        assert save_and_open(tmp_path).matrix_axcodes == axcodes
    finally:
        project.Close()


@pytest.mark.parametrize("value", ["", "XYZ", "SSR", 3])
def test_invalid_value_in_the_project_file_is_ignored(tmp_path, value):
    project = prj.Project()
    project.Close()
    project.original_orientation = const.AXIAL
    try:
        opened = save_and_open(tmp_path, lambda plist: plist.update(matrix_axcodes=value))
        assert opened.matrix_axcodes is None
        assert vo.of_project(opened) == "SAL"
    finally:
        project.Close()


@pytest.mark.parametrize(
    "orientation,expected",
    [(const.AXIAL, "SAL"), (const.CORONAL, "SPR"), (const.SAGITAL, "SPR"), ("", "SAL")],
)
def test_unknown_orientation_follows_the_viewer_labels(orientation, expected):
    project = SimpleNamespace(matrix_axcodes=None, original_orientation=orientation)
    assert vo.of_project(project) == expected


# ---------------------------------------------------------------- helpers


@pytest.mark.parametrize(
    "image_orientation,label",
    [
        ([1, 0, 0, 0, 1, 0], "SAGITTAL"),  # header doesn't agree with the label
        ([1, 0, 0, 0, 1, 0], "OBLIQUE"),
        ([0, 0, 0, 0, 0, 0], "AXIAL"),
        ([1, 0, 0], "AXIAL"),
        ("", "AXIAL"),
        (None, "AXIAL"),
    ],
)
def test_from_dicom_returns_none_for_bad_headers(image_orientation, label):
    assert vo.from_dicom(image_orientation, label) is None


def test_from_dicom_accepts_tilted_slices():
    c, s = math.cos(math.radians(25)), math.sin(math.radians(25))
    assert vo.from_dicom([1, 0, 0, 0, c, s], "AXIAL") == "SAL"


ALL_AXCODES = [
    "".join(nib.orientations.ornt2axcodes([[p, s] for p, s in zip(perm, signs)]))
    for perm in itertools.permutations(range(3))
    for signs in itertools.product([1, -1], repeat=3)
]


def test_reorient_round_trip():
    volume = random_volume()
    assert len(set(ALL_AXCODES)) == 48
    for axcodes in ALL_AXCODES:
        assert vo.is_valid(axcodes)
        ras = vo.reorient(volume, axcodes, vo.RAS_ZYX_AXCODES)
        np.testing.assert_array_equal(vo.reorient(ras, vo.RAS_ZYX_AXCODES, axcodes), volume)
