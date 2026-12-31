import pytest
from vtkmodules.vtkFiltersSources import vtkSphereSource

import invesalius.data.polydata_utils as pu


@pytest.fixture(autouse=True)
def no_progress_dialog(monkeypatch):
    monkeypatch.setattr(pu.vu, "ShowProgress", lambda *args, **kwargs: lambda *a, **k: 0)


def make_sphere(center_x, radius, resolution):
    source = vtkSphereSource()
    source.SetCenter(center_x, 0, 0)
    source.SetRadius(radius)
    source.SetThetaResolution(resolution)
    source.SetPhiResolution(resolution)
    source.Update()
    return source.GetOutput()


@pytest.fixture
def small():
    return make_sphere(center_x=0, radius=1, resolution=10)


@pytest.fixture
def large():
    return make_sphere(center_x=10, radius=2, resolution=20)


def assert_same_surface(result, expected):
    assert result.GetNumberOfCells() == expected.GetNumberOfCells()
    assert result.GetNumberOfPoints() == expected.GetNumberOfPoints()
    assert result.GetBounds() == pytest.approx(expected.GetBounds())


def test_select_largest_part_removes_points_of_other_parts(small, large):
    assert_same_surface(pu.SelectLargestPart(pu.Merge([small, large])), large)


def test_split_parts_keep_only_their_own_points(small, large):
    parts = pu.SplitDisconectedParts(pu.Merge([small, large]))

    assert len(parts) == 2
    parts.sort(key=lambda part: part.GetNumberOfCells())
    assert_same_surface(parts[0], small)
    assert_same_surface(parts[1], large)


def test_split_single_part_is_unchanged(small):
    parts = pu.SplitDisconectedParts(small)

    assert len(parts) == 1
    assert_same_surface(parts[0], small)
