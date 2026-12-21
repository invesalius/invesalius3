"""Guided Refine tests. Coordinates below are already in the VTK frame."""

import numpy as np
import pytest
from scipy.spatial.transform import Rotation
from vtkmodules.util.numpy_support import numpy_to_vtk, vtk_to_numpy
from vtkmodules.vtkFiltersSources import vtkSphereSource
from vtkmodules.vtkRenderingCore import vtkPolyDataMapper

from invesalius.navigation import scalp_sampling as ss

FIDS = np.array([[-80, 0, 0], [80, 0, 0], [0, 90, 0]], float)
REGIONS = np.array(
    [
        [0, 82, 35],
        [0, 90, 0],
        [-80, 0, 8],
        [80, 0, 8],
        [-58, -8, 58],
        [58, -8, 58],
        [0, -90, 25],
        [0, 0, 100],
        [0, 0, -50],
    ],
    float,
)


@pytest.mark.parametrize("reflection", [1, -1])
def test_alignment_under_translation_rotation_and_reflection(reflection):
    rot = Rotation.from_euler("xyz", [34, -75, 140], degrees=True).as_matrix()
    rot = np.diag([1, reflection, 1]) @ rot
    shift = [185, -60, 211]
    vtk_to_ras = np.eye(4)
    vtk_to_ras[:3, :3] = rot.T
    fids = FIDS @ rot.T + shift
    samples = REGIONS @ rot.T + shift
    for frame in (ss.HeadRegions(fids, vtk_to_ras), ss.HeadRegions(fids, crown=samples[7])):
        np.testing.assert_array_equal(
            frame.classify(samples), [0, ss.OTHER, 1, 2, 3, 4, 5, 6, ss.OTHER]
        )


def test_invalid_frames():
    for landmarks in (np.ones((3, 3)), FIDS * [1, 0, 1], FIDS * np.nan):
        with pytest.raises(ValueError):
            ss.HeadRegions(landmarks, np.eye(4))
    with pytest.raises(ValueError):
        ss.HeadRegions(FIDS, crown=[50, 40, 8])
    with pytest.raises(ValueError):
        ss.HeadRegions(FIDS, np.zeros((4, 4)))


def test_targets_exclusions_and_oversampling():
    enabled = np.ones(7, bool)
    labels = np.repeat(np.arange(7), ss.GOALS)
    complete = ss.coverage(labels, enabled)
    assert complete.progress == 100 and complete.next_region is None
    assert complete.goals.sum() == 44
    missing = ss.coverage([0] * 200 + [1], enabled)
    assert missing.progress == 20 and missing.next_region == 5
    assert missing.color(5) == ss.NEXT
    assert missing.color(0) == ss.PALETTE[2]
    assert missing.color(1) == ss.PALETTE[1]
    assert missing.color(2) == ss.PALETTE[0]
    enabled[2] = False
    assert ss.coverage([2] * 8, enabled).progress == 0
    assert ss.coverage([], np.zeros(7, bool)).progress == 0


def test_last_region_changes_color_after_first_point():
    enabled = np.ones_like(ss.GOALS, dtype=bool)
    labels = np.repeat(np.arange(ss.OTHER - 1), ss.GOALS[:-1]).tolist()
    last = ss.OTHER - 1
    assert ss.coverage(labels, enabled).color(last) == ss.NEXT
    partial = ss.coverage(labels + [last], enabled)
    assert partial.next_region == last
    assert partial.color(last) == ss.PALETTE[1]
    assert ss.coverage(labels + [last] * ss.GOALS[last], enabled).color(last) == ss.PALETTE[2]


def test_vtk_overlay_preserves_project_scalars():
    source = vtkSphereSource()
    source.SetRadius(80)
    source.SetThetaResolution(60)
    source.SetPhiResolution(50)
    source.Update()
    mesh = source.GetOutput()
    original = np.arange(mesh.GetNumberOfPoints(), dtype=np.float32)
    mesh.GetPointData().SetScalars(numpy_to_vtk(original, deep=True))
    overlay = ss.RegionOverlay(mesh, ss.HeadRegions(FIDS, np.eye(4)))
    assert overlay.available.all()
    mapper = vtkPolyDataMapper()
    for labels in [[], [0], [0] * 8]:
        state = ss.coverage(labels, overlay.available)
        overlay.update(mapper, state)
        np.testing.assert_allclose(overlay.table.GetTableValue(0)[:3], state.color(0), atol=1 / 255)
        assert mapper.GetInput().GetPointData().GetScalars().GetName() == "Refine regions"
        np.testing.assert_array_equal(vtk_to_numpy(mesh.GetPointData().GetScalars()), original)
